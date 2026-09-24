"""tests/test_phase10_2_26_agent_capability.py
Phase 10.2.26 — Capability Integration & Real-World Assistant Validation Test Suite:

1. Natural-language tool selection (web search, datetime, files, system info, memory, app actions, missions)
2. Successful single-tool request
3. Sequential multi-tool request
4. Tool failure followed by reasoning recovery
5. Tool timeout followed by recovery
6. Unknown tool recovery
7. Invalid arguments recovery
8. Confirmation-required operation
9. Safe operation without confirmation
10. Multi-turn tool interaction
11. Follow-up question using previous tool result
12. No contamination of subsequent turns after failure
13. Generic argument names like "key" are not unnecessarily redacted
14. System tools (get_system_info and list_processes) join bug regression test
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Workspace path bootstrap
_cwd = Path(__file__).resolve().parent.parent
if str(_cwd.parent) not in sys.path:
    sys.path.insert(0, str(_cwd.parent))
if str(_cwd) not in sys.path:
    sys.path.insert(0, str(_cwd))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(_cwd.name)

from jarvis.agent.core import AgentCore
from jarvis.agent.dispatcher import ToolDispatcher, sanitize_telemetry, bound_preview
from jarvis.agent.tools.registry import (
    ToolDef,
    ToolResult,
    ToolStatus,
    register,
    get,
    tool,
)
from jarvis.core.agent_config import AgentConfig
from jarvis.core.events import EventBus
from jarvis.reasoning import (
    IntentCategory,
    IntentResult,
    ReasoningEngine,
    ExecutionPlan,
    PlanStep,
    StepType,
    FailurePolicy,
    PlanStrategy,
    TaskPriority,
)
from jarvis.reasoning.planner import TaskPlanner, _resolve_tool
from jarvis.reasoning.executor import PlanExecutor, ExecutionStatus
from jarvis.memory.types import MemoryContext


def async_test(coro):
    import functools
    @functools.wraps(coro)
    def wrapper(*args, **kwargs):
        return asyncio.run(coro(*args, **kwargs))
    return wrapper


# ── Test Suite ────────────────────────────────────────────────────────────────

class TestPhase10226AgentCapability:

    # 1. Natural-language tool selection
    def test_natural_language_tool_selection(self):
        ctx = MemoryContext()

        # Datetime
        intent_time = IntentResult(intent=IntentCategory.SYSTEM_CONTROL, raw_text="What time is it right now?")
        tool_name, args = _resolve_tool(intent_time, ctx)
        assert tool_name == "get_datetime"

        intent_date = IntentResult(intent=IntentCategory.SYSTEM_CONTROL, raw_text="What is today's date?")
        tool_name, _ = _resolve_tool(intent_date, ctx)
        assert tool_name == "get_datetime"

        # Web Search
        intent_search = IntentResult(
            intent=IntentCategory.WEB_SEARCH,
            raw_text="Search online for quantum computing breakthroughs",
            entities={"query": "quantum computing breakthroughs"}
        )
        tool_name, args = _resolve_tool(intent_search, ctx)
        assert tool_name == "web_search"
        assert args.get("query") == "quantum computing breakthroughs"

        # System Info
        intent_sys = IntentResult(intent=IntentCategory.SYSTEM_CONTROL, raw_text="Check CPU usage and system info")
        tool_name, args = _resolve_tool(intent_sys, ctx)
        assert tool_name == "get_system_info"
        assert args.get("detail") == "cpu"

        # Filesystem
        intent_file_read = IntentResult(
            intent=IntentCategory.FILE_OPERATION,
            raw_text="Read file C:/logs/system.log",
            entities={"file_path": "C:/logs/system.log"}
        )
        tool_name, args = _resolve_tool(intent_file_read, ctx)
        assert tool_name == "read_file"
        assert args.get("path") == "C:/logs/system.log"

        intent_file_write = IntentResult(
            intent=IntentCategory.FILE_OPERATION,
            raw_text="Save summary to file C:/data/report.txt",
            entities={"file_path": "C:/data/report.txt", "content": "Summary content"}
        )
        tool_name, args = _resolve_tool(intent_file_write, ctx)
        assert tool_name == "write_file"
        assert args.get("path") == "C:/data/report.txt"

        # Memory
        intent_mem_store = IntentResult(
            intent=IntentCategory.MEMORY_OPERATION,
            raw_text="Remember that my preferred code style is PEP 8"
        )
        tool_name, args = _resolve_tool(intent_mem_store, ctx)
        assert tool_name == "remember_fact"
        assert "my preferred code style is PEP 8" in args.get("content", "")

        intent_mem_search = IntentResult(
            intent=IntentCategory.MEMORY_OPERATION,
            raw_text="Search memory for python preferences"
        )
        tool_name, args = _resolve_tool(intent_mem_search, ctx)
        assert tool_name == "search_memories"
        assert "python preferences" in args.get("query", "")

        # Application actions
        intent_app = IntentResult(
            intent=IntentCategory.SYSTEM_CONTROL,
            raw_text="Open Chrome",
            entities={"app_name": "chrome"}
        )
        tool_name, args = _resolve_tool(intent_app, ctx)
        assert tool_name == "launch_app"
        assert args.get("app_name") == "chrome"

        # Missions
        intent_missions = IntentResult(
            intent=IntentCategory.SYSTEM_CONTROL,
            raw_text="List active missions"
        )
        tool_name, _ = _resolve_tool(intent_missions, ctx)
        assert tool_name == "list_active_missions"

    # 2. Successful single-tool request
    @async_test
    async def test_successful_single_tool_request(self):
        bus = EventBus()
        dispatcher = ToolDispatcher(bus=bus)

        @tool(
            name="echo_test_tool",
            description="Echo a parameter",
            parameters={"type": "object", "properties": {"msg": {"type": "string"}}, "required": ["msg"]},
        )
        async def echo_test_tool(msg: str) -> ToolResult:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"Echo: {msg}")

        res = await dispatcher.execute("echo_test_tool", {"msg": "hello world"})
        assert isinstance(res, ToolResult)
        assert res.success is True
        assert res.data == "Echo: hello world"

    # 3. Sequential multi-tool request
    @async_test
    async def test_sequential_multi_tool_request(self):
        bus = EventBus()
        called_tools = []

        async def fake_tool_call(name: str, args: Dict[str, Any]):
            called_tools.append((name, args))
            if name == "fetch_info":
                return ToolResult(status=ToolStatus.SUCCESS, data="Important facts about topic X")
            elif name == "write_to_disk":
                return ToolResult(status=ToolStatus.SUCCESS, data=f"Saved content: {args.get('content', '')}")
            return ToolResult(status=ToolStatus.SUCCESS, data="OK")

        async def fake_llm_call(prompt: str, ctx: Dict[str, Any]):
            return "Summarized: Topic X is vital."

        executor = PlanExecutor(
            tool_call=fake_tool_call,
            llm_call=fake_llm_call,
            bus=bus,
        )

        plan = ExecutionPlan(
            plan_id="multi-step-plan",
            steps=[
                PlanStep(
                    step_id="step1",
                    step_type=StepType.TOOL_CALL,
                    tool_name="fetch_info",
                    tool_args={"topic": "X"},
                    output_key="raw_info",
                ),
                PlanStep(
                    step_id="step2",
                    step_type=StepType.LLM_CALL,
                    prompt_hint="Summarize raw info",
                    depends_on=["step1"],
                    input_from="raw_info",
                    output_key="summary",
                ),
                PlanStep(
                    step_id="step3",
                    step_type=StepType.TOOL_CALL,
                    tool_name="write_to_disk",
                    tool_args={"path": "summary.txt"},
                    depends_on=["step2"],
                    input_from="summary",
                    output_key="response",
                ),
            ],
            strategy=PlanStrategy.TOOL_CHAIN,
        )

        res = await executor.execute(plan)
        assert res.status == ExecutionStatus.COMPLETED
        assert res.steps_completed == 3
        assert len(called_tools) == 2
        assert called_tools[0][0] == "fetch_info"
        assert called_tools[1][0] == "write_to_disk"
        assert "Summarized: Topic X is vital." in res.step_outputs["summary"]
        assert "Saved content: Summarized: Topic X is vital." in res.response

    # 4. Tool failure followed by reasoning recovery
    @async_test
    async def test_tool_failure_followed_by_reasoning_recovery(self):
        bus = EventBus()

        async def fake_tool_call(name: str, args: Dict[str, Any]):
            if name == "failing_sensor":
                return ToolResult(status=ToolStatus.FAILURE, data="Device I/O error", error="I/O error")
            return ToolResult(status=ToolStatus.SUCCESS, data="Fallback sensor data")

        executor = PlanExecutor(
            tool_call=fake_tool_call,
            bus=bus,
        )

        plan = ExecutionPlan(
            plan_id="recovery-plan",
            steps=[
                PlanStep(
                    step_id="step_fail",
                    step_type=StepType.TOOL_CALL,
                    tool_name="failing_sensor",
                    tool_args={},
                    output_key="sensor_out",
                    on_failure=FailurePolicy.SKIP,
                ),
                PlanStep(
                    step_id="step_recover",
                    step_type=StepType.TOOL_CALL,
                    tool_name="fallback_sensor",
                    tool_args={},
                    depends_on=["step_fail"],
                    output_key="response",
                ),
            ],
        )

        res = await executor.execute(plan)
        assert res.status == ExecutionStatus.COMPLETED
        assert res.steps_completed == 1
        assert "step_fail_error" in res.step_outputs
        assert res.response == "Fallback sensor data"

    # 5. Tool timeout followed by recovery
    @async_test
    async def test_tool_timeout_followed_by_recovery(self):
        bus = EventBus()
        dispatcher = ToolDispatcher(bus=bus, default_timeout_s=0.1)

        @tool(
            name="hanging_action",
            description="Tool that hangs",
            parameters={"type": "object", "properties": {}},
            timeout_s=0.05,
        )
        async def hanging_action() -> ToolResult:
            await asyncio.sleep(1.0)
            return ToolResult(status=ToolStatus.SUCCESS, data="Done")

        res = await dispatcher.execute("hanging_action", {})
        assert res.status == ToolStatus.TIMEOUT
        assert "timed out" in res.data
        assert res.error is not None

    # 6. Unknown tool recovery
    @async_test
    async def test_unknown_tool_recovery(self):
        bus = EventBus()
        dispatcher = ToolDispatcher(bus=bus)

        res = await dispatcher.execute("non_existent_tool_xyz", {"foo": "bar"})
        assert res.status == ToolStatus.FAILURE
        assert "Unknown tool" in res.data
        assert res.error is not None

    # 7. Invalid arguments recovery
    @async_test
    async def test_invalid_arguments_recovery(self):
        bus = EventBus()
        dispatcher = ToolDispatcher(bus=bus)

        @tool(
            name="strict_args_tool",
            description="Tool with specific args",
            parameters={"type": "object", "properties": {"count": {"type": "integer"}}, "required": ["count"]},
        )
        async def strict_args_tool(count: int) -> ToolResult:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"Count: {count}")

        # Call with unexpected argument
        res = await dispatcher.execute("strict_args_tool", {"unexpected_arg": "value"})
        assert res.status == ToolStatus.INVALID_ARGUMENTS
        assert "wrong arguments" in res.data
        assert res.error is not None

    # 8. Confirmation-required operation (destructive)
    @async_test
    async def test_confirmation_required_operation(self):
        bus = EventBus()
        dispatcher = ToolDispatcher(bus=bus, confirm_timeout_s=0.1)

        executed = False

        @tool(
            name="destructive_action",
            description="Destructive action requiring approval",
            parameters={"type": "object", "properties": {}},
            requires_confirmation=True,
        )
        async def destructive_action() -> ToolResult:
            nonlocal executed
            executed = True
            return ToolResult(status=ToolStatus.SUCCESS, data="Destroyed")

        # No confirmation received -> auto-denied on timeout
        res = await dispatcher.execute("destructive_action", {})
        assert res.status == ToolStatus.DENIED
        assert "denied" in res.data.lower()
        assert not executed

        # Test approval path
        dispatcher2 = ToolDispatcher(bus=bus, confirm_timeout_s=1.0)

        async def approve_later():
            await asyncio.sleep(0.05)
            # Find the pending action_id
            for action_id in list(dispatcher2._pending.keys()):
                dispatcher2.resolve_confirmation(action_id, True)

        t = asyncio.create_task(approve_later())
        res_approved = await dispatcher2.execute("destructive_action", {})
        await t
        assert res_approved.status == ToolStatus.SUCCESS
        assert executed is True

    # 9. Safe operation without confirmation (read-only)
    @async_test
    async def test_safe_operation_without_confirmation(self):
        bus = EventBus()
        dispatcher = ToolDispatcher(bus=bus)

        @tool(
            name="safe_read_tool",
            description="Safe read-only tool",
            parameters={"type": "object", "properties": {}},
            requires_confirmation=False,
        )
        async def safe_read_tool() -> ToolResult:
            return ToolResult(status=ToolStatus.SUCCESS, data="Read result safely")

        res = await dispatcher.execute("safe_read_tool", {})
        assert res.status == ToolStatus.SUCCESS
        assert res.data == "Read result safely"

    # 10. Multi-turn tool interaction
    @async_test
    async def test_multi_turn_tool_interaction(self):
        bus = EventBus()
        cfg = AgentConfig()
        agent = AgentCore(cfg=cfg, bus=bus, router=MagicMock())

        mock_reasoning = MagicMock()
        mock_reasoning.process = AsyncMock()

        # Turn 1
        res1 = MagicMock()
        res1.execution = MagicMock()
        res1.execution.tool_calls_made = ["get_datetime"]
        res1.requires_clarification = False
        res1.response = "The time is 14:00."
        mock_reasoning.process.return_value = res1

        agent.set_reasoning(mock_reasoning)
        resp1 = await agent.handle("What time is it?")
        assert resp1 == "The time is 14:00."
        assert agent.turn_state.turn_count == 1
        assert agent.turn_state.last_response == "The time is 14:00."

        # Turn 2
        res2 = MagicMock()
        res2.execution = MagicMock()
        res2.execution.tool_calls_made = ["get_system_info"]
        res2.requires_clarification = False
        res2.response = "CPU usage is 12%."
        mock_reasoning.process.return_value = res2

        resp2 = await agent.handle("Check CPU usage")
        assert resp2 == "CPU usage is 12%."
        assert agent.turn_state.turn_count == 2
        assert agent.turn_state.last_response == "CPU usage is 12%."

    # 11. Follow-up question using previous tool result
    @async_test
    async def test_follow_up_question_using_previous_result(self):
        bus = EventBus()
        cfg = AgentConfig(follow_up_dwell_s=10.0)
        agent = AgentCore(cfg=cfg, bus=bus, router=MagicMock())

        mock_reasoning = MagicMock()
        mock_reasoning.process = AsyncMock()

        # Turn 1: Search results
        res1 = MagicMock()
        res1.execution = MagicMock()
        res1.execution.tool_calls_made = ["web_search"]
        res1.requires_clarification = False
        res1.response = "Found 3 articles about Project Titan."
        mock_reasoning.process.return_value = res1

        agent.set_reasoning(mock_reasoning)
        await agent.handle("Search for Project Titan")

        assert agent.turn_state.is_in_follow_up_window(dwell_s=10.0) is True
        assert agent.turn_state.last_response == "Found 3 articles about Project Titan."

        # Turn 2: Follow-up referencing turn 1
        res2 = MagicMock()
        res2.execution = MagicMock()
        res2.execution.tool_calls_made = ["read_file"]
        res2.requires_clarification = False
        res2.response = "Summary of Project Titan: Autonomous vehicle research."
        mock_reasoning.process.return_value = res2

        resp2 = await agent.handle("Summarize the first one")
        assert resp2 == "Summary of Project Titan: Autonomous vehicle research."
        assert agent.turn_state.turn_count == 2

    # 12. No contamination of subsequent turns after failure
    @async_test
    async def test_no_contamination_after_failure(self):
        bus = EventBus()
        cfg = AgentConfig()
        agent = AgentCore(cfg=cfg, bus=bus, router=MagicMock())

        mock_reasoning = MagicMock()
        mock_reasoning.process = AsyncMock()

        # Turn 1: Fails
        mock_reasoning.process.side_effect = RuntimeError("Reasoning crashed on turn 1")
        agent.set_reasoning(mock_reasoning)

        resp1 = await agent.handle("Invalid instruction causing crash")
        # Should degrade safely without crashing the handle call
        assert "error" in resp1.lower() or "sir" in resp1.lower()
        assert agent.turn_state.active_plan_id is None

        # Turn 2: Valid request must not carry over failure
        mock_reasoning.process.side_effect = None
        res2 = MagicMock()
        res2.execution = MagicMock()
        res2.execution.tool_calls_made = ["get_datetime"]
        res2.requires_clarification = False
        res2.response = "All systems operational, sir."
        mock_reasoning.process.return_value = res2

        resp2 = await agent.handle("Status check")
        assert resp2 == "All systems operational, sir."
        assert agent.turn_state.turn_count == 2

    # 13. Generic argument names like "key" are not unnecessarily redacted
    def test_generic_key_sanitization(self):
        payload = {
            "key": "dictionary_primary_key_val",
            "sort_key": "created_at",
            "search_key": "user_id",
            "key_name": "config_section",
            "api_key": "sk-secret-12345",
            "access_token": "bearer-token-abcde",
            "secret_payload": "my-secret-data",
            "nested": {
                "regular_key": "ok_value",
                "private_key": "-----BEGIN PRIVATE KEY-----",
            },
            "item_list": [
                {"key": "val1"},
                {"password": "secret_pwd"},
            ],
        }

        sanitized = sanitize_telemetry(payload)

        # Generic "key" names MUST NOT be redacted
        assert sanitized["key"] == "dictionary_primary_key_val"
        assert sanitized["sort_key"] == "created_at"
        assert sanitized["search_key"] == "user_id"
        assert sanitized["key_name"] == "config_section"
        assert sanitized["nested"]["regular_key"] == "ok_value"
        assert sanitized["item_list"][0]["key"] == "val1"

        # Explicit credential fields MUST be redacted
        assert sanitized["api_key"] == "[REDACTED]"
        assert sanitized["access_token"] == "[REDACTED]"
        assert sanitized["secret_payload"] == "[REDACTED]"
        assert sanitized["nested"]["private_key"] == "[REDACTED]"
        assert sanitized["item_list"][1]["password"] == "[REDACTED]"

    # 14. System tools join bug regression test
    @async_test
    async def test_system_tools_join_regression(self):
        from jarvis.agent.tools.system import get_system_info, list_processes

        # get_system_info test
        res_info = await get_system_info("overview")
        assert isinstance(res_info, ToolResult)
        assert res_info.success is True
        assert len(res_info.data) > 0

        # list_processes test
        res_procs = await list_processes(top_n=3)
        assert isinstance(res_procs, ToolResult)
        assert res_procs.success is True
        assert "PID" in res_procs.data or len(res_procs.data) > 0
