from __future__ import annotations

from typing import Any

from llm_async.models import Tool

from minibot.core.channels import ChannelResponse
from minibot.core.events import EventPublisher, OutboundEvent
from minibot.llm.tools.arg_utils import optional_str, require_non_empty_str
from minibot.llm.tools.base import ToolBinding, ToolContext
from minibot.llm.tools.description_loader import load_tool_description
from minibot.llm.tools.schema_utils import nullable_string, strict_object, string_field


class ReportProblemTool:
    def __init__(self, event_bus: EventPublisher) -> None:
        self._event_bus = event_bus

    def bindings(self) -> list[ToolBinding]:
        return [ToolBinding(tool=self._schema(), handler=self._handle)]

    def _schema(self) -> Tool:
        return Tool(
            name="report_problem",
            description=load_tool_description("report_problem"),
            parameters=strict_object(
                properties={
                    "summary": string_field("One line saying what is wrong."),
                    "details": nullable_string("What failed, what you tried and what the owner should do."),
                },
                required=["summary", "details"],
            ),
        )

    async def _handle(self, payload: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        summary = require_non_empty_str(payload, "summary")
        details = optional_str(payload.get("details"))
        if not context.channel or context.chat_id is None:
            raise ValueError("channel and chat context are required")
        text = f"Problem: {summary}" if details is None else f"Problem: {summary}\n\n{details}"
        await self._event_bus.publish(
            OutboundEvent(
                response=ChannelResponse(
                    channel=context.channel,
                    chat_id=context.chat_id,
                    text=text,
                    metadata={"history_text": f"[You reported a problem to the owner: {text}]"},
                )
            )
        )
        return {"ok": True}
