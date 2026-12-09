from __future__ import annotations

import pytest

from minibot.app.event_bus import EventBus
from minibot.app.extensions import load_extensions
from minibot.config.schema import Settings
from minibot.core.events import BaseEvent, OutboundEvent
from minibot.llm.tools.base import ToolContext
from minibot.llm.tools.report_problem import ReportProblemTool


class _Recorder:
    def __init__(self) -> None:
        self.events: list[BaseEvent] = []

    async def publish(self, event: BaseEvent) -> None:
        self.events.append(event)


@pytest.mark.asyncio
async def test_report_problem_sends_summary_and_details_to_the_run_chat() -> None:
    recorder = _Recorder()
    binding = ReportProblemTool(recorder).bindings()[0]

    result = await binding.handler(
        {"summary": "Backup credentials expired", "details": "The S3 key returns 403."},
        ToolContext(channel="telegram", chat_id=42),
    )

    assert result == {"ok": True}
    (event,) = recorder.events
    assert isinstance(event, OutboundEvent)
    assert (event.response.channel, event.response.chat_id) == ("telegram", 42)
    assert event.response.text == "Problem: Backup credentials expired\n\nThe S3 key returns 403."
    assert event.response.metadata["history_text"] == f"[You reported a problem to the owner: {event.response.text}]"


@pytest.mark.asyncio
async def test_report_problem_needs_a_chat_and_a_summary() -> None:
    binding = ReportProblemTool(_Recorder()).bindings()[0]

    with pytest.raises(ValueError):
        await binding.handler({"summary": "x", "details": None}, ToolContext())
    with pytest.raises(ValueError):
        await binding.handler({"summary": " ", "details": None}, ToolContext(channel="telegram", chat_id=1))


@pytest.mark.parametrize(
    ("enabled", "entrypoint", "expected"),
    [(True, "daemon", True), (False, "daemon", False), (True, "worker", False)],
)
def test_report_problem_registers_only_when_enabled_outside_workers(
    enabled: bool, entrypoint: str, expected: bool
) -> None:
    settings = Settings.from_dict({"tools": {"report_problem": {"enabled": enabled}}})

    registry = load_extensions(settings, EventBus(), entrypoint=entrypoint)

    assert ("report_problem" in {binding.tool.name for binding in registry.tools}) is expected
