from __future__ import annotations

import contextlib
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any

from minibot.app.agent_registry import AgentRegistry
from minibot.app.agent_runtime import AgentRuntime
from minibot.app.handlers.services.audio_transcription_service import AudioAutoTranscriptionService
from minibot.app.handlers.services.compaction_service import CompactionNotifyMode, HistoryCompactionService
from minibot.app.handlers.services.input_service import UserInputService
from minibot.app.handlers.services.metadata_service import ResponseMetadataService
from minibot.app.handlers.services.prompt_service import PromptService
from minibot.app.handlers.services.recent_file_tracking_service import RecentFileTrackingService
from minibot.app.handlers.services.runtime_service import RuntimeOrchestrationService, user_message
from minibot.app.handlers.services.session_state_service import SessionStateService
from minibot.app.incoming_files_context import build_history_user_entry
from minibot.app.response_parser import extract_answer, plain_render, resolve_reply_render
from minibot.app.runtime_limits import build_runtime_limits
from minibot.app.skill_registry import SkillRegistry
from minibot.app.tool_use_guardrail import ToolUseGuardrail
from minibot.app.turn_inbox import TurnInbox
from minibot.core.agent_runtime import STEERING_METADATA_KEY, AgentMessage
from minibot.core.channels import (
    ChannelCapabilities,
    ChannelMessage,
    ChannelResponse,
    session_id_for,
    session_identifier,
)
from minibot.core.events import MessageEvent, TurnInputPreparedEvent
from minibot.core.memory import MemoryBackend
from minibot.core.tasks import MAX_TASK_CONTINUATIONS
from minibot.core.tools import ToolContext
from minibot.llm.errors import ProviderHTTPError
from minibot.llm.provider_factory import LLMClient
from minibot.llm.services import LLMExecutionProfile
from minibot.llm.tools.base import ToolBinding

if TYPE_CHECKING:  # pragma: no cover
    from minibot.app.event_bus import EventBus


class LLMTurnService:
    def __init__(
        self,
        *,
        memory: MemoryBackend,
        llm_client: LLMClient,
        tools: Sequence[ToolBinding],
        owner_id: str,
        max_history_messages: int | None,
        notify_compaction_updates: CompactionNotifyMode,
        tool_use_guardrail: ToolUseGuardrail,
        audio_auto_transcription_service: AudioAutoTranscriptionService | None,
        session_state: SessionStateService,
        metadata_service: ResponseMetadataService,
        input_service: UserInputService,
        prompt_service: PromptService,
        compaction_service: HistoryCompactionService,
        recent_file_tracking_service: RecentFileTrackingService,
        logger: logging.Logger,
        runtime: AgentRuntime | None = None,
        task_handoff_callback: Callable[[str], Awaitable[None]] | None = None,
        event_bus: EventBus | None = None,
    ) -> None:
        self._memory = memory
        self._llm_client = llm_client
        self._tools = list(tools)
        self._owner_id = owner_id
        self._max_history_messages = max_history_messages
        self._notify_compaction_updates = notify_compaction_updates
        self._tool_use_guardrail = tool_use_guardrail
        self._audio_auto_transcription_service = audio_auto_transcription_service
        self._session_state = session_state
        self._metadata_service = metadata_service
        self._input_service = input_service
        self._prompt_service = prompt_service
        self._compaction_service = compaction_service
        self._recent_file_tracking_service = recent_file_tracking_service
        self._logger = logger
        self._task_handoff_callback = task_handoff_callback
        self._event_bus = event_bus
        self._profile = LLMExecutionProfile.from_client(llm_client)
        self._runtime: AgentRuntime | None = None
        self._runtime_service: RuntimeOrchestrationService | None = None
        self.set_runtime(runtime)

    def replace_tools(
        self,
        tools: Sequence[ToolBinding],
        *,
        extension_prompt_fragments: Sequence[str],
    ) -> None:
        """Swap the tool list after a roster reload.

        Four places snapshot the list — this service, the prompt service, the agent runtime and the
        tool-use guardrail — so they move together, and the extension prompt fragments are filtered
        by tool name, so they move with it too. An in-flight runtime turn sees the new tools on its
        next iteration; a tool-call batch already executing keeps its captured bindings.
        """
        self._tools = list(tools)
        self._prompt_service.replace_tools(tools, extension_prompt_fragments=extension_prompt_fragments)
        self._tool_use_guardrail.replace_tools(tools)
        if self._runtime is not None:
            self._runtime.replace_tools(tools)

    @property
    def session_state(self) -> SessionStateService:
        return self._session_state

    @property
    def prompts_dir(self) -> str:
        return self._prompt_service.prompts_dir

    @property
    def runtime(self) -> AgentRuntime | None:
        return self._runtime

    def set_runtime(self, runtime: AgentRuntime | None) -> None:
        self._runtime = runtime
        self._runtime_service = self._build_runtime_service(runtime) if runtime is not None else None

    async def handle(self, event: MessageEvent, turn_input: TurnInbox | None = None) -> ChannelResponse:
        message = event.message
        session_id = session_id_for(message)
        turn_total_tokens = 0
        owner_id = self._owner_id
        # Delegation ends the turn without its answer, so the reply has to say a task is still
        # running. A caller that exits on the reply (`minibot console --once`) would otherwise tear
        # the worker down before it produced anything.
        handed_off_to_task = False

        async def _on_task_handoff(turn_id: str) -> None:
            nonlocal handed_off_to_task
            handed_off_to_task = True
            if self._task_handoff_callback is not None:
                await self._task_handoff_callback(turn_id)

        continuations_claimed = 0

        def _claim_task_continuation() -> bool:
            nonlocal continuations_claimed
            if continuations_claimed >= MAX_TASK_CONTINUATIONS:
                return False
            continuations_claimed += 1
            return True

        def _release_task_continuation() -> None:
            nonlocal continuations_claimed
            continuations_claimed = max(continuations_claimed - 1, 0)

        tool_context = ToolContext(
            owner_id=owner_id,
            channel=message.channel,
            channel_capabilities=message.capabilities,
            chat_id=message.chat_id,
            user_id=message.user_id,
            turn_id=event.event_id,
            task_handoff_callback=_on_task_handoff,
            task_chain_depth=_task_chain_depth(message),
            claim_task_continuation=_claim_task_continuation,
            release_task_continuation=_release_task_continuation,
        )
        model_text, model_user_content, transcripts = await self._model_input(message, tool_context)
        await self._publish_input_prepared(event, transcripts)
        if message.attachments:
            self._logger.debug(
                "prepared multimodal message",
                extra={
                    "channel": message.channel,
                    "chat_id": message.chat_id,
                    "user_id": message.user_id,
                    "attachment_count": len(message.attachments),
                    "attachment_types": [str(attachment.get("type", "unknown")) for attachment in message.attachments],
                    "responses_provider": self._profile.is_responses_provider,
                    "media_input_mode": self._input_service.media_input_mode(),
                },
            )
        await self._memory.append_history(session_id, "user", build_history_user_entry(message, model_text))
        if turn_input is not None:
            turn_input.user_message_recorded = True
        await self._enforce_history_limit(session_id)
        model_text_for_generation = self._recent_file_tracking_service.augment_model_text_with_recent_files(
            session_id,
            model_text,
        )

        if message.attachments and not self._input_service.supports_media_inputs():
            answer = "Media inputs are supported for `openai_responses`, `openai`, and `openrouter`."
            await self._memory.append_history(session_id, "assistant", answer)
            await self._enforce_history_limit(session_id)
            chat_id = message.chat_id or message.user_id or 0
            metadata = self._metadata_service.response_metadata(True)
            _set_reply_target(
                metadata,
                supports_reply_targets=message.capabilities.supports_reply_targets,
                message_id=message.message_id,
            )
            metadata["token_trace"] = SessionStateService.build_token_trace(
                turn_total_tokens=0,
                session_total_tokens_before_compaction=None,
                session_total_tokens_after_compaction=self._session_state.current_tokens(session_id),
                compaction_performed=False,
            )
            return ChannelResponse(
                channel=message.channel,
                chat_id=chat_id,
                text=answer,
                render=plain_render(answer),
                metadata=metadata,
            )

        history = list(await self._memory.get_history(session_id))
        system_prompt = self._prompt_service.compose_system_prompt(message.channel)
        use_previous_response_id = self._use_previous_response_id()
        previous_response_id = (
            self._session_state.get_previous_response_id(session_id, system_prompt=system_prompt)
            if use_previous_response_id
            else None
        )
        prompt_cache_key = _prompt_cache_key(message) if self._profile.prompt_cache_enabled else None
        runtime_result = None
        generation_failed = False
        try:
            if self._runtime_service is None:
                generation = await self._llm_client.generate(
                    history,
                    model_text_for_generation,
                    user_content=model_user_content,
                    tools=self._tools,
                    tool_context=tool_context,
                    prompt_cache_key=prompt_cache_key,
                    previous_response_id=previous_response_id,
                    system_prompt_override=system_prompt,
                )
                self._session_state.set_latest_input_tokens(session_id, generation.input_tokens)
                self._session_state.track_usage(
                    session_id,
                    input_tokens=getattr(generation, "input_tokens", None),
                    output_tokens=getattr(generation, "output_tokens", None),
                    total_tokens=getattr(generation, "total_tokens", None),
                    cached_input_tokens=getattr(generation, "cached_input_tokens", None),
                    reasoning_output_tokens=getattr(generation, "reasoning_output_tokens", None),
                    provider_tool_calls=getattr(generation, "provider_tool_calls", None),
                )
                self._session_state.set_latest_output_tokens(session_id, generation.latest_output_tokens)
                turn_total_tokens += self._session_state.track_tokens(
                    session_id,
                    getattr(generation, "total_tokens", None),
                )
                parsed = extract_answer(generation.payload)
                render = resolve_reply_render(parsed)
                should_reply = True
                if use_previous_response_id and generation.response_id:
                    self._session_state.set_previous_response_id(
                        session_id,
                        generation.response_id,
                        system_prompt=system_prompt,
                    )
            else:
                runtime_result = await self._runtime_service.run_with_agent_runtime(
                    session_id=session_id,
                    history=history,
                    model_text=model_text_for_generation,
                    model_user_content=model_user_content,
                    system_prompt=system_prompt,
                    tool_context=tool_context,
                    prompt_cache_key=prompt_cache_key,
                    previous_response_id=previous_response_id,
                    chat_id=message.chat_id,
                    channel=message.channel,
                    turn_input=_SteeringInput(self, turn_input, session_id, tool_context)
                    if turn_input is not None
                    else None,
                )
                turn_total_tokens += runtime_result.tokens_used
                self._session_state.track_usage(
                    session_id,
                    input_tokens=None,
                    output_tokens=None,
                    total_tokens=None,
                    cached_input_tokens=None,
                    reasoning_output_tokens=None,
                    provider_tool_calls=runtime_result.provider_tool_calls,
                )
                render = runtime_result.render or plain_render("")
                should_reply = runtime_result.should_reply
                self._recent_file_tracking_service.track_from_runtime_state(session_id, runtime_result.runtime_state)
                if use_previous_response_id and runtime_result.response_id:
                    self._session_state.set_previous_response_id(
                        session_id,
                        runtime_result.response_id,
                        system_prompt=system_prompt,
                    )

            if not use_previous_response_id:
                self._session_state.clear_previous_response_id(session_id)

            self._logger.debug(
                "response parsed",
                extra={"kind": render.kind, "content_length": len(render.text), "should_reply": should_reply},
            )
        except Exception as exc:
            self._logger.exception("LLM call failed", exc_info=exc)
            render = plain_render(self._format_runtime_error_message(exc))
            should_reply = True
            generation_failed = True
        if turn_input is not None:
            turn_input.answer_ready = True
        reasoning_text = _extract_reasoning_text(runtime_result.runtime_state) if runtime_result is not None else None
        stored_messages: list[str] = []
        response_updates_payload: list[dict[str, Any]] = []
        if runtime_result is not None and runtime_result.response_updates:
            for update in runtime_result.response_updates:
                stored_messages.append(update.text)
                response_updates_payload.append(_render_to_metadata(update))
        answer = render.text
        if should_reply and answer.strip() and not generation_failed:
            stored_messages.append(answer)
        for index, message_text in enumerate(stored_messages):
            reasoning = reasoning_text if index == len(stored_messages) - 1 else None
            await self._memory.append_history(session_id, "assistant", message_text, reasoning=reasoning)
        if stored_messages:
            await self._enforce_history_limit(session_id)
        compact_prompt_cache_key = prompt_cache_key or f"{session_id}:runtime"
        compaction_result = await self._compaction_service.compact_history_if_needed(
            session_id,
            prompt_cache_key=compact_prompt_cache_key,
            system_prompt=system_prompt,
            notify=self._notify_compaction_updates,
            responses_state_mode=self._profile.responses_state_mode,
        )
        turn_total_tokens += compaction_result.tokens_used

        chat_id = message.chat_id or message.user_id or 0
        metadata = self._metadata_service.response_metadata(should_reply)
        _set_reply_target(
            metadata,
            supports_reply_targets=message.capabilities.supports_reply_targets,
            message_id=message.message_id,
        )
        metadata["primary_agent"] = "minibot"
        metadata["tools_used"] = _executed_tool_names(
            runtime_result.runtime_state if runtime_result is not None else None
        )
        if handed_off_to_task:
            metadata["task_handoff"] = True
        if _is_task_result(message):
            metadata["task_continuation"] = True
        if reasoning_text:
            metadata["reasoning"] = reasoning_text
        if compaction_result.updates:
            metadata["compaction_updates"] = compaction_result.updates
        if response_updates_payload:
            metadata["response_updates"] = response_updates_payload
        metadata["token_trace"] = SessionStateService.build_token_trace(
            turn_total_tokens=turn_total_tokens,
            session_total_tokens_before_compaction=compaction_result.session_total_tokens_before_compaction,
            session_total_tokens_after_compaction=compaction_result.session_total_tokens_after_compaction,
            compaction_performed=compaction_result.performed,
        )
        usage_trace = self._session_state.latest_usage_trace(session_id)
        filtered_usage_trace = {key: value for key, value in usage_trace.items() if value is not None}
        if filtered_usage_trace:
            metadata["usage_trace"] = filtered_usage_trace
        return ChannelResponse(
            channel=message.channel,
            chat_id=chat_id,
            text=answer,
            render=render,
            metadata=metadata,
        )

    async def _model_input(
        self, message: ChannelMessage, tool_context: ToolContext
    ) -> tuple[str, str | list[dict[str, Any]] | None, list[str]]:
        input_message = message
        transcripts: list[str] = []
        if self._audio_auto_transcription_service is not None:
            auto_result = await self._audio_auto_transcription_service.transcribe_incoming_audio(
                message=message,
                context=tool_context,
            )
            transcripts = [entry.text for entry in auto_result.successes]
            transcribed_text = self._audio_auto_transcription_service.apply_to_model_text(message.text, auto_result)
            if transcribed_text != message.text:
                input_message = message.model_copy(update={"text": transcribed_text})
        model_text, model_user_content = self._input_service.build_model_user_input(input_message)
        return model_text, model_user_content, transcripts

    async def _publish_input_prepared(self, event: MessageEvent, transcripts: list[str]) -> None:
        if self._event_bus is None:
            return
        message = event.message
        text = "\n\n".join(part for part in (message.text, *transcripts) if part)
        prepared = TurnInputPreparedEvent(
            turn_id=event.event_id,
            channel=message.channel,
            chat_id=message.chat_id,
            text=text,
            available_tools=sorted(binding.tool.name for binding in self._tools),
        )
        with contextlib.suppress(Exception):
            await self._event_bus.publish(prepared)

    async def steering_message(self, event: MessageEvent, session_id: str, tool_context: ToolContext) -> AgentMessage:
        model_text, model_user_content, _ = await self._model_input(event.message, tool_context)
        await self._memory.append_history(session_id, "user", build_history_user_entry(event.message, model_text))
        model_text = self._recent_file_tracking_service.augment_model_text_with_recent_files(session_id, model_text)
        return user_message(model_text, model_user_content, {STEERING_METADATA_KEY: True})

    async def enforce_history_limit(self, session_id: str) -> None:
        await self._enforce_history_limit(session_id)

    async def repair_format_response(
        self,
        *,
        response: ChannelResponse,
        parse_error: str,
        channel: str,
        chat_id: int,
        user_id: int | None,
        attempt: int,
        capabilities: ChannelCapabilities | None = None,
    ) -> ChannelResponse:
        session_id = session_identifier(channel, chat_id)
        turn_total_tokens = 0
        history = list(await self._memory.get_history(session_id))
        system_prompt = self._prompt_service.compose_system_prompt(channel)
        use_previous_response_id = self._use_previous_response_id()
        previous_response_id = (
            self._session_state.get_previous_response_id(session_id, system_prompt=system_prompt)
            if use_previous_response_id
            else None
        )
        original_kind = response.render.kind if response.render is not None else "text"
        original_content = response.render.text if response.render is not None else response.text
        repair_prompt = PromptService.build_format_repair_prompt(
            channel=channel,
            original_kind=original_kind,
            parse_error=parse_error,
            original_content=original_content,
            capabilities=capabilities,
        )
        generation = await self._llm_client.generate(
            history,
            repair_prompt,
            user_content=None,
            tools=[],
            tool_context=None,
            prompt_cache_key=f"{channel}:{chat_id}:format-repair",
            previous_response_id=previous_response_id,
            system_prompt_override=system_prompt,
        )
        if use_previous_response_id and generation.response_id:
            self._session_state.set_previous_response_id(
                session_id,
                generation.response_id,
                system_prompt=system_prompt,
            )
        turn_total_tokens += self._session_state.track_tokens(session_id, getattr(generation, "total_tokens", None))
        render = plain_render(generation.payload if isinstance(generation.payload, str) else str(generation.payload))
        await self._memory.append_history(session_id, "user", repair_prompt)
        await self._memory.append_history(session_id, "assistant", render.text)
        await self._enforce_history_limit(session_id)
        compaction_result = await self._compaction_service.compact_history_if_needed(
            session_id,
            prompt_cache_key=f"{channel}:{chat_id}:format-repair",
            system_prompt=system_prompt,
            notify="off",
            responses_state_mode=self._profile.responses_state_mode,
        )
        turn_total_tokens += compaction_result.tokens_used
        metadata = self._metadata_service.response_metadata(True)
        _set_reply_target(
            metadata,
            supports_reply_targets=bool(capabilities and capabilities.supports_reply_targets),
            message_id=response.metadata.get("reply_to_message_id"),
        )
        metadata["format_repair_attempt"] = attempt
        metadata["format_repair_original_kind"] = original_kind
        metadata["token_trace"] = SessionStateService.build_token_trace(
            turn_total_tokens=turn_total_tokens,
            session_total_tokens_before_compaction=compaction_result.session_total_tokens_before_compaction,
            session_total_tokens_after_compaction=compaction_result.session_total_tokens_after_compaction,
            compaction_performed=compaction_result.performed,
        )
        return ChannelResponse(
            channel=channel,
            chat_id=chat_id,
            text=render.text,
            render=render,
            metadata=metadata,
        )

    def _build_runtime_service(self, runtime: AgentRuntime) -> RuntimeOrchestrationService:
        return RuntimeOrchestrationService(
            runtime=runtime,
            llm_client=self._llm_client,
            guardrail=self._tool_use_guardrail,
            session_state=self._session_state,
            logger=self._logger,
        )

    def _use_previous_response_id(self) -> bool:
        return self._profile.is_responses_provider and self._profile.responses_state_mode == "previous_response_id"

    async def _enforce_history_limit(self, session_id: str) -> None:
        if self._max_history_messages is None:
            return
        await self._memory.trim_history(session_id, self._max_history_messages)

    def _format_runtime_error_message(self, exc: Exception) -> str:
        quota_detail = exc.quota_detail if isinstance(exc, ProviderHTTPError) else None
        if quota_detail:
            return f"\u26a0\ufe0f LLM provider out of credits or over its spending limit: {quota_detail}"
        if not self._logger.isEnabledFor(logging.DEBUG):
            return "Sorry, I couldn't answer right now."
        error_name = type(exc).__name__
        detail = str(exc).strip().replace("\n", " ")
        if detail:
            if len(detail) > 200:
                detail = f"{detail[:200]}..."
            return f"LLM error ({error_name}): {detail}"
        return f"LLM error ({error_name})."


class _SteeringInput:
    def __init__(self, service: LLMTurnService, inbox: TurnInbox, session_id: str, tool_context: ToolContext) -> None:
        self._service = service
        self._inbox = inbox
        self._session_id = session_id
        self._tool_context = tool_context

    def has_pending(self) -> bool:
        return self._inbox.has_pending()

    async def drain(self) -> list[AgentMessage]:
        events = self._inbox.take_all()
        messages: list[AgentMessage] = []
        for index, event in enumerate(events):
            try:
                messages.append(await self._service.steering_message(event, self._session_id, self._tool_context))
            except BaseException:
                self._inbox.requeue(events[index:])
                raise
            self._inbox.mark_consumed(event.event_id)
        if messages:
            await self._service.enforce_history_limit(self._session_id)
        return messages


def _is_task_result(message: ChannelMessage) -> bool:
    return message.metadata.get("source") == "task_result"


def _task_chain_depth(message: ChannelMessage) -> int:
    depth = message.metadata.get("task_chain_depth")
    if _is_task_result(message) and isinstance(depth, int) and not isinstance(depth, bool) and depth > 0:
        return depth
    return 0


def _prompt_cache_key(message: ChannelMessage) -> str | None:
    if message.channel and (message.user_id is not None or message.chat_id is not None):
        suffix = message.user_id if message.user_id is not None else message.chat_id
        return f"{message.channel}:{suffix}"
    session_key = session_id_for(message)
    if message.channel:
        return f"{message.channel}:{session_key}"
    return session_key


def _set_reply_target(metadata: dict[str, Any], *, supports_reply_targets: bool, message_id: object) -> None:
    if supports_reply_targets and isinstance(message_id, int) and not isinstance(message_id, bool) and message_id > 0:
        metadata["reply_to_message_id"] = message_id


def _render_to_metadata(render: Any) -> dict[str, Any]:
    return {
        "kind": getattr(render, "kind", "text"),
        "text": getattr(render, "text", ""),
        "meta": dict(getattr(render, "meta", {}) or {}),
    }


def _executed_tool_names(state: Any) -> list[str]:
    if state is None:
        return []
    return sorted(
        {
            message.name
            for message in state.messages
            if message.role == "tool" and message.name not in (None, "pre_response")
        }
    )


def _extract_reasoning_text(state: Any) -> str | None:
    """Collect model reasoning/thinking text from an agent runtime state.

    Reasoning lands on assistant messages as ``reasoning`` (plain string) or
    ``reasoning_details`` (provider-native structured chunks, e.g. OpenAI
    Responses ``summary`` items). Concatenate every assistant message's
    reasoning in order so tool-call-bounded thinking is preserved too.
    """
    if state is None:
        return None
    messages = getattr(state, "messages", None) or []
    parts: list[str] = []
    for message in messages:
        if getattr(message, "role", None) != "assistant":
            continue
        metadata = getattr(message, "metadata", None) or {}
        reasoning = metadata.get("reasoning")
        if isinstance(reasoning, str) and reasoning.strip():
            parts.append(reasoning.strip())
        details = metadata.get("reasoning_details")
        if isinstance(details, list):
            for item in details:
                parts.extend(_reasoning_detail_texts(item))
    return "\n\n".join(parts) or None


def _reasoning_detail_texts(item: Any) -> list[str]:
    if isinstance(item, str):
        return [item.strip()] if item.strip() else []
    if not isinstance(item, dict):
        return []
    texts: list[str] = []
    text = item.get("text")
    if isinstance(text, str) and text.strip():
        texts.append(text.strip())
    summary = item.get("summary")
    if isinstance(summary, list):
        for nested in summary:
            texts.extend(_reasoning_detail_texts(nested))
    return texts


def build_llm_turn_service(
    *,
    memory: MemoryBackend,
    llm_client: LLMClient,
    tools: Sequence[ToolBinding] | None = None,
    owner_id: str = "primary",
    max_history_messages: int | None = None,
    max_history_tokens: int | None = None,
    notify_compaction_updates: CompactionNotifyMode = "off",
    agent_timeout_seconds: int = 120,
    show_run_budget: bool = True,
    environment_prompt_fragment: str = "",
    tool_use_guardrail: ToolUseGuardrail,
    managed_files_root: str | None = None,
    audio_auto_transcription_service: AudioAutoTranscriptionService | None = None,
    logger: logging.Logger | None = None,
    agent_registry: AgentRegistry | None = None,
    skill_registry: SkillRegistry | None = None,
    preload_skill_catalog: bool = False,
    event_bus: EventBus | None = None,
    task_handoff_callback: Callable[[str], Awaitable[None]] | None = None,
    extension_prompt_fragments: Sequence[str] = (),
) -> LLMTurnService:
    service_logger = logger or logging.getLogger("minibot.handler")
    tool_bindings = list(tools or [])
    session_state = SessionStateService()
    metadata_service = ResponseMetadataService(llm_client=llm_client)
    input_service = UserInputService(llm_client=llm_client)
    prompt_service = PromptService(
        llm_client=llm_client,
        tools=tool_bindings,
        environment_prompt_fragment=environment_prompt_fragment,
        logger=service_logger,
        agent_registry=agent_registry,
        skill_registry=skill_registry,
        preload_skill_catalog=preload_skill_catalog,
        extension_prompt_fragments=extension_prompt_fragments,
    )
    compaction_service = HistoryCompactionService(
        memory=memory,
        llm_client=llm_client,
        session_state=session_state,
        prompt_service=prompt_service,
        logger=service_logger,
        max_history_tokens=max_history_tokens,
        compaction_user_request="Please compact the current conversation memory.",
    )
    recent_file_tracking_service = RecentFileTrackingService(
        session_state=session_state,
        managed_files_root=managed_files_root,
    )
    profile = LLMExecutionProfile.from_client(llm_client)
    runtime = None
    if profile.supports_agent_runtime:
        runtime = AgentRuntime(
            llm_client=llm_client,
            tools=tool_bindings,
            limits=build_runtime_limits(
                llm_client=llm_client,
                timeout_seconds=agent_timeout_seconds,
                min_timeout_seconds=120,
                show_budget=show_run_budget,
            ),
            allowed_append_message_tools=["self_insert_artifact"],
            allow_system_inserts=False,
            managed_files_root=managed_files_root,
            event_bus=event_bus,
        )
    return LLMTurnService(
        memory=memory,
        llm_client=llm_client,
        tools=tool_bindings,
        owner_id=owner_id,
        max_history_messages=max_history_messages,
        notify_compaction_updates=notify_compaction_updates,
        tool_use_guardrail=tool_use_guardrail,
        audio_auto_transcription_service=audio_auto_transcription_service,
        session_state=session_state,
        metadata_service=metadata_service,
        input_service=input_service,
        prompt_service=prompt_service,
        compaction_service=compaction_service,
        recent_file_tracking_service=recent_file_tracking_service,
        logger=service_logger,
        runtime=runtime,
        task_handoff_callback=task_handoff_callback,
        event_bus=event_bus,
    )
