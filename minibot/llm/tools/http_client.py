from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from contextlib import aclosing
from html.parser import HTMLParser
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse

import aiosonic
from aiosonic.timeout import Timeouts
from llm_async.models import Tool

from minibot.config.schema import HTTPClientToolConfig
from minibot.core.files import FileStorage
from minibot.llm.services.tool_executor import tool_failure_signature
from minibot.llm.tools.base import ToolBinding, ToolContext
from minibot.llm.tools.schema_utils import nullable_string, strict_object
from minibot.shared.html_compact import html_to_compact
from minibot.shared.http_auth import http_origin, is_reserved_header

_SUPPORTED_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}
_TOTAL_TIMEOUT_FACTOR = 3


def _loggable_url(url: str) -> str:
    parsed = urlparse(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


class HTTPClientTool:
    """Fetch HTTP/HTTPS resources on behalf of the LLM.

    Enabled by ``[tools.http_client]`` in ``config.toml``.

    Exposes the ``http_request`` LLM tool supporting GET, POST, PUT, DELETE,
    PATCH, HEAD, and OPTIONS.

    Response handling:

    - HTML responses are rendered as compact semantic text by default
      (``response_processing_mode = "auto"``): links keep their targets, forms keep
      their action/method, inputs keep type and name, while classes, styles,
      ``data-*``, scripts and SVG are dropped. ``"text"`` restores the older
      plain-text extraction.
    - Whitespace is normalized when ``normalize_whitespace = true`` (plain text and
      ``"text"`` mode only; compact output uses newlines and indentation as structure).
    - When the *processed* body exceeds ``spill_after_chars`` characters and
      ``[tools.file_storage]`` is enabled, the raw body is saved to a managed temp
      file and a short preview is returned inline.

    Key config options:

    - ``timeout_seconds``, ``max_bytes`` — request limits.
    - ``follow_redirects``, ``max_redirects`` — redirects are returned as-is unless ``follow_redirects`` is on.
    - ``max_parse_bytes`` — how much HTML is decoded before compacting.
    - ``max_chars`` — inline body character cap (falls back to ``max_bytes``).
    - ``spill_to_managed_file``, ``spill_after_chars``, ``spill_preview_chars``, ``max_spill_bytes``.
    - ``credentials`` — headers added only to requests whose origin matches exactly. The model never
      sees or chooses them; such a request never follows redirects and may not set those headers, routing
      or framing headers (``Host``, ``Forwarded``, ``X-Forwarded-*``, ``Transfer-Encoding``, ...), or
      credentials in the URL.
    """

    def __init__(self, config: HTTPClientToolConfig, storage: FileStorage | None = None) -> None:
        self._config = config
        self._storage = storage
        self._logger = logging.getLogger("minibot.http_tool")
        self._client = aiosonic.HTTPClient()
        self._credentials = {
            origin: item.headers for item in config.credentials if (origin := http_origin(item.origin)) is not None
        }

    def bindings(self) -> list[ToolBinding]:
        return [ToolBinding(tool=_http_tool_schema(sorted(self._credentials)), handler=self._handle_request)]

    async def _handle_request(self, payload: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        method = self._coerce_method(payload.get("method", "GET"))
        url = self._coerce_url(payload.get("url"))
        headers = self._coerce_headers(payload.get("headers"))
        follow = self._config.follow_redirects
        credential_headers = self._credentials.get(http_origin(url))
        if credential_headers:
            headers = _with_credentials(url, headers, credential_headers)
            follow = False
        body, json_payload = self._coerce_body(payload)
        timeouts = Timeouts(
            sock_connect=self._config.timeout_seconds,
            sock_read=self._config.timeout_seconds,
        )

        request_kwargs: dict[str, Any] = {
            "headers": headers,
            "timeouts": timeouts,
            "follow": follow,
            "max_redirects": self._config.max_redirects,
        }
        if json_payload is not None:
            request_kwargs["json"] = json_payload
        elif body is not None:
            request_kwargs["data"] = body

        try:
            self._logger.info(
                "http tool request",
                extra={"method": method, "url": _loggable_url(url), "owner_id": context.owner_id},
            )
            async with asyncio.timeout(self._config.timeout_seconds * _TOTAL_TIMEOUT_FACTOR):
                async with self._client.stream(method, url, **request_kwargs) as response:
                    content = await self._read_body(response, self._read_limit())
            truncated = len(content) > self._config.max_bytes
            content_type = _extract_content_type(response.headers)
            processed_body, processor_used = _process_response_text(
                text=_decode_preview(content[: self._decode_budget(content_type)]),
                content_type=content_type,
                mode=self._config.response_processing_mode,
                normalize_whitespace=self._config.normalize_whitespace,
            )

            body_storage = "inline"
            body_file_path: str | None = None
            body_file_absolute_path: str | None = None
            body_file_bytes_written: int | None = None
            body_notice: str | None = None

            saved = None
            exceeds_max_spill = False
            if self._can_spill() and self._should_spill(processed_body):
                exceeds_max_spill = len(content) > self._config.max_spill_bytes
                saved = self._save_spilled_body(url=url, content_type=content_type, content=content)

            if saved is not None:
                body_storage = "managed_file"
                body_file_path = str(saved["path"])
                body_file_absolute_path = str(saved["absolute_path"])
                body_file_bytes_written = int(saved["bytes_written"])
                final_body, truncated_chars = _apply_char_cap(processed_body, self._config.spill_preview_chars)
                body_notice = (
                    "HTTP response body exceeded "
                    f"{self._config.spill_after_chars} characters and was saved to managed temp file "
                    f"{body_file_path}. The body field contains up to "
                    f"{self._config.spill_preview_chars} characters of processed preview; use body_file_path "
                    "with file or grep tools to inspect the full response."
                )
            else:
                final_body, truncated_chars = _apply_char_cap(processed_body, self._inline_char_cap())
                if self._can_spill() and self._should_spill(processed_body):
                    if exceeds_max_spill:
                        body_notice = (
                            "HTTP response body exceeded "
                            f"{self._config.spill_after_chars} characters but was not saved because it exceeds "
                            f"max_spill_bytes ({self._config.max_spill_bytes} bytes). The body field contains "
                            "the bounded inline preview."
                        )
                    else:
                        body_notice = (
                            "HTTP response body exceeded "
                            f"{self._config.spill_after_chars} characters but could not be saved to managed "
                            "storage. The body field contains the bounded inline preview."
                        )
            headers_subset = dict(list(response.headers.items())[:10])
            return {
                "status": response.status_code,
                "headers": headers_subset,
                "body": final_body,
                "body_storage": body_storage,
                "body_file_path": body_file_path,
                "body_file_absolute_path": body_file_absolute_path,
                "body_file_bytes_written": body_file_bytes_written,
                "body_notice": body_notice,
                "truncated": truncated,
                "truncated_chars": truncated_chars,
                "processor_used": processor_used,
                "content_type": content_type,
            }
        except Exception as exc:  # noqa: BLE001
            self._logger.exception("http tool request failed", exc_info=exc)
            # aiosonic raises some errors (RequestTimeout, ConnectionDisconnected) without a message, so
            # without the class name the model receives no reason at all for the failure.
            detail = str(exc).strip() or exc.__class__.__name__
            error = f"{method} {url} failed: {detail}"
            error_code = "http_request_failed"
            return {
                "ok": False,
                "error_code": error_code,
                "error": error,
                "url": url,
                "failure_signature": tool_failure_signature(
                    tool_name="http_request",
                    arguments={"method": method, "url": url},
                    error_code=error_code,
                    error=error,
                ),
                "is_repeated_failure_candidate": True,
            }

    def _coerce_method(self, method: str | None) -> str:
        if not method:
            return "GET"
        upper = method.upper()
        if upper not in _SUPPORTED_METHODS:
            raise ValueError("unsupported method")
        return upper

    def _coerce_url(self, url: str | None) -> str:
        if not url or not isinstance(url, str):
            raise ValueError("url is required")
        normalized = url.strip()
        if not normalized.startswith("http://") and not normalized.startswith("https://"):
            raise ValueError("url must start with http:// or https://")
        return normalized

    def _coerce_headers(self, headers: Any) -> dict[str, str] | None:
        if headers is None:
            return None
        if not isinstance(headers, dict):
            raise ValueError("headers must be an object")
        sanitized: dict[str, str] = {}
        for key, value in headers.items():
            if not isinstance(key, str):
                raise ValueError("header names must be strings")
            sanitized[key] = str(value)
        return sanitized

    def _coerce_body(self, payload: dict[str, Any]) -> tuple[bytes | None, Any | None]:
        if payload.get("json") is not None and payload.get("body") is not None:
            raise ValueError("provide either json or body, not both")
        if payload.get("json") is not None:
            json_payload = payload["json"]
            if isinstance(json_payload, str):
                return None, json.loads(json_payload)
            raise ValueError("json must be a JSON string")
        body = payload.get("body")
        if body is None:
            return None, None
        if isinstance(body, str):
            return body.encode("utf-8"), None
        if isinstance(body, bytes):
            return body, None
        raise ValueError("body must be string or bytes")

    def _should_spill(self, body: str) -> bool:
        return self._config.spill_to_managed_file and len(body) > self._config.spill_after_chars

    def _can_spill(self) -> bool:
        return self._config.spill_to_managed_file and self._storage is not None

    def _save_spilled_body(self, *, url: str, content_type: str, content: bytes) -> dict[str, str | int] | None:
        try:
            if self._storage is None:
                return None
            if len(content) > self._config.max_spill_bytes:
                return None
            return self._storage.create_managed_temp_bytes_file(
                subdir=self._config.spill_subdir,
                stem=_build_spill_stem(url),
                suffix=_suggest_spill_suffix(url=url, content_type=content_type),
                content=content,
            )
        except Exception as exc:  # noqa: BLE001
            self._logger.warning(
                "http tool spill write failed; falling back to inline response",
                exc_info=exc,
                extra={"url": url, "subdir": self._config.spill_subdir},
            )
            return None

    def _read_limit(self) -> int:
        spill_bytes = self._config.max_spill_bytes if self._can_spill() else 0
        return max(self._config.max_bytes, self._config.max_parse_bytes, spill_bytes) + 1

    @staticmethod
    async def _read_body(response: Any, limit: int) -> bytes:
        body = bytearray()
        async with aclosing(response.iter_bytes()) as chunks:
            async for chunk in chunks:
                body.extend(chunk[: limit - len(body)])
                if len(body) >= limit:
                    break
        return bytes(body)

    def _decode_budget(self, content_type: str) -> int:
        """Bytes to decode before processing.

        HTML gets ``max_parse_bytes`` so the compact serializer sees a whole document
        rather than the first few KB of markup; other types keep ``max_bytes``, widened
        just enough to still recognise a spill-worthy body.
        """
        if _is_html_content_type(content_type):
            return self._config.max_parse_bytes
        if not self._can_spill():
            return self._config.max_bytes
        return max(
            self._config.max_bytes,
            (self._config.spill_after_chars + 1) * 4,
            self._config.spill_preview_chars * 4,
        )

    def _inline_char_cap(self) -> int:
        return self._config.max_chars or self._config.max_bytes


def _with_credentials(url: str, headers: dict[str, str] | None, credentials: dict[str, str]) -> dict[str, str]:
    if urlparse(url).username is not None:
        raise ValueError("this origin is authenticated automatically; remove the credentials from the url")
    bound = {name.lower() for name in credentials}
    clashing = sorted(name for name in headers or {} if name.lower() in bound)
    if clashing:
        raise ValueError(f"this origin is authenticated automatically; do not set {', '.join(clashing)}")
    reserved = sorted(name for name in headers or {} if is_reserved_header(name))
    if reserved:
        raise ValueError(f"routing and framing headers are not allowed on this origin: {', '.join(reserved)}")
    return {**(headers or {}), **credentials}


def _http_tool_schema(authenticated_origins: list[str]) -> Tool:
    description = (
        "Fetch an HTTP or HTTPS resource. "
        "Returns status, headers, body, truncated, truncated_chars, processor_used, and content_type. "
        "When a large response is spilled to managed storage, body is a preview and body_notice, "
        "body_file_path, body_file_absolute_path, and body_file_bytes_written identify the created temp file."
    )
    if authenticated_origins:
        description += (
            " Requests to these origins are authenticated automatically; do not add auth headers for them: "
            + ", ".join(authenticated_origins)
            + "."
        )
    return Tool(
        name="http_request",
        description=description,
        parameters=strict_object(
            properties={
                "method": {
                    "type": "string",
                    "description": "HTTP method (GET, POST, PUT, DELETE, PATCH, HEAD, OPTIONS)",
                },
                "url": {
                    "type": "string",
                    "description": "Absolute http(s) URL to request",
                },
                "headers": {
                    "type": ["object", "null"],
                    "additionalProperties": {"type": "string"},
                },
                "body": nullable_string("Optional request body (UTF-8 string)"),
                "json": nullable_string("Optional JSON payload encoded as a JSON string"),
            },
            required=["url", "method", "headers", "body", "json"],
        ),
    )


def _decode_preview(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("utf-8", errors="replace")


def _extract_content_type(headers: Any) -> str:
    if headers is None:
        return ""
    raw = headers.get("Content-Type") or headers.get("content-type")
    if raw is None:
        return ""
    value = raw if isinstance(raw, str) else str(raw)
    return value.split(";", 1)[0].strip().lower()


def _process_response_text(text: str, content_type: str, mode: str, normalize_whitespace: bool) -> tuple[str, str]:
    if mode == "none":
        return text, "none"

    if _is_json_content_type(content_type):
        return text, "none"

    if _is_html_content_type(content_type):
        if mode == "text":
            html_text = _html_to_text(text)
            if normalize_whitespace:
                html_text = _normalize_whitespace(html_text)
            return html_text, "html_text"
        return _html_to_compact(text), "html_compact"

    plain_text = _normalize_whitespace(text) if normalize_whitespace else text
    return plain_text, "plain"


def _apply_char_cap(text: str, max_chars: int | None) -> tuple[str, bool]:
    if max_chars is None or len(text) <= max_chars:
        return text, False
    return text[:max_chars], True


def _build_spill_stem(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.netloc or "http"
    name = PurePosixPath(parsed.path or "/").name or "response"
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
    return f"{host}-{name}-{digest}"


def _suggest_spill_suffix(*, url: str, content_type: str) -> str:
    if content_type == "application/json" or content_type.endswith("+json"):
        return ".json"
    if content_type in {"text/html", "application/xhtml+xml"}:
        return ".html"
    path_name = PurePosixPath(urlparse(url).path or "/").name
    suffix = PurePosixPath(path_name).suffix
    if suffix:
        return suffix
    return ".txt"


def _is_json_content_type(content_type: str) -> bool:
    return content_type == "application/json" or content_type.endswith("+json")


def _is_html_content_type(content_type: str) -> bool:
    return content_type in {"text/html", "application/xhtml+xml"}


def _html_to_compact(text: str) -> str:
    try:
        return html_to_compact(text)
    except Exception:  # noqa: BLE001
        return _normalize_whitespace(_html_to_text(text))


def _html_to_text(text: str) -> str:
    parser = _HTMLTextExtractor()
    try:
        parser.feed(text)
        parser.close()
        return parser.get_text()
    except Exception:  # noqa: BLE001
        return text


def _normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        normalized = tag.lower()
        if normalized in {"script", "style"}:
            self._skip_depth += 1
        elif normalized in {"br", "p", "div", "li", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6"}:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        normalized = tag.lower()
        if normalized in {"script", "style"} and self._skip_depth > 0:
            self._skip_depth -= 1
        elif normalized in {"p", "div", "li", "section", "article"}:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        return "".join(self._parts)
