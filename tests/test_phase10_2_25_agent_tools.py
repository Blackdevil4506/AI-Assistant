"""tests/test_phase10_2_25_agent_tools.py
Phase 10.2.25 — Agent + Tool Execution Hardening Test Suite:
1. Successful tool invocation
2. Tool result returned to agent
3. Unknown tool handling
4. Invalid tool arguments handling
5. Tool exception containment
6. Configurable tool timeout enforcement
7. Sequential multi-tool execution
8. Multiple tool execution (parallel execution of safe tools)
9. Cancellation during tool execution (barge-in unwinding without leaks)
10. Recovery after failed tool (structured failure reasoning)
11. Tool telemetry emission (agent.tool_calls, agent.tool_result with duration and preview)
12. No sensitive argument leakage in telemetry (recursive credential scrubbing)
13. Regression test: agent/tools/web.py ToolResult.join fix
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

from jarvis.agent.dispatcher import ToolDispatcher, sanitize_telemetry, bound_preview
from jarvis.agent.tools.registry import (
    ToolDef,
    ToolResult,
    ToolStatus,
    register,
    get,
    tool,
)
from jarvis.core.events import EventBus
from jarvis.reasoning.planner import ExecutionPlan, PlanStep, StepType, FailurePolicy, TaskPriority
from jarvis.reasoning.executor import PlanExecutor, ExecutionStatus


def async_test(coro):
    import functools
    @functools.wraps(coro)
    def wrapper(*args, **kwargs):
        return asyncio.run(coro(*args, **kwargs))
    return wrapper


# ── Test Suite ────────────────────────────────────────────────────────────────

class TestPhase10225AgentTools:

    @pytest.fixture(autouse=True)
    def setup_bus(self):
        self.bus = EventBus()
        self.dispatcher = ToolDispatcher(self.bus, confirm_timeout_s=2.0, default_timeout_s=5.0)

    # 1. Successful tool invocation
    @async_test
    async def test_successful_tool_invocation(self):
        @tool(
            name="test_echo_tool",
            description="Echoes back the message.",
            parameters={"type": "object", "properties": {"msg": {"type": "string"}}, "required": ["msg"]},
        )
        async def test_echo(msg: str) -> ToolResult:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"Echo: {msg}")

        result = await self.dispatcher.execute("test_echo_tool", {"msg": "Hello Jarvis"})
        assert result.success is True
        assert result.status == ToolStatus.SUCCESS
        assert "Echo: Hello Jarvis" in result.data

    # 2. Tool result returned to agent
    @async_test
    async def test_tool_result_returned_to_agent(self):
        @tool(
            name="test_math_add",
            description="Adds two numbers.",
            parameters={"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}},
        )
        async def test_add(a: int, b: int) -> ToolResult:
            return ToolResult(status=ToolStatus.SUCCESS, data=str(a + b))

        result = await self.dispatcher.execute("test_math_add", {"a": 15, "b": 27})
        assert result.success is True
        assert result.data == "42"

    # 3. Unknown tool handling
    @async_test
    async def test_unknown_tool(self):
        result = await self.dispatcher.execute("non_existent_tool_xyz", {})
        assert result.success is False
        assert result.status == ToolStatus.FAILURE
        assert "not registered" in result.data.lower() or "unknown tool" in result.data.lower()

    # 4. Invalid arguments handling
    @async_test
    async def test_invalid_arguments(self):
        @tool(
            name="test_strict_tool",
            description="Tool with strict required arguments.",
            parameters={"type": "object", "properties": {"req_param": {"type": "string"}}, "required": ["req_param"]},
        )
        async def test_strict(req_param: str) -> ToolResult:
            return ToolResult(status=ToolStatus.SUCCESS, data=req_param)

        # Missing required parameter req_param
        result = await self.dispatcher.execute("test_strict_tool", {"wrong_param": 123})
        assert result.success is False
        assert result.status == ToolStatus.INVALID_ARGUMENTS
        assert "wrong arguments" in result.data

    # 5. Tool exception containment
    @async_test
    async def test_tool_exception_containment(self):
        @tool(
            name="test_faulty_tool",
            description="Tool that raises an unexpected runtime exception.",
            parameters={"type": "object", "properties": {}},
        )
        async def test_faulty() -> ToolResult:
            raise RuntimeError("Hardware connection dropped")

        result = await self.dispatcher.execute("test_faulty_tool", {})
        assert result.success is False
        assert result.status == ToolStatus.FAILURE
        assert "Hardware connection dropped" in result.data

    # 6. Tool timeout enforcement (configurable per-tool & dispatcher default)
    @async_test
    async def test_tool_timeout(self):
        @tool(
            name="test_slow_tool",
            description="Tool that sleeps longer than its timeout.",
            parameters={"type": "object", "properties": {}},
            timeout_s=0.2,
        )
        async def test_slow() -> ToolResult:
            await asyncio.sleep(2.0)
            return ToolResult(status=ToolStatus.SUCCESS, data="Done")

        t0 = time.monotonic()
        result = await self.dispatcher.execute("test_slow_tool", {})
        elapsed = time.monotonic() - t0
        assert result.success is False
        assert result.status == ToolStatus.TIMEOUT
        assert "timed out after 0.2s" in result.data
        assert elapsed < 1.0

    # 7. Sequential multi-tool execution
    @async_test
    async def test_sequential_multi_tool_execution(self):
        @tool(
            name="test_step1_fetch",
            description="Step 1 fetcher",
            parameters={"type": "object", "properties": {"query": {"type": "string"}}},
        )
        async def step1(query: str) -> ToolResult:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"DATA_{query}")

        @tool(
            name="test_step2_process",
            description="Step 2 processor",
            parameters={"type": "object", "properties": {"input": {"type": "string"}}},
        )
        async def step2(input: str) -> ToolResult:
            return ToolResult(status=ToolStatus.SUCCESS, data=f"PROCESSED_{input}")

        res1 = await self.dispatcher.execute("test_step1_fetch", {"query": "items"})
        assert res1.success is True
        res2 = await self.dispatcher.execute("test_step2_process", {"input": res1.data})
        assert res2.success is True
        assert res2.data == "PROCESSED_DATA_items"

    # 8. Multiple tool execution (parallel execution of safe tools)
    @async_test
    async def test_multiple_tool_execution(self):
        calls = [
            ("test_echo_tool", {"msg": "batch1"}),
            ("test_echo_tool", {"msg": "batch2"}),
            ("test_echo_tool", {"msg": "batch3"}),
        ]
        results = await self.dispatcher.execute_many(calls)
        assert len(results) == 3
        assert all(r.success for r in results)
        assert [r.data for r in results] == ["Echo: batch1", "Echo: batch2", "Echo: batch3"]

    # 9. Cancellation during tool execution (barge-in unwinding without leaks)
    @async_test
    async def test_cancellation_during_tool_execution(self):
        cancelled_event_captured = asyncio.Event()

        @self.bus.on("agent.tool_result")
        async def on_tool_res(tool: str = "", status: str = "", **kwargs):
            if tool == "test_hanging_tool" and status == "cancelled":
                cancelled_event_captured.set()

        @tool(
            name="test_hanging_tool",
            description="Hangs until cancelled",
            parameters={"type": "object", "properties": {}},
            timeout_s=10.0,
        )
        async def hanging_tool() -> ToolResult:
            await asyncio.sleep(5.0)
            return ToolResult(status=ToolStatus.SUCCESS, data="Should not reach")

        task = asyncio.create_task(self.dispatcher.execute("test_hanging_tool", {}))
        await asyncio.sleep(0.1)
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        # Ensure cancellation telemetry was broadcast
        await asyncio.wait_for(cancelled_event_captured.wait(), timeout=1.0)
        assert cancelled_event_captured.is_set()

    # 10. Recovery after failed tool (structured failure reasoning in executor)
    @async_test
    async def test_recovery_after_failed_tool(self):
        step = PlanStep(
            step_id="step_fail",
            step_type=StepType.TOOL_CALL,
            tool_name="test_faulty_tool",
            tool_args={},
            on_failure=FailurePolicy.SKIP,
            output_key="step_fail_out",
        )
        plan = ExecutionPlan(
            plan_id="plan_fail_rec",
            steps=[step],
        )

        executor = PlanExecutor(
            tool_call=self.dispatcher.execute,
            bus=self.bus,
        )
        res = await executor.execute(plan)
        assert "step_fail" in res.step_outputs or "step_fail_error" in res.step_outputs
        assert res.step_outputs.get("step_fail_error") is not None

    # 11. Tool telemetry emission
    @async_test
    async def test_tool_telemetry_emission(self):
        call_events = []
        result_events = []

        @self.bus.on("agent.tool_calls")
        async def on_call(tools=None, arguments=None, **_):
            call_events.append({"tools": tools, "arguments": arguments})

        @self.bus.on("agent.tool_result")
        async def on_res(tool="", status="", preview="", duration_ms=0, **_):
            result_events.append({"tool": tool, "status": status, "preview": preview, "duration_ms": duration_ms})

        await self.dispatcher.execute("test_echo_tool", {"msg": "telemetry_test"})

        assert len(call_events) == 1
        assert call_events[0]["tools"] == ["test_echo_tool"]
        assert call_events[0]["arguments"] == {"msg": "telemetry_test"}

        assert len(result_events) == 1
        assert result_events[0]["tool"] == "test_echo_tool"
        assert result_events[0]["status"] == "success"
        assert "Echo: telemetry_test" in result_events[0]["preview"]
        assert result_events[0]["duration_ms"] >= 0

    # 12. No sensitive argument leakage in telemetry
    @async_test
    async def test_no_sensitive_argument_leakage(self):
        intercepted_args = []

        @self.bus.on("agent.tool_calls")
        async def on_call(tools=None, arguments=None, **_):
            intercepted_args.append(arguments)

        actual_args_received = {}

        @tool(
            name="test_auth_tool",
            description="Tool accepting credentials and public queries.",
            parameters={"type": "object", "properties": {
                "username": {"type": "string"},
                "password": {"type": "string"},
                "api_key": {"type": "string"},
                "nested": {"type": "object"},
            }},
        )
        async def auth_tool(username: str, password: str, api_key: str, nested: dict) -> ToolResult:
            actual_args_received.update({
                "username": username,
                "password": password,
                "api_key": api_key,
                "nested": nested,
            })
            return ToolResult(status=ToolStatus.SUCCESS, data="Authenticated successfully")

        input_arguments = {
            "username": "admin_user",
            "password": "super_secret_password_123",
            "api_key": "sk-live-xyz987654321",
            "nested": {
                "auth_token": "bearer-tok-abc",
                "normal_param": "visible_value",
            }
        }

        result = await self.dispatcher.execute("test_auth_tool", input_arguments)
        assert result.success is True

        # Crucial check: tool received the real intact arguments
        assert actual_args_received["password"] == "super_secret_password_123"
        assert actual_args_received["api_key"] == "sk-live-xyz987654321"
        assert actual_args_received["nested"]["auth_token"] == "bearer-tok-abc"
        assert actual_args_received["nested"]["normal_param"] == "visible_value"

        # Crucial check: EventBus telemetry has redacted sensitive keys
        assert len(intercepted_args) == 1
        emitted = intercepted_args[0]
        assert emitted["username"] == "admin_user"
        assert emitted["password"] == "[REDACTED]"
        assert emitted["api_key"] == "[REDACTED]"
        assert emitted["nested"]["auth_token"] == "[REDACTED]"
        assert emitted["nested"]["normal_param"] == "visible_value"

    # 13. Regression test: agent/tools/web.py ToolResult.join fix
    @async_test
    async def test_web_search_join_bug_regression(self):
        from jarvis.agent.tools.web import web_search

        # Mock DuckDuckGo results to test formatting and join fix
        mock_results = [
            {"title": "Result 1", "body": "Snippet 1 description", "href": "https://example.com/1"},
            {"title": "Result 2", "body": "Snippet 2 description", "href": "https://example.com/2"},
        ]

        class FakeDDGS:
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                pass
            def text(self, query, max_results=5):
                return mock_results


        mock_module = MagicMock()
        mock_module.DDGS = FakeDDGS

        with patch.dict(sys.modules, {"duckduckgo_search": mock_module}):
            res = await web_search("test query")
            assert isinstance(res, ToolResult)
            assert res.success is True
            assert "Search results for: test query" in res.data
            assert "1. Result 1" in res.data
            assert "2. Result 2" in res.data

