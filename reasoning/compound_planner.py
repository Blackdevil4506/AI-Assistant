"""
jarvis/reasoning/compound_planner.py
───────────────────────────────────
Subordinate compound desktop mission planning helper for TaskPlanner.

IMPORTANT ARCHITECTURAL RULE:
This module is NOT an independent planning authority.
It is a subordinate strategy helper called exclusively by TaskPlanner.
It compiles high-level semantic intent into canonical MissionStep DAGs
supporting:
- Launch / navigation
- Readiness wait (bounded polling)
- Desktop perception
- Target resolution
- State inspection
- Conditional branching
- Bounded action
- Verification
- Final report

Never generates hardcoded pixel coordinates.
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


class CompoundDesktopPlanner:
    """
    Subordinate strategy helper for synthesizing multi-step desktop missions.
    Subordinate to TaskPlanner.
    """

    @staticmethod
    def is_compound_desktop_intent(intent: "IntentResult") -> bool:
        """
        Detect whether intent represents a compound desktop orchestration request.
        Examples:
        - "Check Bluetooth in Settings and enable if disabled"
        - "Check whether Bluetooth is enabled in Windows Settings"
        - "Inspect WiFi and connect if disconnected"
        - Multi-step GUI observation + conditional action
        """
        text = intent.raw_text.lower()
        has_gui_surface = any(
            w in text for w in ("settings", "control panel", "bluetooth", "wifi", "network", "display", "audio")
        )
        has_compound_logic = any(
            w in text for w in (
                "check", "inspect", "if disabled", "if off", "if not", "and enable", "and turn on",
                "enable it if", "turn it on if", "verify"
            )
        )
        return has_gui_surface and has_compound_logic

    def synthesize_compound_mission(
        self,
        intent: "IntentResult",
        context: Optional[Any] = None,
    ) -> List["PlanStep"]:
        """
        Synthesize a canonical DAG of PlanSteps for compound desktop interaction.
        """
        from jarvis.reasoning.planner import PlanStep, StepType, FailurePolicy

        text = intent.raw_text.lower()
        steps: List[PlanStep] = []

        # ── Target Domain: Windows Settings Bluetooth ──
        if "bluetooth" in text:
            # Step 1: Launch Windows Settings page directly (ms-settings:bluetooth)
            s_launch = f"step_{uuid.uuid4().hex[:6]}_launch"
            steps.append(PlanStep(
                step_id=s_launch,
                step_type=StepType.TOOL_CALL,
                tool_name="launch_app",
                tool_args={"app_name": "ms-settings:bluetooth"},
                depends_on=[],
                on_failure=FailurePolicy.RETRY,
                output_key="launch_status",
            ))

            # Step 2: Readiness wait / window inspection
            s_ready = f"step_{uuid.uuid4().hex[:6]}_ready"
            steps.append(PlanStep(
                step_id=s_ready,
                step_type=StepType.TOOL_CALL,
                tool_name="list_windows",
                tool_args={},
                depends_on=[s_launch],
                on_failure=FailurePolicy.RETRY,
                output_key="windows_list",
            ))

            # Step 3: Semantic target resolution & state perception
            s_perceive = f"step_{uuid.uuid4().hex[:6]}_perceive"
            steps.append(PlanStep(
                step_id=s_perceive,
                step_type=StepType.TOOL_CALL,
                tool_name="find_ui_target",
                tool_args={
                    "target_name": "Bluetooth",
                    "window_title": "Settings",
                    "control_type": "Button",
                },
                depends_on=[s_ready],
                on_failure=FailurePolicy.RETRY,
                output_key="bluetooth_target",
            ))

            # Step 4: UI controls inspection for current toggle state
            s_inspect = f"step_{uuid.uuid4().hex[:6]}_inspect"
            steps.append(PlanStep(
                step_id=s_inspect,
                step_type=StepType.TOOL_CALL,
                tool_name="inspect_window_controls",
                tool_args={"window_title": "Settings", "max_depth": 3},
                depends_on=[s_perceive],
                on_failure=FailurePolicy.SKIP,
                output_key="bluetooth_state",
            ))

            # Check if intent asks for conditional mutation (e.g. "enable if disabled")
            needs_enable = any(w in text for w in ("enable", "turn on", "activate"))

            if needs_enable:
                # Step 5: Conditional Branching step
                s_branch = f"step_{uuid.uuid4().hex[:6]}_branch"
                steps.append(PlanStep(
                    step_id=s_branch,
                    step_type=StepType.BRANCH,
                    tool_args={"condition_key": "bluetooth_state", "expected": "Off"},
                    depends_on=[s_inspect],
                    on_failure=FailurePolicy.SKIP,
                    output_key="needs_enable_branch",
                ))

                # Step 6: Controlled Action (Click toggle) - guarded by branch condition
                s_action = f"step_{uuid.uuid4().hex[:6]}_action"
                action_step = PlanStep(
                    step_id=s_action,
                    step_type=StepType.TOOL_CALL,
                    tool_name="click_ui_target",
                    tool_args={
                        "target_query": "Bluetooth toggle",
                        "window_title": "Settings",
                        "expected_toggle_state": "On",
                    },
                    depends_on=[s_branch],
                    condition_key="bluetooth_state",
                    expected_value="Off",
                    on_failure=FailurePolicy.SKIP,
                    output_key="action_result",
                )
                action_step.is_consequential = False  # Benign bounded toggle with expected state
                action_step.idempotency_key = f"toggle_bt_on_{uuid.uuid4().hex[:6]}"
                steps.append(action_step)

                # Step 7: Verification of resulting state
                s_verify = f"step_{uuid.uuid4().hex[:6]}_verify"
                steps.append(PlanStep(
                    step_id=s_verify,
                    step_type=StepType.TOOL_CALL,
                    tool_name="inspect_window_controls",
                    tool_args={"window_title": "Settings", "max_depth": 3},
                    depends_on=[s_action],
                    on_failure=FailurePolicy.SKIP,
                    output_key="verified_state",
                ))
                s_last = s_verify
            else:
                s_last = s_inspect

            # Note: Never blindly call kill_process as cleanup.
            # If ownership of the launched window cannot be verified, leave it open rather than terminate it.
            # Graceful cleanup can only target verified HWNDs via close_window when HWND is tracked.
            return steps

        # ── Target Domain: General Peripheral / Device Check ──
        if any(w in text for w in ("usb", "peripherals", "connected devices")):
            s_dev = f"step_{uuid.uuid4().hex[:6]}_get_devices"
            steps.append(PlanStep(
                step_id=s_dev,
                step_type=StepType.TOOL_CALL,
                tool_name="get_connected_devices",
                tool_args={"bus_type": "USB"},
                depends_on=[],
                on_failure=FailurePolicy.RETRY,
                output_key="connected_devices",
            ))
            return steps

        # ── Target Domain: General Desktop Surface ──
        s_list = f"step_{uuid.uuid4().hex[:6]}_list_windows"
        steps.append(PlanStep(
            step_id=s_list,
            step_type=StepType.TOOL_CALL,
            tool_name="list_windows",
            tool_args={},
            depends_on=[],
            on_failure=FailurePolicy.RETRY,
            output_key="open_windows",
        ))
        return steps
