"""
jarvis/reasoning/browser_planner.py
───────────────────────────────────
Subordinate Browser Mission Planning Helper for TaskPlanner.

IMPORTANT ARCHITECTURAL RULE:
This module is NOT an independent planning authority.
It is a subordinate strategy helper called exclusively by TaskPlanner.
It compiles high-level web requests into canonical MissionStep DAGs supporting:
- Browser readiness / navigation
- Page load / readiness verification
- Semantic web perception (inspecting interactive nodes)
- Element target resolution
- In-page interaction (click, type, select)
- Structured web information extraction
- Provenance tracking
- Causal post-action verification and recovery

TaskPlanner remains the SINGLE planning authority.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from jarvis.reasoning.intent import IntentResult
    from jarvis.reasoning.planner import ExecutionPlan, PlanStep
    from jarvis.memory.types import MemoryContext

logger = logging.getLogger(__name__)


class BrowserPlanner:
    """
    Subordinate strategy helper for decomposing multi-step browser tasks.
    Subordinate to TaskPlanner.
    """

    @staticmethod
    def is_browser_intent(intent: "IntentResult") -> bool:
        """
        Detects whether an intent represents a multi-step browser automation or web task.
        Examples:
        - "Open the website X and click Y"
        - "Find FastAPI dependency injection documentation and tell me the installation requirements"
        - "Go to Amazon, search for laptop, and show me the price"
        """
        from jarvis.reasoning.intent import IntentCategory
        if intent.intent in (IntentCategory.WEB_SEARCH, IntentCategory.AUTOMATION):
            text = intent.raw_text.lower()
            web_indicators = (
                "website", "portal", "browser", "page", "url", "documentation",
                "docs", "search for", "find online", "extract from", "article",
                "look up on", "http://", "https://", "navigate to", "click on",
            )
            return any(w in text for w in web_indicators)
        return False

    def synthesize_browser_mission(
        self,
        intent: "IntentResult",
        context: Optional[Any] = None,
    ) -> List["PlanStep"]:
        """
        Synthesizes a canonical DAG of PlanSteps for multi-step browser orchestration.
        """
        from jarvis.reasoning.planner import PlanStep, StepType, FailurePolicy

        text = intent.raw_text.lower()
        mission_id = f"msn_{uuid.uuid4().hex[:8]}"
        steps: List[PlanStep] = []

        # Determine target URL or search query
        url = "https://duckduckgo.com"
        # Check if an explicit URL was provided
        for word in intent.raw_text.split():
            if word.startswith(("http://", "https://", "www.")):
                url = word if word.startswith("http") else f"https://{word}"
                break

        query = intent.raw_text
        for prefix in ("find", "search for", "look up", "navigate to", "open"):
            if text.startswith(prefix):
                query = intent.raw_text[len(prefix):].strip()
                break

        # Step 1: Ensure browser running and navigate to target URL or search engine
        s_nav = f"step_{uuid.uuid4().hex[:6]}_navigate"
        steps.append(
            PlanStep(
                step_id=s_nav,
                step_type=StepType.TOOL_CALL,
                tool_name="browser_navigate",
                tool_args={"url": url, "mission_id": mission_id},
                depends_on=[],
                on_failure=FailurePolicy.RETRY,
                output_key="navigation_result",
            )
        )

        # If direct URL was not provided, perform search flow
        if "duckduckgo" in url:
            # Step 2: Type search query into search box
            s_type = f"step_{uuid.uuid4().hex[:6]}_search"
            steps.append(
                PlanStep(
                    step_id=s_type,
                    step_type=StepType.TOOL_CALL,
                    tool_name="browser_type",
                    tool_args={
                        "target_query": "search bar",
                        "text": query,
                        "press_enter": True,
                        "mission_id": mission_id,
                    },
                    depends_on=[s_nav],
                    on_failure=FailurePolicy.RETRY,
                    output_key="search_input_result",
                )
            )

            # Step 3: Inspect search results
            s_inspect = f"step_{uuid.uuid4().hex[:6]}_inspect_results"
            steps.append(
                PlanStep(
                    step_id=s_inspect,
                    step_type=StepType.TOOL_CALL,
                    tool_name="browser_inspect",
                    tool_args={"mission_id": mission_id},
                    depends_on=[s_type],
                    on_failure=FailurePolicy.RETRY,
                    output_key="search_results_page",
                )
            )

            # Step 4: Extract structured search results
            s_extract = f"step_{uuid.uuid4().hex[:6]}_extract_results"
            steps.append(
                PlanStep(
                    step_id=s_extract,
                    step_type=StepType.TOOL_CALL,
                    tool_name="browser_extract",
                    tool_args={"mode": "search_results", "mission_id": mission_id},
                    depends_on=[s_inspect],
                    on_failure=FailurePolicy.RETRY,
                    output_key="extracted_search_results",
                )
            )

            # Step 5: Click first organic result
            s_click = f"step_{uuid.uuid4().hex[:6]}_click_top_result"
            steps.append(
                PlanStep(
                    step_id=s_click,
                    step_type=StepType.TOOL_CALL,
                    tool_name="browser_click",
                    tool_args={"target_query": "result title", "mission_id": mission_id},
                    depends_on=[s_extract],
                    on_failure=FailurePolicy.RETRY,
                    output_key="top_result_clicked",
                )
            )

            # Step 6: Extract article content from destination page
            s_read = f"step_{uuid.uuid4().hex[:6]}_extract_article"
            steps.append(
                PlanStep(
                    step_id=s_read,
                    step_type=StepType.TOOL_CALL,
                    tool_name="browser_extract",
                    tool_args={"mode": "article", "mission_id": mission_id},
                    depends_on=[s_click],
                    on_failure=FailurePolicy.RETRY,
                    output_key="page_article_content",
                )
            )

        else:
            # Direct page inspection & extraction flow
            s_inspect = f"step_{uuid.uuid4().hex[:6]}_inspect"
            steps.append(
                PlanStep(
                    step_id=s_inspect,
                    step_type=StepType.TOOL_CALL,
                    tool_name="browser_inspect",
                    tool_args={"mission_id": mission_id},
                    depends_on=[s_nav],
                    on_failure=FailurePolicy.RETRY,
                    output_key="page_elements",
                )
            )

            s_extract = f"step_{uuid.uuid4().hex[:6]}_extract"
            steps.append(
                PlanStep(
                    step_id=s_extract,
                    step_type=StepType.TOOL_CALL,
                    tool_name="browser_extract",
                    tool_args={"mode": "article", "mission_id": mission_id},
                    depends_on=[s_inspect],
                    on_failure=FailurePolicy.RETRY,
                    output_key="extracted_content",
                )
            )

        return steps
