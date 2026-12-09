from __future__ import annotations

import os
import tomllib
import types
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ByteSize,
    ConfigDict,
    Field,
    PositiveInt,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from minibot.config.environment import expand_environment, expand_secrets, has_secret_references
from minibot.shared.http_auth import http_origin, is_header_name, is_loopback_host, is_reserved_header, is_valid_host

_BYTE_SIZE_ADAPTER = TypeAdapter(ByteSize)

# Mirrors the keys of minibot.llm.services.provider_registry.LLM_PROVIDERS plus chatgpt_codex,
# spelled out here so config validation stays free of llm_async imports.
ProviderApiFormat = Literal["openai", "openai_responses", "openrouter", "claude", "google", "chatgpt_codex"]
PROVIDER_API_FORMATS: tuple[str, ...] = get_args(ProviderApiFormat)


def _coerce_byte_size(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("byte size must be a positive integer or size string")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value.is_integer():
            # pi-lens-ignore: unchecked-throwing-call-python
            return int(value)
        raise ValueError("byte size numeric values must be whole numbers")
    try:
        return int(_BYTE_SIZE_ADAPTER.validate_python(value))
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid byte size value") from exc


_REMOVED_TOOL_REPLACEMENTS = {
    "filesystem": "list_files, file_info, write_file, move_file, delete_file, send_file",
    "memory": "memory_create, memory_update, memory_get, memory_search, memory_delete, memory_list_titles",
    "graph": "graph_link, graph_unlink, graph_merge, graph_neighbors, graph_path, graph_search",
    "schedule": "schedule_prompt, list_scheduled_prompts, cancel_scheduled_prompt, delete_scheduled_prompt",
}


def _reject_removed_tool_names(patterns: list[str]) -> list[str]:
    for pattern in patterns:
        name = pattern.strip()
        if name in _REMOVED_TOOL_REPLACEMENTS:
            raise ValueError(
                f"the '{name}' tool was removed; name its replacements: {_REMOVED_TOOL_REPLACEMENTS[name]}"
            )
    return patterns


ToolPatterns = Annotated[list[str], AfterValidator(_reject_removed_tool_names)]


def _expand_secret_references(data: object, secrets: Mapping[str, str] | None) -> object:
    if secrets is None:
        return data
    if isinstance(data, dict) and has_secret_references(data.get("vault", {})):
        # The vault cannot resolve its own location, so a reference here could never be satisfied.
        raise ValueError("[vault] settings cannot use ${secret:} references")
    return expand_secrets(data, secrets)


def _load_file_data(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix == ".toml":
        with path.open("rb") as config_file:
            data = tomllib.load(config_file)
        return data
    raise ValueError(f"unsupported config file type: {path.suffix or '<none>'}")


def _normalize_for_annotation(value: Any, annotation: Any) -> Any:
    if annotation is Any:
        return value

    origin = get_origin(annotation)
    if origin is Annotated:
        return _normalize_for_annotation(value, get_args(annotation)[0])

    if origin in (Union, types.UnionType):
        non_none_args = [arg for arg in get_args(annotation) if arg is not type(None)]
        if value is None or not non_none_args:
            return value
        return _normalize_for_annotation(value, non_none_args[0])

    if origin in (list, list):
        item_annotation = get_args(annotation)[0] if get_args(annotation) else Any
        if value == {}:
            return []
        if isinstance(value, list):
            return [_normalize_for_annotation(item, item_annotation) for item in value]
        return value

    if origin in (dict, dict):
        args = get_args(annotation)
        value_annotation = args[1] if len(args) == 2 else Any
        if isinstance(value, dict):
            return {key: _normalize_for_annotation(item, value_annotation) for key, item in value.items()}
        return value

    if isinstance(annotation, type) and issubclass(annotation, BaseModel) and isinstance(value, dict):
        normalized: dict[str, Any] = {}
        for key, item in value.items():
            field = annotation.model_fields.get(key)
            normalized[key] = _normalize_for_annotation(item, field.annotation) if field is not None else item
        return normalized

    return value


def _check_http_url(value: str) -> str:
    # ${secret:NAME} stays literal until the vault pass, so only check resolved values.
    if has_secret_references(value):
        return value
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise ValueError(f"must be an http(s) URL, got {value!r}")
    return value


ByteSizeValue = Annotated[int, BeforeValidator(_coerce_byte_size), Field(gt=0)]
HttpUrlValue = Annotated[str, AfterValidator(_check_http_url)]
TaskLimitValue = PositiveInt | Literal["unlimited"]


def task_limit(value: TaskLimitValue) -> int | None:
    """``None`` for ``"unlimited"``, the number otherwise."""
    return None if value == "unlimited" else int(value)


ENVIRONMENT_CHOICES: tuple[str, ...] = ("development", "debug", "production")
# Environments where the HTTP server serves /static with Cache-Control: no-store so a normal
# reload picks up dashboard edits. Kept here so the configurator and the server share one set.
STATIC_CACHE_DISABLED_ENVIRONMENTS: frozenset[str] = frozenset({"development", "debug"})


class RuntimeConfig(BaseModel):
    """Top-level runtime settings. TOML section: ``[runtime]``

    - ``log_level`` — root log level (default: ``"INFO"``).
    - ``environment`` — label used in log context (default: ``"development"``). It also drives
      the built-in HTTP UI: ``"development"`` and ``"debug"`` make the server send
      ``Cache-Control: no-store`` for dashboard static assets, so a normal reload picks up edits;
      any other value (for example ``"production"``) leaves normal caching on.
    - ``agent_timeout_seconds`` — hard wall-clock timeout for any agent turn (min/default: ``120``).
    - ``show_run_budget`` — append a short ``[budget] next iteration 13/60, tool calls 20/120, 95s of 420s`` note
      to the latest tool result on every loop iteration, so the model can pace itself; the hard limits stay as
      backstops (default: ``true``). Applies to the main agent and to task workers.
    - ``owner_id`` — the person this MiniBot assists (default: ``"primary"``).

    MiniBot is a personal assistant for exactly one owner. ``owner_id`` is a constant of the
    deployment: it is never derived from a message, a task payload or any caller-supplied field,
    and it becomes ``ToolContext.owner_id`` for every tool call on every entrypoint. It therefore
    owns long-term memory, the relation graph, scheduled jobs and the RAG corpus.

    Conversations are scoped separately, per channel and chat. One owner, many chat sessions: a
    private Telegram chat, a group and the console keep independent history while sharing that
    one owner's long-term data.
    """

    log_level: str = "INFO"
    environment: str = "development"
    agent_timeout_seconds: int = Field(default=120, ge=120)
    show_run_budget: bool = True
    owner_id: str = Field(default="primary", min_length=1)


class TelegramChannelConfig(BaseModel):
    """Telegram channel settings. TOML section: ``[channels.telegram]``

    - ``bot_token`` — BotFather token (required).
    - ``allowed_chat_ids`` / ``allowed_user_ids`` — access control lists.
    - ``mode`` — ``"long_polling"`` (default) or ``"webhook"``.
    - ``webhook_url`` — required when ``mode = "webhook"``.
    - ``require_authorized`` — reject messages from unlisted IDs (default: ``true``).
    - ``media_enabled`` — accept photo/document attachments (default: ``true``).
    - ``max_photo_bytes`` / ``max_document_bytes`` / ``max_total_media_bytes`` — per-message size caps.
    - ``max_attachments_per_message`` — attachment count cap (default: ``3``).
    - ``allowed_document_mime_types`` — MIME whitelist; empty means all types are allowed.
    - ``format_repair_enabled`` — auto-repair malformed Markdown before sending (default: ``true``).
    """

    enabled: bool = True
    bot_token: str = ""
    allowed_chat_ids: list[int] = Field(default_factory=list)
    allowed_user_ids: list[int] = Field(default_factory=list)
    mode: str = Field(default="long_polling")
    webhook_url: str | None = None
    require_authorized: bool = True
    media_enabled: bool = True
    max_photo_bytes: ByteSizeValue = 5242880
    max_document_bytes: ByteSizeValue = 10485760
    max_total_media_bytes: ByteSizeValue = 12582912
    max_attachments_per_message: PositiveInt = 3
    allowed_document_mime_types: list[str] = Field(default_factory=list)
    format_repair_enabled: bool = True
    format_repair_max_attempts: PositiveInt = 1


class ChannelsConfig(BaseModel):
    """Per-channel settings. TOML section: ``[channels.*]``

    ``telegram`` is validated here. Any other ``[channels.<name>]`` section is kept as a
    raw dict for the channel extension that owns it — reach it with ``section(name)``.
    """

    telegram: TelegramChannelConfig = Field(default_factory=lambda: TelegramChannelConfig(bot_token=""))

    model_config = ConfigDict(extra="allow")

    def section(self, name: str) -> dict[str, Any]:
        return dict((self.model_extra or {}).get(name) or {})


class OpenRouterProviderRoutingConfig(BaseModel):
    order: list[str] | None = None
    allow_fallbacks: bool | None = None
    require_parameters: bool | None = None
    data_collection: Literal["allow", "deny"] | None = None
    zdr: bool | None = None
    enforce_distillable_text: bool | None = None
    only: list[str] | None = None
    ignore: list[str] | None = None
    quantizations: list[str] | None = None
    sort: str | dict[str, Any] | None = None
    preferred_min_throughput: float | dict[str, float] | None = None
    preferred_max_latency: float | dict[str, float] | None = None
    max_price: dict[str, Any] | None = None
    provider_extra: dict[str, Any] = Field(default_factory=dict)


class OpenRouterLLMConfig(BaseModel):
    attribution_enabled: bool = True
    models: list[str] = Field(default_factory=list)
    provider: OpenRouterProviderRoutingConfig | None = None
    reasoning_enabled: bool | None = None
    plugins: list[dict[str, Any]] = Field(default_factory=list)


def _parse_iso8601_datetime(value: str) -> datetime:
    normalized = value.strip()
    if not normalized:
        raise ValueError("datetime value must not be empty")
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        return datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError("datetime value must be a valid ISO8601 string") from exc


class XAIWebSearchConfig(BaseModel):
    allowed_domains: list[str] = Field(default_factory=list)
    excluded_domains: list[str] = Field(default_factory=list)
    enable_image_understanding: bool = False

    @model_validator(mode="after")
    def _validate_limits(self) -> XAIWebSearchConfig:
        if len(self.allowed_domains) > 5:
            raise ValueError("allowed_domains supports at most 5 entries")
        if len(self.excluded_domains) > 5:
            raise ValueError("excluded_domains supports at most 5 entries")
        return self


class XAIXSearchConfig(BaseModel):
    allowed_x_handles: list[str] = Field(default_factory=list)
    excluded_x_handles: list[str] = Field(default_factory=list)
    from_date: str | None = None
    to_date: str | None = None
    enable_image_understanding: bool = False
    enable_video_understanding: bool = False

    @model_validator(mode="after")
    def _validate_limits(self) -> XAIXSearchConfig:
        if len(self.allowed_x_handles) > 10:
            raise ValueError("allowed_x_handles supports at most 10 entries")
        if len(self.excluded_x_handles) > 10:
            raise ValueError("excluded_x_handles supports at most 10 entries")
        from_dt = _parse_iso8601_datetime(self.from_date) if self.from_date else None
        to_dt = _parse_iso8601_datetime(self.to_date) if self.to_date else None
        if from_dt and to_dt:
            if (from_dt.tzinfo is None) != (to_dt.tzinfo is None):
                raise ValueError("from_date and to_date must both be timezone-aware or both timezone-naive")
            if from_dt > to_dt:
                raise ValueError("from_date must be less than or equal to to_date")
        return self


class XAILLMConfig(BaseModel):
    web_search_enabled: bool = False
    x_search_enabled: bool = False
    web_search: XAIWebSearchConfig = XAIWebSearchConfig()
    x_search: XAIXSearchConfig = XAIXSearchConfig()


class LLMMConfig(BaseModel):
    """Main LLM settings. TOML section: ``[llm]``

    - ``provider`` — provider name: ``"openai"``, ``"anthropic"``, ``"openrouter"``, ``"xai"``, etc.
    - ``api_key`` — provider API key.
    - ``base_url`` — optional base URL (for proxies or OpenAI-compatible local servers).
    - ``model`` — model identifier (default: ``"gpt-4o-mini"``).
    - ``temperature`` — sampling temperature (``null`` uses provider default).
    - ``max_new_tokens`` — max tokens to generate per turn.
    - ``max_tool_iterations`` — maximum tool-call rounds before forcing a final answer (default: ``15``).
    - ``request_timeout_seconds`` — HTTP timeout per LLM request (min: ``45``).
    - ``retry_attempts`` — extra attempts for a failed HTTP request, and for a main-agent step whose response
      ends with status ``failed`` or has no text and no tool calls (default: ``3``). Context-length and
      invalid-prompt failures are not retried.
    - ``retry_delay_seconds`` — initial delay between attempts; step retries back off exponentially up to
      ``min(4 * retry_delay_seconds, 10)`` seconds (default: ``2.0``).
    - ``system_prompt`` — inline system prompt (overridden by ``system_prompt_file``).
    - ``system_prompt_file`` — path to the main system prompt markdown file.
    - ``prompts_dir`` — directory for runtime prompt fragments.
    - ``reasoning_effort`` — reasoning budget hint for supported models (e.g. ``"high"``).
    - ``reasoning_summary`` — request a plaintext reasoning summary from Responses models
      (``"auto"``/``"concise"``/``"detailed"``).
    - ``main_responses_state_mode`` — how conversation state is passed for the main agent
      (``"full_messages"`` or ``"previous_response_id"``).
    - ``prompt_cache_enabled`` — enable provider-side prompt caching (default: ``true``).
    - ``strip_logs`` — shorten selected fields in the provider raw-response debug log (default: ``false``).
    - ``extra_headers`` — extra HTTP headers sent on every provider request (usually inherited from
      ``[providers.<name>.headers]``).
    - ``auth_path`` — path to an OAuth credentials file, used by the ``chatgpt_codex`` provider
      (usually inherited from ``[providers.chatgpt_codex.auth_path]``; defaults to
      ``~/.minibot/auth_codex.json``).
    - ``openrouter`` — OpenRouter-specific routing overrides (``[llm.openrouter]``).
    - ``xai`` — xAI web/X search integration (``[llm.xai]``).
    """

    provider: str = "openai"
    api_key: str = ""
    base_url: str | None = None
    model: str = "gpt-4o-mini"
    http2: bool = False
    temperature: float | None = None
    max_new_tokens: PositiveInt | None = None
    max_tool_iterations: PositiveInt = 15
    request_timeout_seconds: int = Field(default=45, ge=45)
    sock_connect_timeout_seconds: PositiveInt = 10
    sock_read_timeout_seconds: PositiveInt = 45
    retry_attempts: PositiveInt = 3
    retry_delay_seconds: float = Field(default=2.0, gt=0)
    system_prompt: str = "You are Minibot, a helpful assistant."
    system_prompt_file: str | None = "./prompts/main_agent_system.md"
    prompts_dir: str = "./prompts"
    reasoning_effort: str | None = None
    reasoning_summary: str | None = None
    main_responses_state_mode: Literal["full_messages", "previous_response_id"] = "full_messages"
    agent_responses_state_mode: Literal["full_messages", "previous_response_id"] = "previous_response_id"
    responses_state_mode: Literal["full_messages", "previous_response_id"] = "full_messages"
    prompt_cache_enabled: bool = True
    prompt_cache_retention: Literal["in-memory", "24h"] | None = None
    strip_logs: bool = False
    extra_headers: dict[str, str] = Field(default_factory=dict)
    auth_path: str | None = None
    openrouter: OpenRouterLLMConfig = OpenRouterLLMConfig()
    xai: XAILLMConfig = XAILLMConfig()


class ProviderConfig(BaseModel):
    """Named LLM provider credentials. TOML section: ``[providers.<name>]``

    Used to supply API keys and base URLs for secondary providers referenced
    by agent definitions (``model_provider``).

    - ``api_key`` — provider API key.
    - ``base_url`` — optional base URL override (e.g. for proxies or local endpoints).
    - ``headers`` — extra HTTP headers sent on every request to this provider. OpenCode Go
      requires ``x-opencode-session`` and rejects requests without it (``MissingSessionID``).
    - ``auth_path`` — used only by ``[providers.chatgpt_codex]``: path to the ChatGPT Codex OAuth
      credentials file written by ``minibot codex login``. Defaults to
      ``~/.minibot/auth_codex.json`` when unset.
    - ``api_format`` — which API dialect this endpoint speaks, and therefore which client is built:
      ``"openai"``, ``"openai_responses"``, ``"openrouter"``, ``"claude"``, ``"google"`` or
      ``"chatgpt_codex"``. Required unless the section name is itself one of those values, which lets
      several endpoints of the same format coexist: ``[providers.opencode_go]`` with
      ``api_format = "openai_responses"`` alongside ``[providers.zai]`` with ``api_format = "openai"``.
    - ``models`` — advisory list of model ids this endpoint serves. Not validated against the
      endpoint; it is what agents and runtime delegation overrides are offered to choose from.

    OpenAI-compatible third-party endpoints (set under ``[providers.openai]`` with
    ``[llm].provider = "openai"``, or ``[providers.openai_responses]`` with
    ``provider = "openai_responses"``):

    - OpenCode Zen (pay-as-you-go): ``base_url = "https://opencode.ai/zen/v1"``,
      e.g. ``model = "kimi-k2.7-code"``.
    - OpenCode Go (subscription): ``base_url = "https://opencode.ai/zen/go/v1"``,
      e.g. ``model = "mimo-v2.5"``. Some models (``gpt-5.6-luna``, ``grok-4.6``) are
      only exposed via the Responses variant of that base URL.
    - z.ai GLM Coding Plan: ``base_url = "https://api.z.ai/api/coding/paas/v4"`` (Chat
      Completions, recommended — documented function calling/streaming support) with
      ``model = "glm-5.3"`` or the cheaper ``"glm-5.3-flash"``. A Responses-style
      endpoint also exists at ``https://api.z.ai/api/v1`` but z.ai's docs don't confirm
      parity with OpenAI Responses semantics (``previous_response_id``, ``reasoning``),
      so prefer Chat Completions unless you've verified it works for your use case.
    """

    api_key: str = ""
    base_url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    auth_path: str | None = None
    api_format: ProviderApiFormat | None = None
    models: list[str] = Field(default_factory=list)


class AgentDefinitionConfig(BaseModel):
    name: str
    description: str = ""
    mode: Literal["agent"] = "agent"
    enabled: bool = True
    model_provider: str | None = None
    model: str | None = None
    temperature: float | None = None
    omit_temperature: bool = False
    max_new_tokens: PositiveInt | None = None
    reasoning_effort: str | None = None
    max_tool_iterations: PositiveInt | None = None
    timeout_seconds: PositiveInt | None = None
    tools_allow: ToolPatterns = Field(default_factory=list)
    tools_deny: ToolPatterns = Field(default_factory=list)
    mcp_servers: list[str] = Field(default_factory=list)
    openrouter_provider_overrides: dict[str, Any] = Field(default_factory=dict)
    openrouter_reasoning_enabled: bool | None = None

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="after")
    def _validate_tool_policy(self) -> AgentDefinitionConfig:
        if self.tools_allow and self.tools_deny:
            raise ValueError("only one of tools_allow or tools_deny can be set")
        extras = dict(self.model_extra or {})
        invalid_extra_keys: list[str] = []
        overrides: dict[str, Any] = {}
        valid_provider_keys = set(OpenRouterProviderRoutingConfig.model_fields)
        prefix = "openrouter_provider_"
        for key, value in extras.items():
            if not key.startswith(prefix):
                invalid_extra_keys.append(key)
                continue
            provider_key = key[len(prefix) :]
            if provider_key not in valid_provider_keys:
                invalid_extra_keys.append(key)
                continue
            overrides[provider_key] = value
        if invalid_extra_keys:
            invalid_keys = ", ".join(sorted(invalid_extra_keys))
            raise ValueError(f"unknown frontmatter keys: {invalid_keys}")
        try:
            provider_cfg = OpenRouterProviderRoutingConfig.model_validate(overrides)
        except ValidationError as exc:
            raise ValueError(f"invalid openrouter provider overrides: {exc}") from exc
        self.openrouter_provider_overrides = provider_cfg.model_dump(
            mode="python",
            exclude_none=True,
            exclude_defaults=True,
        )
        return self


class MainAgentConfig(BaseModel):
    name: str = "minibot"
    tools_allow: ToolPatterns = Field(default_factory=list)
    tools_deny: ToolPatterns = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_tool_policy(self) -> MainAgentConfig:
        if self.tools_allow and self.tools_deny:
            raise ValueError("only one of tools_allow or tools_deny can be set")
        return self


class SpecialistsConfig(BaseModel):
    """Specialist agent settings. TOML section: ``[orchestration.specialists]``

    - ``enabled`` — use owner-defined specialist agents (default: ``true``). Off drops the roster,
      ``fetch_agent_info`` and named delegation, while the generic task worker stays available
      whenever ``[tasks]`` is enabled. Specialists run on the task backend, so the default follows
      ``[tasks].enabled``: with tasks off and this key omitted, the roster is disabled. Setting it
      to ``true`` explicitly while ``[tasks].enabled = false`` fails config loading rather than
      exposing a roster nothing can act on.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True


class AgentManagementConfig(BaseModel):
    """Runtime agent management. TOML section: ``[orchestration.agent_management]``

    - ``reload`` — expose ``reload_agents`` so an owner can hand-edit definition files and re-read
      them (default: ``false``).
    - ``write`` — expose controlled create/update/delete tools for model-authored definitions
      (default: ``false``). A successful write refreshes the registry itself, so this does not
      require ``reload``.
    - ``directory`` — where model-authored definitions live (default: ``"./data/agents"``). Must not
      overlap ``[orchestration].directory``, so owner- and model-authored files stay distinguishable.
    - ``tools_allow`` — fnmatch patterns naming the native tools a managed agent may grant itself
      (default: empty, which grants none). A managed definition's own ``tools_allow`` must list exact
      names, and it may not use ``tools_deny``.
    - ``mcp_servers`` — MCP server names a managed agent may claim (default: empty). MCP access is
      claimed here, never through a tool name.
    - ``providers`` — providers a managed agent may target, including a ``spawn_task`` override
      (default: empty, meaning the main ``[llm]`` provider only, which is always allowed).
    """

    model_config = ConfigDict(extra="forbid")

    reload: bool = False
    write: bool = False
    directory: str = "./data/agents"
    tools_allow: ToolPatterns = Field(default_factory=list)
    mcp_servers: list[str] = Field(default_factory=list)
    providers: list[str] = Field(default_factory=list)

    @property
    def active(self) -> bool:
        return self.reload or self.write


class OrchestrationConfig(BaseModel):
    """Multi-agent orchestration settings. TOML section: ``[orchestration]``

    - ``directory`` — path to agent definition files (default: ``"./agents"``).
    - ``tool_ownership_mode`` — how tools are shared between agents:
      ``"shared"`` (default), ``"exclusive"``, or ``"exclusive_mcp"``.
    - ``shared_mcp_servers`` — MCP server names whose tools stay visible to the main agent even when a
      specialist claims them under an exclusive ownership mode (default: empty).
    - ``main_tool_use_guardrail`` — optional guardrail before tool execution:
      ``"disabled"`` (default) or ``"llm_classifier"``. With ``[tools.codemode]`` on, the classifier only sees
      ``run_tools_script`` and the direct tools, not the calls a script makes.
    - ``main_tool_use_guardrail_provider``, ``main_tool_use_guardrail_model`` and
      ``main_tool_use_guardrail_reasoning_effort`` — run the classifier on its own model instead of the main
      agent's, for example a cheap model with ``"low"`` reasoning. Each one left unset keeps the main agent's
      value. The provider is a ``[providers.<name>]`` section name (default: unset).
    - ``main_agent`` — tool allow/deny policy for the main agent (``[orchestration.main_agent]``).
    - ``specialists`` — whether owner-defined specialists are used at all
      (``[orchestration.specialists]``).
    - ``agent_management`` — optional runtime reload and model-authored definitions
      (``[orchestration.agent_management]``).
    """

    directory: str = "./agents"
    tool_ownership_mode: Literal["shared", "exclusive", "exclusive_mcp"] = "shared"
    shared_mcp_servers: list[str] = Field(default_factory=list)
    main_tool_use_guardrail: Literal["disabled", "llm_classifier"] = "disabled"
    main_tool_use_guardrail_provider: str | None = None
    main_tool_use_guardrail_model: str | None = None
    main_tool_use_guardrail_reasoning_effort: str | None = None
    main_agent: MainAgentConfig = MainAgentConfig()
    specialists: SpecialistsConfig = Field(default_factory=SpecialistsConfig)
    agent_management: AgentManagementConfig = Field(default_factory=AgentManagementConfig)

    @model_validator(mode="after")
    def _validate_management_directory(self) -> OrchestrationConfig:
        if not self.agent_management.active:
            return self
        owner = Path(self.directory).resolve()
        managed = Path(self.agent_management.directory).resolve()
        if owner == managed or owner in managed.parents or managed in owner.parents:
            raise ValueError(
                "[orchestration.agent_management].directory must not overlap [orchestration].directory; "
                "model-authored definitions need a separate location from owner-authored ones"
            )
        return self


class DecisionConfig(BaseModel):
    """Optional decision model consulted once per main-agent turn. TOML section: ``[decision]``

    - ``enabled`` — consult the decision model on every turn (default: ``false``). Today this only
      records what the model would have chosen next to what the agent actually did; it never changes
      a reply.
    - ``model`` — an OpenRouter decisions model (default: ``"~typesafe/jev-latest"``, billed per request;
      ``"inception/mercury-decide:free"`` also works). Each turn sends the user's message text and the
      main agent's tool names to OpenRouter.
    - ``base_url`` — root of a decisions API; requests go to ``<base_url>/decisions`` (default:
      ``"https://openrouter.ai/api/alpha"``).
    - ``api_key`` — OpenRouter API key, required when enabled. Accepts ``${secret:NAME}``.
    - ``timeout_seconds`` — per-request timeout; a timeout or any failure is logged and the turn goes on
      untouched (default: ``3.0``).
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    model: str = Field(default="~typesafe/jev-latest", min_length=1)
    base_url: HttpUrlValue = "https://openrouter.ai/api/alpha"
    api_key: str = ""
    timeout_seconds: float = Field(default=3.0, gt=0)

    @model_validator(mode="after")
    def _require_api_key_when_enabled(self) -> DecisionConfig:
        if self.enabled and not self.api_key.strip():
            raise ValueError(
                "[decision] api_key is required when enabled; use ${secret:NAME} to read it from the vault"
            )
        return self


class MemoryConfig(BaseModel):
    """Conversation history memory settings. TOML section: ``[memory]``

    - ``backend`` — storage backend (currently only ``"sqlite"``).
    - ``sqlite_url`` — SQLite database URL (default: ``"sqlite+aiosqlite:///./data/minibot.db"``).
    - ``max_history_messages`` — hard cap on stored messages per conversation (``null`` = unlimited).
    - ``max_history_tokens`` — token budget for history sent to the LLM (``null`` = unlimited).
    - ``context_ratio_before_compact`` — fraction of context window used before triggering
      automatic compaction (default: ``0.95``).
    - ``notify_compaction_updates`` — what the chat receives when history is compacted:
      ``"off"`` nothing (default), ``"brief"`` only the short "running" and "done" notices,
      ``"full"`` those notices plus the compaction summary.
    """

    backend: str = "sqlite"
    sqlite_url: str = "sqlite+aiosqlite:///./data/minibot.db"
    max_history_messages: int | None = Field(default=None, ge=1)
    max_history_tokens: int | None = Field(default=None, ge=1)
    context_ratio_before_compact: float = Field(default=0.95, gt=0, le=1)
    notify_compaction_updates: Literal["off", "brief", "full"] = "off"


class KeyValueMemoryConfig(BaseModel):
    """Key/value memory tool settings. TOML section: ``[tools.kv_memory]``

    - ``enabled`` — expose the ``memory_*`` tools (default: ``false``).
    - ``sqlite_url`` — SQLite database URL for stored entries.
    - ``pool_size`` / ``echo`` — SQLAlchemy engine settings.
    - ``default_limit`` / ``max_limit`` — page size and hard cap for memory searches.

    Entries are owned by ``[runtime].owner_id``, which is shared with every other owner-scoped
    tool rather than configured here.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    sqlite_url: str = "sqlite+aiosqlite:///./data/kv_memory.db"
    pool_size: PositiveInt = 5
    echo: bool = False
    default_limit: PositiveInt = 20
    max_limit: PositiveInt = 100

    @model_validator(mode="before")
    @classmethod
    def _reject_moved_owner_id(cls, data: Any) -> Any:
        if isinstance(data, dict) and "default_owner_id" in data:
            raise ValueError(
                "[tools.kv_memory].default_owner_id has moved to [runtime].owner_id, because it "
                "owns the relation graph, scheduled jobs and the RAG corpus too, not just this "
                "tool. Move the value there and delete this key."
            )
        return data


def _check_origin(value: str) -> str:
    if has_secret_references(value):
        return value
    parts = urlsplit(value)
    if (
        http_origin(value) is None
        or not is_valid_host(parts.hostname or "")
        or parts.username is not None
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        raise ValueError("origin must be scheme://host[:port] with an ASCII host and no path, query or credentials")
    if parts.scheme.lower() != "https" and not is_loopback_host(parts.hostname or ""):
        raise ValueError("origin must use https (plain http is allowed only for loopback hosts)")
    return value


def _check_credential_headers(headers: dict[str, str]) -> dict[str, str]:
    names = [name.lower() for name in headers]
    for name in headers:
        if not is_header_name(name):
            raise ValueError(f"invalid header name {name!r}")
        if is_reserved_header(name):
            raise ValueError(f"header {name!r} sets routing or framing and cannot be bound to an origin")
    if len(set(names)) != len(names):
        raise ValueError("header names repeat (they are case-insensitive)")
    return headers


class HTTPClientCredentialConfig(BaseModel):
    """Headers the ``http_request`` tool adds to requests sent to one origin.

    - ``origin`` — ``scheme://host[:port]``; only a request to exactly this origin gets the headers.
    - ``headers`` — header name to value. Accepts ``${secret:NAME}``.
    """

    model_config = ConfigDict(extra="forbid")

    origin: Annotated[str, AfterValidator(_check_origin)]
    headers: Annotated[dict[str, str], Field(min_length=1), AfterValidator(_check_credential_headers)]


class HTTPClientToolConfig(BaseModel):
    enabled: bool = False
    credentials: list[HTTPClientCredentialConfig] = Field(default_factory=list)
    timeout_seconds: PositiveInt = 10
    follow_redirects: bool = False
    max_redirects: PositiveInt = 5
    max_bytes: ByteSizeValue = 16384
    max_parse_bytes: ByteSizeValue = 2000000
    response_processing_mode: Literal["none", "auto", "text", "compact"] = "auto"
    max_chars: PositiveInt | None = None
    normalize_whitespace: bool = True
    spill_to_managed_file: bool = False
    spill_after_chars: PositiveInt = 16000
    spill_preview_chars: PositiveInt = 2000
    max_spill_bytes: ByteSizeValue = 5000000
    spill_subdir: str = "http_responses/tmp"

    @model_validator(mode="after")
    def _reject_duplicate_origins(self) -> HTTPClientToolConfig:
        seen: dict[str, int] = {}
        for index, item in enumerate(self.credentials):
            origin = None if has_secret_references(item.origin) else http_origin(item.origin)
            if origin is None:
                continue
            if origin in seen:
                raise ValueError(
                    f"[tools.http_client] credentials[{seen[origin]}] and credentials[{index}] repeat an origin"
                )
            seen[origin] = index
        return self


class TimeToolConfig(BaseModel):
    enabled: bool = True
    default_format: str = "%Y-%m-%dT%H:%M:%SZ"


class WaitToolConfig(BaseModel):
    enabled: bool = False
    max_milliseconds: PositiveInt = 30000


class ReportProblemToolConfig(BaseModel):
    enabled: bool = False


class CalculatorToolConfig(BaseModel):
    enabled: bool = True
    default_scale: PositiveInt = 28
    max_expression_length: PositiveInt = 200
    max_exponent_abs: PositiveInt = 1000


class PythonExecRLimitConfig(BaseModel):
    enabled: bool = False
    cpu_seconds: PositiveInt | None = 2
    memory_mb: PositiveInt | None = 256
    fsize_mb: PositiveInt | None = 16
    nproc: PositiveInt | None = 64
    nofile: PositiveInt | None = 256


class PythonExecCgroupConfig(BaseModel):
    enabled: bool = False
    driver: Literal["systemd"] = "systemd"
    cpu_quota_percent: PositiveInt | None = 100
    memory_max_mb: PositiveInt | None = 256


class PythonExecJailConfig(BaseModel):
    enabled: bool = False
    command_prefix: list[str] = Field(default_factory=list)


class PythonExecToolConfig(BaseModel):
    enabled: bool = True
    backend: Literal["host"] = "host"
    python_path: str | None = None
    venv_path: str | None = None
    sandbox_mode: Literal["none", "basic", "rlimit", "cgroup", "jail"] = "basic"
    default_timeout_seconds: PositiveInt = 8
    max_timeout_seconds: PositiveInt = 20
    max_output_bytes: ByteSizeValue = 64000
    max_code_bytes: ByteSizeValue = 32000
    artifacts_enabled: bool = True
    artifacts_default_subdir: str = "generated"
    artifacts_allowed_extensions: list[str] = Field(
        default_factory=lambda: [".png", ".jpg", ".jpeg", ".pdf", ".csv", ".txt", ".json", ".svg"]
    )
    artifacts_max_files: PositiveInt = 5
    artifacts_max_file_bytes: ByteSizeValue = 5000000
    artifacts_max_total_bytes: ByteSizeValue = 20000000
    artifacts_allow_in_jail: bool = False
    artifacts_jail_shared_dir: str | None = None
    pass_parent_env: bool = False
    env_allowlist: list[str] = Field(default_factory=lambda: ["PATH", "LANG", "LC_ALL", "PYTHONUTF8"])
    rlimit: PythonExecRLimitConfig = PythonExecRLimitConfig()
    cgroup: PythonExecCgroupConfig = PythonExecCgroupConfig()
    jail: PythonExecJailConfig = PythonExecJailConfig()


class BashToolConfig(BaseModel):
    enabled: bool = False
    default_timeout_seconds: PositiveInt = 15
    max_timeout_seconds: PositiveInt = 120
    max_output_bytes: ByteSizeValue = 128000
    pass_parent_env: bool = False
    env_allowlist: list[str] = Field(default_factory=lambda: ["PATH", "HOME", "USER", "LANG", "LC_ALL", "SHELL"])
    spill_to_managed_file: bool = False
    spill_after_chars: PositiveInt = 2000
    spill_preview_chars: PositiveInt = 500
    spill_subdir: str = "bash_output/tmp"


class ToolOutputSpillConfig(BaseModel):
    """Generic offload of oversized tool results to a managed temp file.

    Applies to every tool except those listed in ``exclude_tools``, and only when
    file storage is enabled and the agent also has a read-back tool available
    (``grep``, ``code_read``, ``read_file`` or ``bash``). ``activate_skill`` spills only
    past 64,000 characters (or ``spill_after_chars``, if larger), so skill instructions
    normally arrive inline; MCP tools spill only past their server's ``inline_result_chars``. Error results spill
    too, keeping ``ok: false`` and their short fields.
    """

    enabled: bool = True
    spill_after_chars: PositiveInt = 8000
    preview_chars: PositiveInt = 800
    subdir: str = "tool_output/tmp"
    # ``http_request`` runs its own spill and ``pre_response`` is signalling, so both stay out.
    # ``bash`` does not: excluding it let an oversized result (a browser snapshot, say) ride inline
    # into every later step of a tool loop.
    exclude_tools: list[str] = Field(default_factory=lambda: ["http_request", "pre_response"])


class ApplyPatchToolConfig(BaseModel):
    enabled: bool = False
    restrict_to_workspace: bool = True
    workspace_root: str = "."
    allow_outside_workspace: bool = False
    preserve_trailing_newline: bool = True
    max_patch_bytes: ByteSizeValue = 262144


class MCPServerConfig(BaseModel):
    name: str
    mode: Literal["bridge", "lazy"] = "bridge"
    transport: Literal["stdio", "http"] = "stdio"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    # Name of a `[vault]` entry whose value is sent as `Authorization: Bearer <value>`. The server
    # and the secret name both come from config, never from LLM input.
    auth_secret: str | None = None
    enabled_tools: list[str] = Field(default_factory=list)
    disabled_tools: list[str] = Field(default_factory=list)
    catalog_cache_ttl_seconds: Annotated[int, Field(ge=0)] = 60
    # Results up to this size stay inline (a web search result is about 25,000 characters); larger ones go
    # whole to the output-spill file, or are cut to it where spill cannot run.
    inline_result_chars: PositiveInt = 25000


class MCPToolConfig(BaseModel):
    enabled: bool = False
    name_prefix: str = "mcp"
    timeout_seconds: PositiveInt = 10
    reload: bool = False
    servers: list[MCPServerConfig] = Field(default_factory=list)


class FileStorageToolConfig(BaseModel):
    enabled: bool = False
    root_dir: str = "./data/files"
    max_write_bytes: ByteSizeValue = 64000
    allow_outside_root: bool = False
    save_incoming_uploads: bool = False
    uploads_subdir: str = "uploads"
    incoming_temp_subdir: str = "uploads/temp"


class GrepToolConfig(BaseModel):
    enabled: bool = False
    max_matches: PositiveInt = 200
    max_file_size_bytes: ByteSizeValue = 1000000


class BrowserToolConfig(BaseModel):
    output_dir: str = "./data/files/browser"


class AudioTranscriptionToolConfig(BaseModel):
    enabled: bool = False
    model: str = "small"
    device: Literal["auto", "cpu", "cuda"] = "auto"
    compute_type: str = "int8"
    beam_size: PositiveInt = 5
    vad_filter: bool = True
    auto_transcribe_short_incoming: bool = True
    auto_transcribe_max_duration_seconds: PositiveInt = 45
    # whisper.cpp server inference URL (e.g. http://10.0.1.22:8080/inference). When set, audio is
    # sent there instead of loading faster-whisper locally; model/device/compute_type are ignored.
    server_url: HttpUrlValue | None = None


class SkillsToolConfig(BaseModel):
    """Skill discovery for the main agent.

    ``preload_catalog`` embeds skill names and descriptions in the system prompt. Without it the
    prompt only tells the model to call ``list_skills``, so it cannot tell whether a relevant skill
    exists — while the specialist roster *is* in the prompt, which makes delegating look like the
    obvious route even for work a skill covers.

    Skills are discovered from three sources, in precedence order: project (``./.minibot/skills``
    and ``./.agents/skills``, or ``paths`` when set), user (the same directory names under
    ``$HOME``), and native — the skills bundled inside the MiniBot package. Setting
    ``paths`` replaces the project and user lists; ``native`` is independent of it, so configuring
    ``paths`` never silently drops the bundled skills.

    ``native_disabled`` opts out of individual bundled skills by name, and is the only way to
    switch one off: bundled skills carry no ``enabled`` frontmatter, because nobody edits files
    inside an installed package. A project- or user-level skill of the same name always wins over
    a bundled one, which is the supported way to override one rather than disable it.

    ``write_path`` is where the agent creates or installs skills, and is added as the
    highest-priority discovery path so a skill written at runtime is found without a restart. It
    defaults to ``~/.minibot/skills``, so it outranks the project-level ``./.minibot/skills``.

    ``install`` attaches the ``install_skill`` tool, which downloads skills from GitHub or an
    archive URL into ``write_path``. It is off by default because an installed skill is
    third-party instructions the agent will later follow; while it is off, the bundled
    ``install-skill`` skill is hidden as well.
    """

    enabled: bool = True
    paths: list[str] = Field(default_factory=list)
    preload_catalog: bool = True
    native: bool = True
    native_disabled: list[str] = Field(default_factory=list)
    write_path: str = "~/.minibot/skills"
    install: bool = False

    @property
    def disabled_native_skills(self) -> list[str]:
        return [*self.native_disabled, *([] if self.install else ["install-skill"])]


class RagEmbeddingConfig(BaseModel):
    model: str = "sentence-transformers/all-MiniLM-L12-v2"
    dim: int = 384
    truncate_dim: int | None = None
    max_sequence_tokens: PositiveInt = 128


class RagRerankConfig(BaseModel):
    enabled: bool = False
    model: str = "cross-encoder/ms-marco-MiniLM-L2-v2"
    candidate_limit: PositiveInt = 50
    max_results: PositiveInt = 7


class RagToolConfig(BaseModel):
    """Retrieval-augmented generation settings. TOML section: ``[tools.rag]``

    - ``backend`` — vector store: ``"sqlite"`` (default; no service required) or ``"qdrant"``.
    - ``sqlite_url`` — SQLite database URL used when ``backend = "sqlite"``.
    - ``qdrant_url`` — Qdrant HTTP endpoint used when ``backend = "qdrant"``.

    The SQLite backend scores with an exact scan over the rows left after the scope filters, so it
    trades throughput at very large corpora for exact recall under filtering; Qdrant keeps an
    approximate index and is the option to reach for when the corpus outgrows that.
    """

    enabled: bool = False
    backend: Literal["sqlite", "qdrant"] = "sqlite"
    sqlite_url: str = "sqlite+aiosqlite:///./data/rag.db"
    echo: bool = False
    qdrant_url: str = "http://localhost:6333"
    collection_name: str = "minibot_chunks"
    embedding: RagEmbeddingConfig = RagEmbeddingConfig()
    rerank: RagRerankConfig = RagRerankConfig()
    chunk_size_tokens: PositiveInt = 96
    chunk_overlap_tokens: int = Field(default=20, ge=0)
    search_limit: int = 5
    truncate_result_tokens: bool = False
    max_result_tokens: PositiveInt = 1500

    model_config = ConfigDict(extra="forbid")


class CodemodeToolConfig(BaseModel):
    """Model-written Python scripts that call tools. TOML section: ``[tools.codemode]``

    Adds one tool, ``run_tools_script``, that runs a short Python script in a sandbox (Pydantic's Monty
    interpreter); the script calls the agent's other tools as ``await tools.<name>(...)`` and only its
    printed output and final value come back to the model. The tools a script can call are then no longer
    offered as direct calls; the delegation tools, ``activate_skill``/``list_skills``/``self_insert_artifact``
    and those matching ``exclude`` stay direct.
    Requires the ``codemode`` extra: ``poetry install --extras codemode``.

    - ``enabled`` — switch the agent to codemode (default: ``false``).
    - ``timeout_seconds`` — wall-clock limit for one script, nested tool calls included; the time a nested call
      spends waiting for an owner approval or a safety classifier check is not counted (default: ``120``).
      With codemode every tool call runs in a script, so this also bounds a single long call such as ``bash``;
      the model can ask for another limit per script with the tool's ``timeout_seconds`` argument.
    - ``max_timeout_seconds`` — the highest limit a script may ask for; larger requests are lowered to it
      (default: ``600``). The turn's own deadline (``[runtime] agent_timeout_seconds``) still applies.
    - ``max_tool_calls`` — how many tool calls one script may make; the next call raises a catchable
      ``codemode:tool_call_limit`` error (default: ``50``). These calls do not count against the turn's own
      tool-call limit, so a turn may make up to this many per script.
    - ``max_memory_mb`` — heap limit of the script itself, in MiB (default: ``64``).
    - ``max_output_chars`` — cap on the printed output and on the returned value; longer text keeps its start
      and end (default: ``20000``).
    - ``exclude`` — fnmatch patterns of tool names scripts cannot call; they stay direct tools (default: empty).
      The delegation tools, ``activate_skill``/``list_skills``/``self_insert_artifact`` and
      ``run_tools_script`` itself are always excluded.
    """

    enabled: bool = False
    timeout_seconds: PositiveInt = 120
    max_timeout_seconds: PositiveInt = 600
    max_tool_calls: PositiveInt = 50
    max_memory_mb: PositiveInt = 64
    max_output_chars: PositiveInt = 20000
    exclude: list[str] = Field(default_factory=list)

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _timeout_within_max(self) -> CodemodeToolConfig:
        if self.timeout_seconds > self.max_timeout_seconds:
            raise ValueError("tools.codemode.timeout_seconds must not exceed max_timeout_seconds")
        return self


class SafetyClassifierToolConfig(BaseModel):
    """An LLM check on risky tool calls and on untrusted tool results. TOML section: ``[tools.safety_classifier]``

    A second, cheap model looks at a call before it runs and at a result before the agent sees it, and answers
    with a structured ``safe``/``unsafe`` verdict and a reason. A ``safe`` verdict lets the call or result
    through; anything else, including failures and timeouts, asks the user with the ``[tools.approval]``
    buttons, the classifier's reason shown in the prompt. The classifier never blocks on its own. It is a
    best-effort filter, not a security boundary: it can itself be steered by injected text in what it checks.

    - ``enabled`` — turn the checks on (default: ``false``). Covers the main agent and task workers alike,
      so a delegated agent reading mail is checked too; calls a ``run_tools_script`` script makes are checked
      one by one.
    - ``provider`` / ``model`` / ``reasoning_effort`` — the classifier's own LLM: a ``[providers.<name>]``
      key or an API format name (``openai``, ``claude``, ...), its model and reasoning effort. Each one left
      unset keeps the main ``[llm]`` value (default: unset). An unknown ``provider`` fails config loading, and
      so does a ``provider`` without a ``model``, since the main ``[llm]`` model may not exist there.
    - ``check_input`` — fnmatch patterns of tool names whose arguments are checked before the call runs
      (default: ``["bash", "python_execute", "http_request", "install_skill", "schedule_prompt"]``). An
      ``unsafe`` call, such as ``bash`` reading ``.env`` and sending it out with ``curl``, runs only if the user
      approves it; a denial returns the same ``tool_approval:denied`` error as ``[tools.approval]``.
    - ``check_output`` — fnmatch patterns of tool names whose result is checked after the call for text
      aimed at an AI agent, i.e. prompt injection (default: ``["http_request"]``; add sources of untrusted text
      such as ``mcp_exa__*`` or ``mcp_mail__imap_get_message*``). A flagged result is held back until the user
      releases it, the prompt showing its first 300 characters on one escaped ``Excerpt:`` line; a denial
      replaces it with a ``tool_output_withheld`` error.
    - ``max_output_chars`` — the size of one classifier call (default: ``20000``). A longer result, or
      longer serialized call arguments, is split into chunks of this size, classified concurrently; any
      flagged chunk flags the whole. Consecutive chunks overlap by a quarter of ``max_output_chars``, at most
      500 characters, so text written across a chunk boundary is still seen whole.
    - ``max_output_chunks`` — the most chunks one check may use (default: ``5``). A result or set of
      arguments needing more chunks (a little under ``max_output_chars * max_output_chunks`` characters,
      because of the overlap) is not sent to the classifier: the user is asked as if the check had failed,
      so nothing passes unchecked.
    - ``timeout_seconds`` — limit for one classifier call, retries included (default: ``30``).

    The classifier's provider receives the checked call arguments, with sensitive keys such as
    ``authorization`` or ``token`` redacted, and the checked results in full. MCP tools match their exposed
    name, also in ``lazy`` mode. When the classifier fails, times out or still returns no valid verdict after
    two retries, the user is asked as if it had flagged the call. Channels without approval buttons, such as the
    console, deny every flagged call and withhold every flagged result. Errors a tool raises are not
    checked, only results it returns. Each check is one more model call per chunk; ``http_request`` is in both
    default lists, so each request costs at least two. Waiting for the user counts against the turn or task
    deadline as with ``[tools.approval]``; neither that wait nor the classifier's calls count against a
    ``run_tools_script`` script's ``timeout_seconds``.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    provider: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    check_input: ToolPatterns = Field(
        default_factory=lambda: ["bash", "python_execute", "http_request", "install_skill", "schedule_prompt"]
    )
    check_output: ToolPatterns = Field(default_factory=lambda: ["http_request"])
    max_output_chars: PositiveInt = 20000
    max_output_chunks: PositiveInt = 5
    timeout_seconds: PositiveInt = 30


class ToolApprovalConfig(BaseModel):
    """Human approval before dangerous tool calls. TOML section: ``[tools.approval]``

    - ``require_approval`` — fnmatch patterns of tool names that need an approval in the Telegram or
      web chat before running (default: empty, feature off). MCP tools match their exposed name, e.g.
      ``mcp_mail__smtp_send_message``, also when the server runs in ``lazy`` mode.
    - ``timeout_seconds`` — how long to wait for an answer before denying (default: ``90``). The
      wait counts against the surrounding deadline, ``runtime.agent_timeout_seconds`` for the main
      agent and the task timeout for a delegated one, so keep this below both. While the main agent
      waits, other chats' turns queue behind it.

    Calls are denied when nobody answers, when the turn came from a channel without approval buttons
    (the console, for example), or when the user taps Deny; the model then receives a
    ``tool_approval:denied`` error, and the remaining tool calls of the same model response are skipped
    without running or asking. Patterns match the canonical tool name (``http_request``, not an alias),
    and unknown keys inside ``[tools.approval]`` are rejected so a misspelled option cannot silently
    turn the gate off. The section name itself must be spelled exactly ``[tools.approval]``. The removed
    ``filesystem``, ``memory``, ``graph`` and ``schedule`` tool names are rejected here and in every
    ``tools_allow``/``tools_deny``; name their replacements, such as ``delete_file``, ``memory_delete``,
    ``graph_link`` or ``schedule_prompt``, instead.
    """

    model_config = ConfigDict(extra="forbid")

    require_approval: ToolPatterns = Field(default_factory=list)
    timeout_seconds: PositiveInt = 90


class ToolsConfig(BaseModel):
    approval: ToolApprovalConfig = ToolApprovalConfig()
    kv_memory: KeyValueMemoryConfig = KeyValueMemoryConfig()
    http_client: HTTPClientToolConfig = HTTPClientToolConfig()
    time: TimeToolConfig = TimeToolConfig()
    wait: WaitToolConfig = WaitToolConfig()
    report_problem: ReportProblemToolConfig = ReportProblemToolConfig()
    calculator: CalculatorToolConfig = CalculatorToolConfig()
    python_exec: PythonExecToolConfig = PythonExecToolConfig()
    bash: BashToolConfig = BashToolConfig()
    tool_output_spill: ToolOutputSpillConfig = ToolOutputSpillConfig()
    apply_patch: ApplyPatchToolConfig = ApplyPatchToolConfig()
    file_storage: FileStorageToolConfig = FileStorageToolConfig()
    grep: GrepToolConfig = GrepToolConfig()
    browser: BrowserToolConfig = BrowserToolConfig()
    audio_transcription: AudioTranscriptionToolConfig = AudioTranscriptionToolConfig()
    mcp: MCPToolConfig = MCPToolConfig()
    skills: SkillsToolConfig = Field(default_factory=SkillsToolConfig)
    rag: RagToolConfig = RagToolConfig()
    codemode: CodemodeToolConfig = CodemodeToolConfig()
    safety_classifier: SafetyClassifierToolConfig = SafetyClassifierToolConfig()


class RabbitMQConsumerConfig(BaseModel):
    """Broker connection settings for ``tasks.backend = "rabbitmq"``. TOML section: ``[rabbitmq]``

    Requires the ``rabbitmq`` extra: ``poetry install --extras rabbitmq``.
    Enabling the task system itself lives in ``[tasks]``.

    - ``broker_url`` — AMQP connection URL (default: ``"amqp://guest:guest@localhost:5672/"``).
    - ``queue_name`` — queue to consume from (default: ``"minibot"``).
    - ``exchange_name`` — fanout exchange name (default: ``"minibot.tasks"``).
    - ``prefetch_count`` — max unacknowledged messages per worker (default: ``1``).
    """

    broker_url: str = "amqp://guest:guest@localhost:5672/"
    queue_name: str = "minibot"
    exchange_name: str = "minibot.tasks"
    prefetch_count: PositiveInt = 1


class ScheduledPromptsConfig(BaseModel):
    """Scheduler persistence and polling settings. TOML section: ``[scheduler.prompts]``

    - ``enabled`` — enable the scheduler (default: ``true``).
    - ``sqlite_url`` — SQLite database URL for job storage.
    - ``poll_interval_seconds`` — how often due jobs are checked (default: ``60``).
    - ``lease_timeout_seconds`` — lease duration before a stalled job is retried (default: ``120``).
    - ``batch_size`` — max jobs processed per poll cycle (default: ``10``).
    - ``max_attempts`` — retries before a job is marked failed (default: ``3``).
    - ``min_recurrence_interval_seconds`` — floor for recurring job intervals (default: ``60``).
    """

    enabled: bool = True
    sqlite_url: str = "sqlite+aiosqlite:///./data/scheduled_prompts.db"
    poll_interval_seconds: PositiveInt = 60
    lease_timeout_seconds: PositiveInt = 120
    batch_size: PositiveInt = 10
    max_attempts: PositiveInt = 3
    min_recurrence_interval_seconds: PositiveInt = 60
    pool_size: PositiveInt = 5
    echo: bool = False


class SchedulerConfig(BaseModel):
    prompts: ScheduledPromptsConfig = ScheduledPromptsConfig()


class SqliteTaskQueueConfig(BaseModel):
    """Queue storage settings for ``tasks.backend = "sqlite"``. TOML section: ``[tasks.sqlite]``

    - ``sqlite_url`` — SQLite database URL for the task queue.
    - ``poll_interval_seconds`` — how often the consumer checks for queued tasks (default: ``5``).
    - ``lease_timeout_seconds`` — lease duration before a stalled task is claimable again (default: ``2100``).
    - ``batch_size`` — max tasks leased per poll cycle (default: ``4``).
    - ``max_attempts`` — redeliveries before a task is marked failed (default: ``3``). This is queue-level
      redelivery, distinct from the in-process provider rate-limit retry in ``app/tasks/manager.py``.
    - ``done_retention_seconds`` — how long terminal task rows and their compact event history are kept before
      purging (default: ``2592000``).
    """

    sqlite_url: str = "sqlite+aiosqlite:///./data/tasks.db"
    poll_interval_seconds: PositiveInt = 5
    lease_timeout_seconds: PositiveInt = 2100
    batch_size: PositiveInt = 4
    max_attempts: PositiveInt = 3
    done_retention_seconds: PositiveInt = 2592000
    pool_size: PositiveInt = 5
    echo: bool = False


class TasksConfig(BaseModel):
    """Async task system settings. TOML section: ``[tasks]``

    Gates both the task consumer service and the ``spawn_task``/``delegate``/``cancel_task``/``message_task``/
    ``list_tasks``/``get_task`` tools. ``spawn_task`` and ``delegate`` are also the only ways to hand work to a
    specialist agent, so disabling this section turns multi-agent orchestration off entirely.

    - ``enabled`` — enable the async task system (default: ``true``; the ``sqlite`` backend
      needs no broker and no extra).
    - ``backend`` — queue backend: ``"sqlite"`` (default; no broker required) or
      ``"rabbitmq"`` (see ``[rabbitmq]``).
    - ``worker_timeout_seconds`` — hard per-task processing timeout (default: ``1800``).
    - ``worker_max_steps`` — optional execution-step ceiling; ``"unlimited"`` disables it (default).
    - ``worker_max_tool_calls`` — optional tool-call ceiling; ``"unlimited"`` disables it (default).
    - ``max_concurrent_workers`` — maximum parallel task handlers (default: ``4``).
    - ``delegation_mode`` — which delegation tools the main agent gets. ``"auto"`` (default) attaches both:
      ``delegate`` when the model needs the result to keep working (it comes back as a new turn) and
      ``spawn_task`` when the worker's answer is the final deliverable (it goes straight to the chat).
      ``"delegate"`` attaches only ``delegate``, so every result returns to the main agent as a new turn; past
      the continuation limit it delivers straight to the chat instead of failing. Replaces the removed
      ``continue_turn_mode = "always"``; ``continue_turn_mode`` and ``continue_turn_default`` are rejected.
    - ``history`` — keep a persistent history per worker conversation (default: ``false``; needs
      ``backend = "sqlite"``). A conversation is a named agent in a chat, ``task:<channel>:<chat_id>:<agent_name>``,
      or that plus a ``session`` name passed to ``spawn_task``; general workers only get one when given a
      ``session``. Each task sees the conversation's earlier prompts and answers (each capped at 8000 characters),
      stored in the ``[memory]`` database, and tasks of one conversation run one at a time, later ones waiting in
      the queue. A large history is summarized before the next task when the model's context limit is known, and
      ``spawn_task`` gains ``fresh`` to clear it first. With ``false`` every worker starts with no history.
    - ``worker_extensions`` — bundled tool extensions a worker loads on top of the scheduler and utility ones
      (default: ``[]``). ``"kv_memory"`` adds the ``[tools.kv_memory]`` tools, ``"rag"`` the ``[tools.rag]``
      tools and ``"codemode"`` the ``run_tools_script`` tool (``[tools.codemode]``), which calls the tools that
      specialist itself has. Only a specialist that names them in ``tools_allow`` gets them (a
      ``tools_deny``-only specialist gets every tool it does not deny, these included); a ``spawn_task`` without
      an agent never does. Each listed extension needs its ``[tools.*]`` section enabled, and must appear once.
      Storage is prepared on the first call in each worker; RAG also loads its embedding model in every worker
      that calls it.
    - ``sqlite`` — queue storage settings used when ``backend = "sqlite"``; see ``[tasks.sqlite]``.
    """

    enabled: bool = True
    backend: Literal["rabbitmq", "sqlite"] = "sqlite"
    worker_timeout_seconds: PositiveInt = 1800
    worker_max_steps: TaskLimitValue = "unlimited"
    worker_max_tool_calls: TaskLimitValue = "unlimited"
    max_concurrent_workers: PositiveInt = 4
    delegation_mode: Literal["auto", "delegate"] = "auto"
    history: bool = False
    worker_extensions: list[Literal["kv_memory", "rag", "codemode"]] = Field(default_factory=list)
    sqlite: SqliteTaskQueueConfig = SqliteTaskQueueConfig()

    @model_validator(mode="before")
    @classmethod
    def _reject_removed_continue_turn_keys(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "continue_turn_mode" in data:
                raise ValueError(
                    'tasks.continue_turn_mode was removed: replace continue_turn_mode = "always" with '
                    'delegation_mode = "delegate", or delete it if it is "auto"; also delete '
                    "continue_turn_default if present"
                )
            if "continue_turn_default" in data:
                raise ValueError(
                    "tasks.continue_turn_default was removed: delete it, the model now picks the `delegate` tool "
                    "(result comes back to it) or `spawn_task` (answer goes to the user); "
                    'set delegation_mode = "delegate" to offer only `delegate`'
                )
        return data

    @model_validator(mode="after")
    def _validate_lease_outlives_worker(self) -> TasksConfig:
        # A lease shorter than the worst-case task duration expires while the worker is still
        # running, so the next poll hands the same row to a second worker and the task runs twice.
        if self.backend == "sqlite" and self.sqlite.lease_timeout_seconds <= self.worker_timeout_seconds:
            raise ValueError(
                "tasks.sqlite.lease_timeout_seconds must be greater than tasks.worker_timeout_seconds "
                "or a running task can be leased twice"
            )
        if self.history and self.backend != "sqlite":
            raise ValueError('tasks.history requires tasks.backend = "sqlite"')
        if len(set(self.worker_extensions)) != len(self.worker_extensions):
            raise ValueError("tasks.worker_extensions must not list an extension twice")
        return self


class LoggingConfig(BaseModel):
    """Structured logging settings. TOML section: ``[logging]``

    - ``structured`` — enable structured (JSON-like) log output (default: ``true``).
    - ``logfmt_enabled`` — use logfmt key=value format instead of JSON (default: ``true``).
    - ``log_level`` — log level for the logging subsystem (default: ``"INFO"``).
    - ``kv_separator`` — separator between key and value in logfmt (default: ``"="``).
    - ``record_separator`` — separator between fields in logfmt (default: ``" "``).
    """

    structured: bool = True
    logfmt_enabled: bool = True
    log_level: str = "INFO"
    kv_separator: str = "="
    record_separator: str = " "


class ExtensionsConfig(BaseModel):
    """Python extensions loaded at startup. TOML section: ``[extensions]``

    - ``modules`` — importable module names, each exposing a ``register(mb)`` function.
      Resolved via normal Python import, so both pip-installed packages and local
      modules on ``PYTHONPATH`` work.
    - ``config`` — per-extension settings, keyed by extension name. The extension
      receives its own slice as ``mb.config``; keys inside are arbitrary.

    A module that cannot be imported, has no ``register``, or whose ``register``
    raises fails startup: a silently missing tool is worse than a crash on boot.
    """

    modules: list[str] = Field(default_factory=list)
    config: dict[str, dict[str, Any]] = Field(default_factory=dict)


class VaultConfig(BaseModel):
    """Encrypted credential vault. TOML section: ``[vault]``

    - ``enabled`` — unlock the vault at startup (default: ``false``).
    - ``path`` — the encrypted vault file (default: ``"secrets.vault.yml"``). Write it with
      ``minibot vault edit``; keep it out of git.
    - ``password_file`` — read the unlock password from this file instead of prompting. Supported,
      but not on equal footing with the interactive prompt: any tool that can read the filesystem
      can read this file. Same for the ``MINIBOT_VAULT_PASSWORD`` environment variable.

    Secrets are destination-bound: an admin binds a secret to a consumer in config (for example
    ``[[tools.mcp.servers]] auth_secret``), and the value is resolved there. The LLM can list
    secret names and nothing else.
    """

    enabled: bool = False
    path: str = "secrets.vault.yml"
    password_file: str = ""


class HTTPServerConfig(BaseModel):
    """Built-in HTTP server. TOML section: ``[http]``

    - ``enabled`` — serve HTTP alongside the daemon (default: ``false``). Needs the ``http`` extra.
    - ``host`` / ``port`` — where to bind (default: ``127.0.0.1:8080``); port ``0`` picks a free one.
      Only literal ``127.0.0.1`` and ``::1`` can run without credentials.
    - ``auth_token`` — bearer token required on every route except ``/health``. Accepts ``${secret:NAME}``.
    - ``basic_auth_user`` / ``basic_auth_password`` — HTTP Basic credentials, used instead of the bearer
      token when set (browsers prompt for these natively). Accepts ``${secret:NAME}``.
    - ``chat_upload_*`` — browser-chat media limits and temporary upload retention. Uploads require
      ``[tools.file_storage] enabled``; audio also requires automatic transcription.

    Routes come from core features and from extensions calling ``mb.add_route`` or ``mb.add_page``.
    There is no TLS here: put a reverse proxy in front when this is reachable from outside the host.

    Static dashboard assets under ``/static`` are served with ``Cache-Control: no-store`` when
    ``[runtime].environment`` is ``"development"`` or ``"debug"``, and with normal caching
    otherwise. They are gzip-compressed when the browser accepts it; pages are not.
    """

    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=0, le=65535)
    auth_token: str = ""
    basic_auth_user: str = ""
    basic_auth_password: str = ""
    chat_upload_max_attachments: PositiveInt = 3
    chat_upload_max_image_bytes: ByteSizeValue = 5_000_000
    chat_upload_max_audio_bytes: ByteSizeValue = 10_000_000
    chat_upload_max_total_bytes: ByteSizeValue = 12_000_000
    chat_upload_retention_hours: Annotated[int, Field(ge=0)] = 24

    @model_validator(mode="after")
    def _require_auth_off_loopback(self) -> HTTPServerConfig:
        has_auth = self.auth_token or (self.basic_auth_user and self.basic_auth_password)
        if self.enabled and not has_auth and self.host not in {"127.0.0.1", "::1"}:
            raise ValueError(
                f"[http] auth_token or basic_auth_user/basic_auth_password is required when host is "
                f"{self.host!r} rather than a literal loopback address"
            )
        return self


class CodexConfig(BaseModel):
    """ChatGPT Codex client settings. TOML section: ``[codex]``

    - ``version`` — Codex client version sent when listing models. The endpoint hides models newer than the
      client version, so raise it when a new model is missing from the list (default: ``0.160.0``).
    """

    version: str = Field(default="0.160.0", min_length=1)

    model_config = ConfigDict(extra="forbid")


class Settings(BaseModel):
    runtime: RuntimeConfig = RuntimeConfig()
    channels: ChannelsConfig = Field(default_factory=ChannelsConfig)
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    codex: CodexConfig = CodexConfig()
    llm: LLMMConfig = LLMMConfig()
    orchestration: OrchestrationConfig = OrchestrationConfig()
    decision: DecisionConfig = DecisionConfig()
    memory: MemoryConfig = MemoryConfig()
    tools: ToolsConfig = ToolsConfig()
    scheduler: SchedulerConfig = SchedulerConfig()
    logging: LoggingConfig = LoggingConfig()
    tasks: TasksConfig = TasksConfig()
    rabbitmq: RabbitMQConsumerConfig = RabbitMQConsumerConfig()
    vault: VaultConfig = VaultConfig()
    http: HTTPServerConfig = HTTPServerConfig()
    extensions: ExtensionsConfig = ExtensionsConfig()

    # Values are validated after ${secret:} expansion, so an error must never echo its input.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    @model_validator(mode="after")
    def _validate_provider_api_formats(self) -> Settings:
        """A provider section must name a real API format, by its own name or by ``api_format``.

        Without this, an unrecognized section name falls through to the OpenAI Chat Completions
        client, and the delegation roster then offers the model a provider whose advertised format
        does not exist. A load failure naming the valid values is the lesser evil.
        """
        for name, provider_cfg in self.providers.items():
            if provider_cfg.api_format is not None or name.strip().lower() in PROVIDER_API_FORMATS:
                continue
            valid = ", ".join(PROVIDER_API_FORMATS)
            raise ValueError(
                f"[providers.{name}] must set api_format (one of {valid}) because its name is not an API format"
            )
        return self

    @model_validator(mode="after")
    def _validate_safety_classifier_provider(self) -> Settings:
        """The safety classifier's ``provider`` must name a ``[providers.<name>]`` section or an API format,
        and comes with its own ``model``.

        Any other name would fall through to the OpenAI Chat Completions client at the first check, and a
        provider that does not host the main ``[llm]`` model would reject it; either way every check fails
        and the user is asked about every call.
        """
        config = self.tools.safety_classifier
        provider = (config.provider or "").strip().lower()
        if not config.enabled or not provider:
            return self
        if provider not in PROVIDER_API_FORMATS and provider not in self.providers:
            known = ", ".join(sorted({*PROVIDER_API_FORMATS, *self.providers}))
            raise ValueError(
                f"[tools.safety_classifier].provider {config.provider!r} is not a known provider ({known})"
            )
        if not (config.model or "").strip():
            raise ValueError(
                "[tools.safety_classifier].model is required when provider is set: the [llm] model may not exist "
                f"on {config.provider!r}"
            )
        return self

    @model_validator(mode="after")
    def _validate_specialist_activation(self) -> Settings:
        """Specialists and agent management need their prerequisites enabled.

        ``specialists.enabled`` defaults to the task backend's own switch. With ``[tasks]`` off and
        the key omitted, the roster is disabled rather than failing a config that used to load; an
        explicit ``true`` while tasks are off is an error, because it asks for a roster nothing can
        act on. A management switch with no roster to manage is always an error.
        """
        specialists = self.orchestration.specialists
        if specialists.enabled and not self.tasks.enabled:
            if "enabled" in specialists.model_fields_set:
                raise ValueError(
                    "[orchestration.specialists].enabled = true requires [tasks].enabled = true; specialists "
                    "run on the task backend. Remove the key to follow [tasks].enabled, or set it to false"
                )
            specialists.enabled = False
        if self.orchestration.agent_management.active and not specialists.enabled:
            raise ValueError("[orchestration.agent_management] requires [orchestration.specialists].enabled = true")
        return self

    @model_validator(mode="after")
    def _validate_worker_extensions(self) -> Settings:
        if not self.tasks.enabled:
            return self
        for name in self.tasks.worker_extensions:
            if not getattr(self.tools, name).enabled:
                raise ValueError(f'tasks.worker_extensions lists "{name}" but [tools.{name}].enabled is false')
        return self

    @classmethod
    def from_dict(cls, data: dict[str, Any], secrets: Mapping[str, str] | None = None) -> Settings:
        """Expand ``${ENV_VAR}``, then ``${secret:NAME}`` when ``secrets`` is supplied.

        ``secrets=None`` leaves ``${secret:NAME}`` references literal, which is what the
        configuration wizard wants: it round-trips the document back to disk and must preserve
        references rather than resolve them.
        """
        expanded = expand_environment(data, os.environ)
        expanded = _expand_secret_references(expanded, secrets)
        return cls.model_validate(_normalize_for_annotation(expanded, cls))

    @classmethod
    def from_file(cls, path: Path | None = None, secrets: Mapping[str, str] | None = None) -> Settings:
        if path is None:
            raise ValueError("config file path is required")
        return cls.from_dict(_load_file_data(path), secrets)
