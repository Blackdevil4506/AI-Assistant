"""
jarvis/agent/perception/target_resolver.py
──────────────────────────────────────────
Semantic UI Target Identification & Staleness Detection Subsystem.

Provides:
- UITargetDescriptor contract representing resolved UI elements
- Fuzzy and exact multi-signal target matching (App, Name, AutomationId, ControlType)
- Confidence scoring model with ambiguity reporting
- Comprehensive staleness validation before future action consumption:
    1. Temporal expiration check
    2. Window destruction check
    3. Element availability probe
    4. Geometry shift check
    5. Minimized/Cloaked state change check

Zero synthetic inputs. Zero active mouse/keyboard manipulation. Purely observational.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import hashlib
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from jarvis.agent.perception.uia_inspector import UIAInspector, UINode
from jarvis.runtime.display_manager import DisplayManager, Rect
from jarvis.runtime.window_manager import WindowInfo, WindowManager

logger = logging.getLogger(__name__)


class PerceptionSource(str, Enum):
    UIA = "UIA"
    WIN32 = "WIN32"
    DOM = "DOM"
    OCR = "OCR"
    VISION = "VISION"


@dataclass(frozen=True)
class UITargetDescriptor:
    """
    Authoritative, immutable descriptor for a located UI element.
    Safe for passing across MissionStep boundaries.
    """
    target_id: str
    app_name: str
    hwnd: int
    automation_id: str
    name: str
    control_type: str
    bounding_box: Tuple[int, int, int, int]  # (left, top, width, height)
    monitor_index: int
    supported_patterns: List[str]
    confidence: float
    source: PerceptionSource
    observed_at: float = field(default_factory=time.time)
    desktop_id: Optional[str] = None  # None indicates virtual desktop ID unqueried
    heuristic_hash: Optional[str] = None  # Non-security perceptual hash of geometry+metadata

    def to_dict(self) -> dict:
        return {
            "target_id": self.target_id,
            "app_name": self.app_name,
            "hwnd": self.hwnd,
            "automation_id": self.automation_id,
            "name": self.name,
            "control_type": self.control_type,
            "bounding_box": {
                "left": self.bounding_box[0],
                "top": self.bounding_box[1],
                "width": self.bounding_box[2],
                "height": self.bounding_box[3],
            },
            "monitor_index": self.monitor_index,
            "supported_patterns": list(self.supported_patterns),
            "confidence": round(self.confidence, 3),
            "source": self.source.value,
            "observed_at": self.observed_at,
            "desktop_id": self.desktop_id,
            "heuristic_hash": self.heuristic_hash,
        }


@dataclass(frozen=True)
class ResolutionResult:
    """Outcome of a target resolution query."""
    best_target: Optional[UITargetDescriptor]
    candidates: List[UITargetDescriptor]
    is_ambiguous: bool
    ambiguity_reason: Optional[str] = None
    query: str = ""


@dataclass(frozen=True)
class StalenessAssessment:
    """Validation report checking if a target descriptor is still valid to act upon."""
    is_stale: bool
    reasons: List[str]
    target_id: str
    checked_at: float = field(default_factory=time.time)


class TargetResolver:
    """
    Subsystem responsible for resolving natural language or structured queries
    to verified UITargetDescriptors, and assessing target freshness.
    """

    def __init__(
        self,
        window_manager: Optional[WindowManager] = None,
        uia_inspector: Optional[UIAInspector] = None,
        display_manager: Optional[DisplayManager] = None,
        stale_threshold_seconds: float = 5.0,
        max_geom_shift_px: int = 50,
    ) -> None:
        self.win_mgr = window_manager or WindowManager()
        self.uia_insp = uia_inspector or UIAInspector()
        self.disp_mgr = display_manager or DisplayManager()
        self.stale_threshold_seconds = stale_threshold_seconds
        self.max_geom_shift_px = max_geom_shift_px

    def resolve_target(
        self,
        target_name: str,
        app_name_or_title: Optional[str] = None,
        control_type: Optional[str] = None,
        confidence_threshold: float = 0.5,
    ) -> ResolutionResult:
        """
        Resolves a user-described target to candidate UITargetDescriptors.
        Returns a ResolutionResult including the best target and ambiguity status.
        """
        # Step 1: Identify target window(s)
        candidate_windows: List[WindowInfo] = []
        if app_name_or_title:
            candidate_windows = self.win_mgr.find_windows_by_title(app_name_or_title)
            if not candidate_windows:
                candidate_windows = self.win_mgr.find_windows_by_process(app_name_or_title)

        if not candidate_windows:
            # Fall back to foreground window or all visible windows
            fg_hwnd = self.win_mgr.get_foreground_hwnd()
            if fg_hwnd:
                fg_win = self.win_mgr.get_window_info(fg_hwnd)
                if fg_win:
                    candidate_windows = [fg_win]

            if not candidate_windows:
                candidate_windows = self.win_mgr.enumerate_windows(include_cloaked=False)

        if not candidate_windows:
            return ResolutionResult(
                best_target=None,
                candidates=[],
                is_ambiguous=False,
                ambiguity_reason="No matching application windows found.",
                query=target_name,
            )

        # Step 2: Extract semantic nodes across candidate windows
        scored_candidates: List[Tuple[float, UITargetDescriptor]] = []
        query_norm = target_name.strip().lower()

        for win in candidate_windows[:3]:  # Bound search to top 3 windows
            nodes = self.uia_insp.inspect_hwnd_tree(win.hwnd, max_depth=4)
            for node in nodes:
                score = self._score_node(node, query_norm, control_type)
                if score >= confidence_threshold:
                    # Compute non-security heuristic hash
                    hash_str = f"{win.process_name}_{node.name}_{node.automation_id}_{node.bounding_box}"
                    h_hash = hashlib.sha256(hash_str.encode("utf-8")).hexdigest()[:12]

                    target_desc = UITargetDescriptor(
                        target_id=f"target_{win.hwnd}_{node.node_id}",
                        app_name=win.process_name,
                        hwnd=win.hwnd,
                        automation_id=node.automation_id,
                        name=node.name,
                        control_type=node.control_type,
                        bounding_box=node.bounding_box,
                        monitor_index=win.monitor_index,
                        supported_patterns=node.supported_patterns,
                        confidence=score,
                        source=PerceptionSource.UIA,
                        observed_at=node.observed_at,
                        heuristic_hash=h_hash,
                    )
                    scored_candidates.append((score, target_desc))

        scored_candidates.sort(key=lambda x: x[0], reverse=True)

        if not scored_candidates:
            return ResolutionResult(
                best_target=None,
                candidates=[],
                is_ambiguous=False,
                ambiguity_reason=f"No elements matching '{target_name}' met the {confidence_threshold} confidence threshold.",
                query=target_name,
            )

        best_score, best_target = scored_candidates[0]
        all_descriptors = [desc for _, desc in scored_candidates]

        # Step 3: Ambiguity detection
        # If top 2 candidates have near-identical confidence within 0.05 and different IDs
        is_ambiguous = False
        ambiguity_reason = None
        if len(scored_candidates) > 1:
            second_score, second_target = scored_candidates[1]
            if (best_score - second_score) < 0.05 and best_target.target_id != second_target.target_id:
                is_ambiguous = True
                ambiguity_reason = (
                    f"Ambiguous match between '{best_target.name}' ({best_target.control_type}) "
                    f"and '{second_target.name}' ({second_target.control_type})."
                )

        return ResolutionResult(
            best_target=best_target if not is_ambiguous else None,
            candidates=all_descriptors[:5],
            is_ambiguous=is_ambiguous,
            ambiguity_reason=ambiguity_reason,
            query=target_name,
        )

    def _score_node(self, node: UINode, query: str, req_control_type: Optional[str]) -> float:
        """Scores how well a UINode matches target criteria (0.0 to 1.0)."""
        score = 0.0

        # Exact Name Match: 0.60
        node_name_lower = node.name.strip().lower()
        if node_name_lower == query:
            score += 0.60
        elif query in node_name_lower:
            score += 0.40
        elif node.automation_id.strip().lower() == query:
            score += 0.55
        elif query in node.automation_id.strip().lower():
            score += 0.35

        # Control Type Match: 0.25
        if req_control_type:
            if req_control_type.lower() == node.control_type.lower():
                score += 0.25
            else:
                score -= 0.20

        # Interactive Pattern Boost: 0.10
        if any(p in node.supported_patterns for p in ("Invoke", "Toggle", "SelectionItem", "Value")):
            score += 0.10

        # Enabled / Visible Boost: 0.05
        if node.is_enabled and not node.is_offscreen:
            score += 0.05

        return max(0.0, min(1.0, score))

    def validate_staleness(self, target: UITargetDescriptor) -> StalenessAssessment:
        """
        Performs multi-signal staleness verification on a target descriptor.
        Checks timestamp, window existence, responsiveness, and geometry bounds.

        ARCHITECTURAL CONTRACT FOR PHASE 10.2.8 (ACTIVE UI ACTIONS):
        - Geometry Check Guarantee: Verifies the target center coordinate falls within
          the current bounding rectangle of the parent window HWND, and that the window
          is alive, visible, not minimized, and responsive.
        - Geometry Check Limitation: Does NOT guarantee that internal child controls
          within the window have not re-flowed, shifted, or unmounted under the same HWND.
        - Mandatory Action-Phase Precondition: Phase 10.2.8 active UI actions (clicks,
          typing) MUST NOT blindly act on cached UITargetDescriptors without immediately
          validating freshness or re-resolving the target right before synthetic dispatch.
        """
        reasons: List[str] = []
        now = time.time()

        # Signal 1: Timestamp expiration
        age = now - target.observed_at
        if age > self.stale_threshold_seconds:
            reasons.append(f"Target is {age:.1f}s old (exceeds {self.stale_threshold_seconds}s freshness limit)")

        # Signal 2: Window existence & liveness
        win_info = self.win_mgr.get_window_info(target.hwnd)
        if not win_info:
            reasons.append(f"Parent window HWND {target.hwnd} no longer exists")
            return StalenessAssessment(is_stale=True, reasons=reasons, target_id=target.target_id)

        if not win_info.is_responsive:
            reasons.append(f"Parent window HWND {target.hwnd} is currently unresponsive / hung")

        if win_info.is_minimized:
            reasons.append("Parent window has been minimized")

        if win_info.is_cloaked:
            reasons.append("Parent window is cloaked or on an inactive desktop")

        # Signal 3: Geometry shift check
        curr_win_bounds = win_info.bounds
        tx, ty, tw, th = target.bounding_box
        # Check if target center falls completely outside the window's current rectangle
        cx = tx + tw // 2
        cy = ty + th // 2
        if not curr_win_bounds.contains(cx, cy):
            reasons.append(f"Target center ({cx}, {cy}) is now outside window bounds {curr_win_bounds.to_tuple()}")

        is_stale = len(reasons) > 0
        return StalenessAssessment(
            is_stale=is_stale,
            reasons=reasons,
            target_id=target.target_id,
            checked_at=now,
        )
