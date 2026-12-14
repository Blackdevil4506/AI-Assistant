"""Tests that CONVERSATION plans do not emit mission.completed, while LLM_GUIDED plans do."""
import pytest

from core.events import EventBus
from reasoning.executor import ExecutionPlan, PlanExecutor, PlanStep


class _InMemStore:
    def __init__(self):
        self.saved = []

    async def save(self, mission):
        self.saved.append(mission)


@pytest.mark.asyncio
async def test_conversation_plan_does_not_emit_mission_completed():
    bus = EventBus()
    emitted = []

    @bus.on("mission.completed")
    async def _on_mc(**kwargs):
        emitted.append(kwargs)

    store = _InMemStore()
    executor = PlanExecutor(bus=bus, mission_store=store)

    plan = ExecutionPlan(
        plan_id="conv-1",
        objective="Say hello",
        strategy="CONVERSATION",
        steps=[],
    )
    await executor.execute(plan)
    assert emitted == []
    assert len(store.saved) >= 1


@pytest.mark.asyncio
async def test_llm_guided_plan_still_emits_mission_completed():
    bus = EventBus()
    emitted = []

    @bus.on("mission.completed")
    async def _on_mc(**kwargs):
        emitted.append(kwargs)

    store = _InMemStore()
    executor = PlanExecutor(bus=bus, mission_store=store)

    plan = ExecutionPlan(
        plan_id="llm-1",
        objective="Run tool",
        strategy="LLM_GUIDED",
        steps=[],
    )
    await executor.execute(plan)
    assert len(emitted) == 1
    assert emitted[0]["objective"] == "Run tool"
