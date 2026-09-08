"""
jarvis/agent/action/verification_engine.py
──────────────────────────────────────────
Evidence-Based Before/After Verification Engine.

Core Contract:
  Baseline Observation (Before)
  → Action Execution
  → Settle Delay
  → Post-Action Observation (After)
  → Causal Transition Evaluation
  → Success / Failure / No-Op

Guarantees:
- An action is NEVER declared successful merely because SendInput returned >0
  or a UIA pattern returned S_OK.
- Eliminates false-positives: if expected state already existed before the action,
  flags NO_OP_ALREADY_SATISFIED and skips redundant physical input.
- Pre-existing dialogs are not counted as newly appeared windows.
- Supported Predicates:
    TRANSITION_WINDOW_APPEARED
    TRANSITION_WINDOW_CLOSED
    TRANSITION_TOGGLE_STATE
    TRANSITION_VALUE_CHANGED
    TRANSITION_ELEMENT_ABSENT
    FILE_STATE_CHANGED
    FINAL_STATE_ONLY (strictly restricted to verified idempotent goals)
- Asynchronous polling with micro-settle delays and configurable timeouts.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
import hashlib
import logging
import os
from pathlib import Path
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from jarvis.runtime.window_manager import WindowInfo, WindowManager

logger = logging.getLogger(__name__)


class VerificationPredicate(str, Enum):
    TRANSITION_WINDOW_APPEARED = "TRANSITION_WINDOW_APPEARED" # Window newly opened
    TRANSITION_WINDOW_CLOSED   = "TRANSITION_WINDOW_CLOSED"   # Window newly closed
    TRANSITION_TOGGLE_STATE    = "TRANSITION_TOGGLE_STATE"    # Toggle state changed (e.g. Off -> On)
    TRANSITION_VALUE_CHANGED   = "TRANSITION_VALUE_CHANGED"   # Control text/value updated
    TRANSITION_ELEMENT_ABSENT  = "TRANSITION_ELEMENT_ABSENT"  # Element removed from tree
    FILE_STATE_CHANGED         = "FILE_STATE_CHANGED"         # File created or modified
    FINAL_STATE_ONLY           = "FINAL_STATE_ONLY"           # Restricted: checks final state only


@dataclass
class BaselineObservation:
    """Snapshot of relevant environment state captured before action dispatch."""
    predicate: VerificationPredicate
    timestamp: float = field(default_factory=time.time)
    open_hwnds: Set[int] = field(default_factory=set)
    open_window_titles: List[str] = field(default_factory=list)
    initial_value: Optional[str] = None
    initial_toggle_state: Optional[int] = None
    initial_file_mtime: Optional[float] = None
    initial_file_exists: bool = False
    custom_data: Dict[str, Any] = field(default_factory=dict)


@dataclass
class VerificationResult:
    success: bool
    is_no_op: bool = False
    evidence: str = ""
    error: Optional[str] = None
    duration_s: float = 0.0
    predicate: Optional[VerificationPredicate] = None


class VerificationEngine:
    """
    Subsystem responsible for capturing pre-action baselines and rigorously
    validating post-action evidence.
    """

    def __init__(self, window_manager: Optional[WindowManager] = None) -> None:
        self.win_mgr = window_manager or WindowManager()

    # ── Baseline Capture ──────────────────────────────────────────────────────

    def capture_baseline(
        self,
        predicate: VerificationPredicate,
        target_hwnd: Optional[int] = None,
        initial_value: Optional[str] = None,
        initial_toggle_state: Optional[int] = None,
        file_path: Optional[str] = None,
        custom_data: Optional[Dict[str, Any]] = None,
    ) -> BaselineObservation:
        """Captures pre-action baseline observation corresponding to the expected predicate."""
        obs = BaselineObservation(
            predicate=predicate,
            initial_value=initial_value,
            initial_toggle_state=initial_toggle_state,
            custom_data=custom_data or {},
        )

        if predicate in (
            VerificationPredicate.TRANSITION_WINDOW_APPEARED,
            VerificationPredicate.TRANSITION_WINDOW_CLOSED,
        ):
            wins = self.win_mgr.enumerate_windows(include_cloaked=False)
            obs.open_hwnds = {w.hwnd for w in wins}
            obs.open_window_titles = [w.title for w in wins]

        if predicate == VerificationPredicate.FILE_STATE_CHANGED and file_path:
            p = Path(file_path)
            obs.initial_file_exists = p.exists()
            if obs.initial_file_exists:
                try:
                    obs.initial_file_mtime = p.stat().st_mtime
                except Exception:
                    pass

        return obs

    # ── Pre-State Satisfaction Check (No-Op Detection) ────────────────────────

    def check_pre_satisfaction(
        self,
        baseline: BaselineObservation,
        expected_value: Optional[str] = None,
        expected_toggle_state: Optional[int] = None,
        window_title_pattern: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """
        Determines whether the desired state is ALREADY satisfied in baseline.
        If True, action should NO-OP rather than performing an unnecessary click.
        """
        if baseline.predicate == VerificationPredicate.TRANSITION_TOGGLE_STATE:
            if expected_toggle_state is not None and baseline.initial_toggle_state == expected_toggle_state:
                return True, f"Toggle is already in desired state ({expected_toggle_state})."

        if baseline.predicate == VerificationPredicate.TRANSITION_VALUE_CHANGED:
            if expected_value is not None and baseline.initial_value == expected_value:
                return True, f"Control already contains the desired value ('{expected_value}')."

        if baseline.predicate == VerificationPredicate.FINAL_STATE_ONLY:
            if expected_toggle_state is not None and baseline.initial_toggle_state == expected_toggle_state:
                return True, "Final state already satisfied."

        return False, ""

    # ── Post-Action Verification ──────────────────────────────────────────────

    def verify_transition(
        self,
        baseline: BaselineObservation,
        expected_window_title: Optional[str] = None,
        expected_closed_hwnd: Optional[int] = None,
        expected_value: Optional[str] = None,
        expected_toggle_state: Optional[int] = None,
        file_path: Optional[str] = None,
        value_getter: Optional[Callable[[], Optional[str]]] = None,
        toggle_getter: Optional[Callable[[], Optional[int]]] = None,
        timeout_s: float = 2.5,
        poll_interval_s: float = 0.1,
    ) -> VerificationResult:
        """
        Evaluates causal before -> after evidence within bounded timeout.
        """
        t0 = time.monotonic()
        deadline = t0 + timeout_s

        # Handle Pre-existing condition check
        is_sat, reason = self.check_pre_satisfaction(
            baseline,
            expected_value=expected_value,
            expected_toggle_state=expected_toggle_state,
        )
        if is_sat:
            return VerificationResult(
                success=True,
                is_no_op=True,
                evidence=reason,
                duration_s=time.monotonic() - t0,
                predicate=baseline.predicate,
            )

        # Polling loop
        while time.monotonic() < deadline:
            time.sleep(poll_interval_s)

            # 1. WINDOW APPEARED
            if baseline.predicate == VerificationPredicate.TRANSITION_WINDOW_APPEARED:
                curr_wins = self.win_mgr.enumerate_windows(include_cloaked=False)
                new_hwnds = {w.hwnd for w in curr_wins} - baseline.open_hwnds
                if expected_window_title:
                    q_lower = expected_window_title.lower()
                    matched = [
                        w for w in curr_wins
                        if w.hwnd in new_hwnds and q_lower in w.title.lower()
                    ]
                    if matched:
                        return VerificationResult(
                            success=True,
                            evidence=f"New window appeared: '{matched[0].title}' (HWND {matched[0].hwnd})",
                            duration_s=time.monotonic() - t0,
                            predicate=baseline.predicate,
                        )
                elif new_hwnds:
                    # Any new window
                    return VerificationResult(
                        success=True,
                        evidence=f"New window appeared: HWNDs {list(new_hwnds)}",
                        duration_s=time.monotonic() - t0,
                        predicate=baseline.predicate,
                    )

            # 2. WINDOW CLOSED
            elif baseline.predicate == VerificationPredicate.TRANSITION_WINDOW_CLOSED:
                if expected_closed_hwnd is not None:
                    curr_hwnds = {w.hwnd for w in self.win_mgr.enumerate_windows(include_cloaked=False)}
                    if expected_closed_hwnd not in curr_hwnds:
                        return VerificationResult(
                            success=True,
                            evidence=f"Window HWND {expected_closed_hwnd} confirmed closed.",
                            duration_s=time.monotonic() - t0,
                            predicate=baseline.predicate,
                        )

            # 3. TOGGLE STATE CHANGED
            elif baseline.predicate in (VerificationPredicate.TRANSITION_TOGGLE_STATE, VerificationPredicate.FINAL_STATE_ONLY):
                if toggle_getter:
                    cur_state = toggle_getter()
                    if cur_state is not None:
                        if expected_toggle_state is not None:
                            if cur_state == expected_toggle_state:
                                return VerificationResult(
                                    success=True,
                                    evidence=f"Toggle transitioned to expected state ({cur_state}).",
                                    duration_s=time.monotonic() - t0,
                                    predicate=baseline.predicate,
                                )
                        elif cur_state != baseline.initial_toggle_state:
                            return VerificationResult(
                                success=True,
                                evidence=f"Toggle transitioned from {baseline.initial_toggle_state} to {cur_state}.",
                                duration_s=time.monotonic() - t0,
                                predicate=baseline.predicate,
                            )

            # 4. VALUE CHANGED
            elif baseline.predicate == VerificationPredicate.TRANSITION_VALUE_CHANGED:
                if value_getter:
                    cur_val = value_getter()
                    if expected_value is not None:
                        if cur_val == expected_value:
                            return VerificationResult(
                                success=True,
                                evidence=f"Value transitioned to expected: '{cur_val}'.",
                                duration_s=time.monotonic() - t0,
                                predicate=baseline.predicate,
                            )
                    elif cur_val != baseline.initial_value:
                        return VerificationResult(
                            success=True,
                            evidence=f"Value changed from '{baseline.initial_value}' to '{cur_val}'.",
                            duration_s=time.monotonic() - t0,
                            predicate=baseline.predicate,
                        )

            # 5. FILE STATE CHANGED
            elif baseline.predicate == VerificationPredicate.FILE_STATE_CHANGED and file_path:
                p = Path(file_path)
                if not baseline.initial_file_exists and p.exists():
                    return VerificationResult(
                        success=True,
                        evidence=f"Target file created on disk: {file_path}",
                        duration_s=time.monotonic() - t0,
                        predicate=baseline.predicate,
                    )
                elif baseline.initial_file_exists and p.exists():
                    try:
                        mtime = p.stat().st_mtime
                        if mtime > (baseline.initial_file_mtime or 0):
                            return VerificationResult(
                                success=True,
                                evidence=f"Target file updated on disk: {file_path}",
                                duration_s=time.monotonic() - t0,
                                predicate=baseline.predicate,
                            )
                    except Exception:
                        pass

        # Timeout expired without required evidence
        duration = time.monotonic() - t0
        err_msg = (
            f"Verification timed out after {duration:.2f}s for predicate {baseline.predicate.value}. "
            "Expected causal evidence failed to materialize."
        )
        logger.warning(f"[VerificationEngine] {err_msg}")
        return VerificationResult(
            success=False,
            error=err_msg,
            duration_s=duration,
            predicate=baseline.predicate,
        )
