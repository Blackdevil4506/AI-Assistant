import asyncio
import sys
import os
from typing import Any

# Map 'jarvis' to the current directory's package 'JARVIS'
repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
parent_dir = os.path.dirname(repo_root)
sys.path.insert(0, parent_dir)
import JARVIS
sys.modules['jarvis'] = JARVIS

from jarvis.reasoning.reflection import ReflectionEngine, FailureCategory
from jarvis.reasoning.executor import ExecutionResult, ExecutionStatus
from jarvis.reasoning.planner import ExecutionPlan, PlanStrategy
from jarvis.reasoning.intent import IntentResult, IntentCategory


async def mock_llm_analyze(prompt: str) -> str:
    # We simulate different responses based on prompt content
    if "some_hallucination" in prompt:
        return "LLM_HALLUCINATION"
    elif "some_missing_context" in prompt:
        return "MISSING_CONTEXT"
    elif "some_wrong_intent" in prompt:
        return "WRONG_INTENT"
    elif "invalid_response" in prompt:
        return "INVALID_CATEGORY"
    return "TOOL_ERROR"

async def test_llm_classify_failure():
    engine = ReflectionEngine(llm_analyze=mock_llm_analyze)
    
    plan = ExecutionPlan(
        plan_id="p1",
        intent=IntentResult(intent=IntentCategory.FILE_OPERATION, confidence=1.0),
        strategy=PlanStrategy.DIRECT_TOOL,
        steps=[]
    )

    # 1. Test MISSING_CONTEXT
    result1 = ExecutionResult(
        plan_id="p1",
        status=ExecutionStatus.FAILED,
        error="some_missing_context error"
    )
    cat1 = await engine._classify_failure(plan, result1)
    assert cat1 == FailureCategory.MISSING_CONTEXT, f"Expected MISSING_CONTEXT, got {cat1}"
    
    # 2. Test WRONG_INTENT
    result2 = ExecutionResult(
        plan_id="p1",
        status=ExecutionStatus.FAILED,
        error="some_wrong_intent error"
    )
    cat2 = await engine._classify_failure(plan, result2)
    assert cat2 == FailureCategory.WRONG_INTENT, f"Expected WRONG_INTENT, got {cat2}"
    
    # 3. Test Invalid LLM Response (falls back to default heuristic)
    # The default heuristic for an ambiguous failure with NO tool_calls_made is WRONG_INTENT.
    result3 = ExecutionResult(
        plan_id="p1",
        status=ExecutionStatus.FAILED,
        error="invalid_response error"
    )
    cat3 = await engine._classify_failure(plan, result3)
    assert cat3 == FailureCategory.WRONG_INTENT, f"Expected fallback WRONG_INTENT, got {cat3}"

    print("All ReflectionEngine _classify_failure tests passed!")

if __name__ == "__main__":
    asyncio.run(test_llm_classify_failure())
