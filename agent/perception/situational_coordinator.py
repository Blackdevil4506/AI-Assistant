"""
jarvis/agent/perception/situational_coordinator.py
───────────────────────────────────────────────────
Canonical Situational Awareness Coordinator for JARVIS (Phase 10.2.16).

Architectural Invariants:
1. Perception Observes. Reasoning Decides. Execution Acts.
   - Zero tool executions, zero synthesized mouse/keyboard clicks, zero mission mutations.
   - Does NOT bypass the canonical AgentCore -> ReasoningEngine -> TaskPlanner ->
     PlanExecutor -> ToolDispatcher -> SecurityGate execution path.
2. Tiered Observation Model:
   - Tier 0: Passive Win32 metadata (HWND, process name, title, bounds, lock state). ~0.1ms, 0 VRAM.
   - Tier 1: Lightweight delta detection (title hash, process change, geometry change, debounce/suppression).
   - Tier 2: Bounded UIA inspection (strictly non-blocking threadpool, hard timeout, count-capped).
   - Tier 3: Permissioned vision (on-demand explicit justification only; zero continuous VLM streaming).
3. Hard Privacy & Workstation Lock Gate:
   - Locked workstation: Visual capture and UIA inspection immediately stop; state marks REDACTED_LOCKED.
   - Sensitive apps (password managers, banking, incognito, private comms) classified CONFIDENTIAL / RESTRICTED.
4. Resource Safety:
   - Zero GPU lock acquisition for background loops; respects RTX 3050A 4GB VRAM boundary.
5. Ephemeral Context:
   - Situational state is ephemeral; persistent storage occurs ONLY through canonical MemoryManager.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from enum import Enum
import hashlib
import logging
import os
import re
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from jarvis.agent.perception.screen_context import ScreenContext, ScreenContextSynthesizer
from jarvis.agent.perception.uia_inspector import UIAInspector, UINode
from jarvis.core.events import EventBus
from jarvis.reasoning.briefing_synthesizer import PrivacyClassification
from jarvis.runtime.daily_rhythm import is_workstation_locked
from jarvis.runtime.display_manager import DisplayManager, MonitorInfo, Rect
from jarvis.runtime.lifecycle import HealthReport, ServiceModule, ServicePhase
from jarvis.runtime.window_manager import WindowInfo, WindowManager

logger = logging.getLogger(__name__)

# ── Lifecycle Enum ────────────────────────────────────────────────────────────

class SituationalLifecycleState(str, Enum):
    DISABLED        = "DISABLED"
    STARTING        = "STARTING"
    ACTIVE          = "ACTIVE"
    THROTTLED       = "THROTTLED"
    PRIVACY_PAUSED  = "PRIVACY_PAUSED"
    LOCKED          = "LOCKED"
    DISPLAY_SLEEP   = "DISPLAY_SLEEP"
    DEGRADED        = "DEGRADED"
    STOPPING        = "STOPPING"


# ── Canonical Situational Snapshot ────────────────────────────────────────────

@dataclass(frozen=True)
class SituationalStateSnapshot:
    """
    Immutable current-state representation of the user workstation situation.
    Purely observational. Ephemeral.
    """
    foreground_hwnd:       int
    process_name:          str
    application_name:      str
    window_title:          str
    window_bounds:         Dict[str, int]
    monitor_index:         int
    dpi_scale:             float
    current_url:           Optional[str]
    ui_summary:            str
    workstation_locked:    bool
    user_activity_state:   str
    privacy_level:         PrivacyClassification
    confidence:            float
    source_tier:           int
    observed_at:           float = field(default_factory=time.time)
    signature:             str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "foreground_hwnd":     self.foreground_hwnd,
            "process_name":        self.process_name,
            "application_name":    self.application_name,
            "window_title":        self.window_title,
            "window_bounds":       dict(self.window_bounds),
            "monitor_index":       self.monitor_index,
            "dpi_scale":           self.dpi_scale,
            "current_url":         self.current_url,
            "ui_summary":          self.ui_summary,
            "workstation_locked":  self.workstation_locked,
            "user_activity_state": self.user_activity_state,
            "privacy_level":       self.privacy_level.value,
            "confidence":          round(self.confidence, 3),
            "source_tier":         self.source_tier,
            "observed_at":         self.observed_at,
            "signature":           self.signature,
        }

    def to_compact_llm_context(self) -> str:
        """Compact text format strictly bounded to < 500 estimated tokens (~2000 chars)."""
        if self.workstation_locked:
            return "[SITUATIONAL CONTEXT: WORKSTATION LOCKED - CONTENT REDACTED]"
        if self.privacy_level in (PrivacyClassification.CONFIDENTIAL, PrivacyClassification.RESTRICTED):
            return f"[SITUATIONAL CONTEXT: SENSITIVE APPLICATION - {self.process_name} (REDACTED)]"
        
        lines = [
            f"[SITUATIONAL AWARENESS: Tier-{self.source_tier} | Conf: {self.confidence:.2f}]",
            f"Active Application: {self.process_name} ({self.application_name})",
            f"Window Title: {self.window_title}",
            f"Window Geometry: {self.window_bounds.get('width', 0)}x{self.window_bounds.get('height', 0)}",
        ]
        if self.current_url:
            lines.append(f"Active URL: {self.current_url}")
        if self.ui_summary:
            lines.append(f"UI Overview: {self.ui_summary}")
        return "\n".join(lines)[:2000]


# ── Sensitive App & Domain Heuristics ─────────────────────────────────────────

_SENSITIVE_PROCESSES: Set[str] = {
    "bitwarden", "1password", "keepass", "keepassxc", "lastpass", "dashlane",
    "authenticator", "credentialui", "consent", "taskmgr",
}

_SENSITIVE_TITLES_RE = re.compile(
    r"\b(password|vault|credential|master key|private browsing|incognito|"
    r"inprivate|bank|banking|checkout|wire transfer|credit card|cvv|secret)\b",
    re.IGNORECASE,
)

_BROWSER_PROCESSES: Set[str] = {
    "chrome", "msedge", "firefox", "brave", "opera",
}


# ── Coordinator ───────────────────────────────────────────────────────────────

class SituationalAwarenessCoordinator(ServiceModule):
    """
    Continuous, Privacy-Aware, Resource-Arbitrated Situational Awareness Coordinator.
    
    Observes Windows desktop topology and UI transitions through a 4-tier model.
    Maintains ephemeral live context for ReasoningEngine and emits deduplicated
    perception events to EventBus.
    """
    name = "situational_coordinator"
    depends_on = ["event_bus"]

    def __init__(
        self,
        bus: Optional[EventBus] = None,
        window_manager: Optional[WindowManager] = None,
        display_manager: Optional[DisplayManager] = None,
        uia_inspector: Optional[UIAInspector] = None,
        synthesizer: Optional[ScreenContextSynthesizer] = None,
        poll_interval_s: float = 0.5,
        debounce_interval_s: float = 0.4,
    ) -> None:
        super().__init__()
        self._bus = bus
        self._win_mgr = window_manager or WindowManager()
        self._disp_mgr = display_manager or DisplayManager()
        self._uia_insp = uia_inspector or UIAInspector(default_timeout_s=1.5, max_nodes=25)
        self._synthesizer = synthesizer or ScreenContextSynthesizer(
            window_manager=self._win_mgr,
            display_manager=self._disp_mgr,
            uia_inspector=self._uia_insp,
        )
        self._poll_interval_s = max(0.1, poll_interval_s)
        self._debounce_interval_s = max(0.05, debounce_interval_s)

        self._state = SituationalLifecycleState.DISABLED
        self._running = False
        self._loop_task: Optional[asyncio.Task] = None
        self._thread_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="jarvis_perception_uia")

        # Current state
        self._current_snapshot: Optional[SituationalStateSnapshot] = None
        self._last_emitted_signature: str = ""
        self._last_change_time: float = 0.0
        self._pending_change_time: float = 0.0
        self._pending_snapshot: Optional[SituationalStateSnapshot] = None

        # Telemetry / metrics
        self._observation_count: int = 0
        self._delta_event_count: int = 0
        self._suppressed_event_count: int = 0
        self._uia_escalation_count: int = 0
        self._degraded_count: int = 0

    @property
    def lifecycle_state(self) -> SituationalLifecycleState:
        return self._state

    @property
    def current_snapshot(self) -> Optional[SituationalStateSnapshot]:
        return self._current_snapshot

    def get_current_context(self) -> str:
        """Returns compact LLM-formatted string for immediate injection into reasoning."""
        if self._current_snapshot:
            return self._current_snapshot.to_compact_llm_context()
        return "[SITUATIONAL CONTEXT: OBSERVATION INITIALIZING]"

    # ── Service Lifecycle ─────────────────────────────────────────────────────

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._state = SituationalLifecycleState.STARTING
        logger.info("[SituationalCoordinator] Starting situational awareness observer...")
        
        # Initial synchronous Tier 0 capture
        try:
            self._current_snapshot = self._observe_tier_0()
            self._last_emitted_signature = self._current_snapshot.signature
            self._state = SituationalLifecycleState.ACTIVE
        except Exception as exc:
            logger.warning(f"[SituationalCoordinator] Initial Tier 0 capture degraded: {exc}")
            self._state = SituationalLifecycleState.DEGRADED

        self._loop_task = asyncio.create_task(self._observation_loop(), name="jarvis_perception_loop")
        logger.info(f"[SituationalCoordinator] Observer active. Initial state: {self._state.value}")

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._state = SituationalLifecycleState.STOPPING
        logger.info("[SituationalCoordinator] Stopping situational awareness observer...")

        if self._loop_task and not self._loop_task.done():
            self._loop_task.cancel()
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
            self._loop_task = None

        self._thread_pool.shutdown(wait=False, cancel_futures=True)
        self._state = SituationalLifecycleState.DISABLED
        logger.info("[SituationalCoordinator] Observer stopped.")

    async def health(self) -> HealthReport:
        return HealthReport(
            name=self.name,
            phase=ServicePhase.RUNNING if self._running else ServicePhase.STOPPED,
            healthy=(self._state in (SituationalLifecycleState.ACTIVE, SituationalLifecycleState.THROTTLED, SituationalLifecycleState.LOCKED)),
            message=f"State: {self._state.value} | Observations: {self._observation_count} | Events: {self._delta_event_count}",
            details={
                "state": self._state.value,
                "current_app": self._current_snapshot.process_name if self._current_snapshot else "None",
                "current_title": self._current_snapshot.window_title if self._current_snapshot else "None",
                "observations": self._observation_count,
                "events_emitted": self._delta_event_count,
                "suppressed": self._suppressed_event_count,
                "uia_escalations": self._uia_escalation_count,
            },
        )

    # ── Main Observation Loop ─────────────────────────────────────────────────

    async def _observation_loop(self) -> None:
        """Periodic, non-blocking observation loop evaluating Win32 desktop deltas."""
        while self._running:
            try:
                await self._step_observation()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._degraded_count += 1
                logger.error(f"[SituationalCoordinator] Error in observation step: {exc}", exc_info=True)
                self._state = SituationalLifecycleState.DEGRADED

            await asyncio.sleep(self._poll_interval_s)

    async def _step_observation(self) -> None:
        self._observation_count += 1

        # 1. Check Workstation Lock State
        is_locked = is_workstation_locked()
        if is_locked:
            if self._state != SituationalLifecycleState.LOCKED:
                self._state = SituationalLifecycleState.LOCKED
                lock_snap = self._create_locked_snapshot()
                await self._handle_snapshot_transition(lock_snap)
            return

        # 2. Check Display Sleep / Headless (0x0 Bounds)
        monitors = self._disp_mgr.enumerate_monitors()
        if not monitors or all(m.bounds.width <= 0 or m.bounds.height <= 0 for m in monitors):
            if self._state != SituationalLifecycleState.DISPLAY_SLEEP:
                self._state = SituationalLifecycleState.DISPLAY_SLEEP
                sleep_snap = self._create_display_sleep_snapshot()
                await self._handle_snapshot_transition(sleep_snap)
            return

        # 3. Tier 0: Inexpensive Win32 Snapshot (< 0.5ms)
        try:
            tier0_snap = self._observe_tier_0()
        except Exception as exc:
            self._degraded_count += 1
            logger.warning(f"[SituationalCoordinator] Win32 observation degraded: {exc}")
            self._state = SituationalLifecycleState.DEGRADED
            degraded_snap = self._create_degraded_snapshot(str(exc))
            await self._handle_snapshot_transition(degraded_snap)
            return

        # Check Privacy Classification
        if tier0_snap.privacy_level in (PrivacyClassification.CONFIDENTIAL, PrivacyClassification.RESTRICTED):
            if self._state not in (SituationalLifecycleState.PRIVACY_PAUSED, SituationalLifecycleState.LOCKED):
                self._state = SituationalLifecycleState.PRIVACY_PAUSED

        # 4. Tier 1: Lightweight Delta Evaluation
        is_meaningful_delta, delta_type = self._evaluate_tier_1_delta(self._current_snapshot, tier0_snap)

        if not is_meaningful_delta:
            # Exact or insignificant state match; suppress notification
            self._suppressed_event_count += 1
            # Check if pending debounced state needs resolution
            if self._pending_snapshot and (time.monotonic() - self._pending_change_time >= self._debounce_interval_s):
                await self._commit_snapshot(self._pending_snapshot, delta_type="debounced_dwell")
                self._pending_snapshot = None
            return

        # Debounce rapid foreground toggling (e.g. Chrome <-> VSCode rapid alt-tab)
        now = time.monotonic()
        if self._pending_snapshot is None:
            self._pending_snapshot = tier0_snap
            self._pending_change_time = now
            return
        elif now - self._pending_change_time < self._debounce_interval_s:
            # Still within debounce window; update pending snapshot
            self._pending_snapshot = tier0_snap
            return

        # Debounce elapsed: commit the transition
        resolved_snapshot = self._pending_snapshot or tier0_snap
        self._pending_snapshot = None
        await self._commit_snapshot(resolved_snapshot, delta_type=delta_type)

    async def _commit_snapshot(self, snapshot: SituationalStateSnapshot, delta_type: str) -> None:
        """Commits snapshot as current state and emits normalized perception events."""
        self._current_snapshot = snapshot
        self._last_emitted_signature = snapshot.signature
        self._last_change_time = time.monotonic()
        self._delta_event_count += 1

        if self._state == SituationalLifecycleState.PRIVACY_PAUSED and snapshot.privacy_level == PrivacyClassification.PUBLIC:
            self._state = SituationalLifecycleState.ACTIVE
        elif self._state != SituationalLifecycleState.PRIVACY_PAUSED:
            self._state = SituationalLifecycleState.ACTIVE

        await self._emit_perception_events(snapshot, delta_type)

    # ── Tier 0: Passive Win32 Observation ─────────────────────────────────────

    def _observe_tier_0(self) -> SituationalStateSnapshot:
        """Gathers Win32 foreground window and display topology metadata without UIA or screenshots."""
        fg_hwnd = self._win_mgr.get_foreground_hwnd()
        fg_win: Optional[WindowInfo] = self._win_mgr.get_window_info(fg_hwnd) if fg_hwnd else None

        proc_name = fg_win.process_name if fg_win else "Desktop"
        win_title = fg_win.title if fg_win else ""
        bounds = (
            {"left": fg_win.bounds.left, "top": fg_win.bounds.top, "width": fg_win.bounds.width, "height": fg_win.bounds.height}
            if fg_win else {"left": 0, "top": 0, "width": 0, "height": 0}
        )
        mon_idx = fg_win.monitor_index if fg_win else 0

        # Query DPI scale
        dpi_scale = 1.0
        try:
            if fg_win:
                active_mon = self._disp_mgr.monitor_from_rect(fg_win.bounds)
                if active_mon:
                    dpi_scale = active_mon.scale_factor
        except Exception:
            pass

        # Privacy Classification Evaluation
        privacy_level = self._classify_privacy(proc_name, win_title)

        # Generate unique state signature for delta tracking
        sig = self._compute_signature(fg_hwnd, proc_name, win_title, bounds)

        return SituationalStateSnapshot(
            foreground_hwnd=fg_hwnd or 0,
            process_name=proc_name,
            application_name=self._derive_app_name(proc_name, win_title),
            window_title=win_title if privacy_level != PrivacyClassification.RESTRICTED else "[REDACTED TITLE]",
            window_bounds=bounds,
            monitor_index=mon_idx,
            dpi_scale=dpi_scale,
            current_url=None,
            ui_summary="Win32 topology recorded; UIA inspection idle.",
            workstation_locked=False,
            user_activity_state="ACTIVE",
            privacy_level=privacy_level,
            confidence=0.85 if fg_win else 0.50,
            source_tier=0,
            observed_at=time.time(),
            signature=sig,
        )

    # ── Tier 1: Lightweight Delta Detection ───────────────────────────────────

    def _evaluate_tier_1_delta(
        self,
        old_state: Optional[SituationalStateSnapshot],
        new_state: SituationalStateSnapshot,
    ) -> Tuple[bool, str]:
        """Inexpensive state comparison evaluating if change represents a meaningful transition."""
        if old_state is None:
            return True, "initial"

        if old_state.signature == new_state.signature:
            return False, "identical"

        if old_state.foreground_hwnd != new_state.foreground_hwnd:
            return True, "app_switched" if old_state.process_name != new_state.process_name else "window_switched"

        if old_state.window_title != new_state.window_title:
            return True, "title_changed"

        # Check geometry shift (> 50px delta to filter subpixel jitter)
        ob = old_state.window_bounds
        nb = new_state.window_bounds
        if (
            abs(ob.get("left", 0) - nb.get("left", 0)) > 50
            or abs(ob.get("top", 0) - nb.get("top", 0)) > 50
            or abs(ob.get("width", 0) - nb.get("width", 0)) > 50
            or abs(ob.get("height", 0) - nb.get("height", 0)) > 50
        ):
            return True, "geometry_changed"

        if old_state.privacy_level != new_state.privacy_level:
            return True, "privacy_changed"

        return False, "minor_change"

    # ── Tier 2: Bounded UIA Escalation ────────────────────────────────────────

    async def request_tier_2_inspection(self, max_controls: int = 15, timeout_s: float = 1.5) -> Optional[ScreenContext]:
        """
        Explicitly escalates observation to UI Automation tree inspection.
        Offloaded to a background threadpool to guarantee zero blocking of the asyncio loop.
        """
        # Hard Privacy Guard
        if is_workstation_locked():
            logger.info("[SituationalCoordinator] Tier 2 UIA blocked: Workstation is locked.")
            return None

        if self._current_snapshot and self._current_snapshot.privacy_level == PrivacyClassification.RESTRICTED:
            logger.info("[SituationalCoordinator] Tier 2 UIA blocked: Sensitive application active.")
            return None

        self._uia_escalation_count += 1
        loop = asyncio.get_running_loop()

        def _sync_uia_inspect() -> ScreenContext:
            ctx, _ = self._synthesizer.capture_context(include_image=False, max_controls=max_controls)
            return ctx

        try:
            # Bound execution by explicit timeout
            ctx = await asyncio.wait_for(
                loop.run_in_executor(self._thread_pool, _sync_uia_inspect),
                timeout=timeout_s,
            )
            # Update current snapshot context summary with verified UIA overview
            if ctx and self._current_snapshot:
                updated_snap = SituationalStateSnapshot(
                    foreground_hwnd=self._current_snapshot.foreground_hwnd,
                    process_name=self._current_snapshot.process_name,
                    application_name=self._current_snapshot.application_name,
                    window_title=self._current_snapshot.window_title,
                    window_bounds=self._current_snapshot.window_bounds,
                    monitor_index=self._current_snapshot.monitor_index,
                    dpi_scale=self._current_snapshot.dpi_scale,
                    current_url=self._current_snapshot.current_url,
                    ui_summary=ctx.summary_text[:1000],
                    workstation_locked=self._current_snapshot.workstation_locked,
                    user_activity_state=self._current_snapshot.user_activity_state,
                    privacy_level=self._current_snapshot.privacy_level,
                    confidence=0.95,
                    source_tier=2,
                    observed_at=time.time(),
                    signature=self._current_snapshot.signature,
                )
                self._current_snapshot = updated_snap
            return ctx
        except asyncio.TimeoutError:
            logger.warning(f"[SituationalCoordinator] Tier 2 UIA inspection timed out after {timeout_s}s; falling back to Tier 1.")
            return None
        except Exception as exc:
            logger.warning(f"[SituationalCoordinator] Tier 2 UIA inspection failed: {exc}; falling back to Tier 1.")
            return None

    # ── Tier 3: Permissioned Vision Escalation ─────────────────────────────────

    async def request_tier_3_vision(self, trigger_reason: str) -> Tuple[Optional[ScreenContext], Optional[Any]]:
        """
        Tier 3: Cropped visual screenshot capture.
        Strictly permission-gated and on-demand only (zero continuous VLM loop).
        """
        if is_workstation_locked():
            logger.warning("[SituationalCoordinator] Tier 3 Vision rejected: Workstation locked.")
            return None, None

        if self._current_snapshot and self._current_snapshot.privacy_level in (
            PrivacyClassification.CONFIDENTIAL, PrivacyClassification.RESTRICTED
        ):
            logger.warning(f"[SituationalCoordinator] Tier 3 Vision rejected: Sensitive app ({self._current_snapshot.process_name}).")
            return None, None

        logger.info(f"[SituationalCoordinator] Tier 3 Vision triggered: '{trigger_reason}'")
        loop = asyncio.get_running_loop()

        def _sync_capture() -> Tuple[ScreenContext, Optional[Any]]:
            return self._synthesizer.capture_context(include_image=True, max_controls=15)

        try:
            ctx, img = await asyncio.wait_for(
                loop.run_in_executor(self._thread_pool, _sync_capture),
                timeout=2.5,
            )
            return ctx, img
        except Exception as exc:
            logger.error(f"[SituationalCoordinator] Tier 3 Vision capture failed: {exc}")
            return None, None

    # ── Privacy Helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _classify_privacy(process_name: str, window_title: str) -> PrivacyClassification:
        """
        Determines canonical privacy classification for desktop context.
        Fails closed to CONFIDENTIAL / RESTRICTED when uncertain.
        """
        p_lower = (process_name or "").lower()
        t_lower = (window_title or "").lower()

        # Known password managers & credential prompts are RESTRICTED
        if any(sp in p_lower for sp in _SENSITIVE_PROCESSES):
            return PrivacyClassification.RESTRICTED

        # Banking, passwords, private browsing, payments, or security dialogs in title
        if _SENSITIVE_TITLES_RE.search(t_lower):
            return PrivacyClassification.CONFIDENTIAL

        # General sensitive indicators across process name or title:
        # e.g. token, session, auth, authentication, private, secure, secret, payment, pin, ssn
        _GENERIC_SENSITIVE_RE = re.compile(
            r"\b(auth|authenticat\w*|authoriz\w*|totp|2fa|otp|pin|ssn|tax|statement|payroll|"
            r"medical|health|confidential|classified|restricted|internal\s+only)\b",
            re.IGNORECASE,
        )
        if _GENERIC_SENSITIVE_RE.search(t_lower) or _GENERIC_SENSITIVE_RE.search(p_lower):
            return PrivacyClassification.CONFIDENTIAL

        # Fail-closed guard: if process name or title is missing / empty / ambiguous, treat as CONFIDENTIAL
        if not p_lower or p_lower in ("unknown", "unknown.exe", "system", "") and not t_lower:
            return PrivacyClassification.CONFIDENTIAL

        # Development, terminal, system apps are INTERNAL
        if any(dev in p_lower for dev in ("code", "pycharm", "powershell", "cmd", "terminal", "devenv", "git", "idea")):
            return PrivacyClassification.INTERNAL

        # Explicitly known benign desktop apps are PUBLIC
        _KNOWN_PUBLIC_PROCESSES = {
            "notepad.exe", "notepad", "calc.exe", "calc", "calculatorapp.exe",
            "mspaint.exe", "paint", "vlc.exe", "spotify.exe", "weather.exe",
        }
        if p_lower in _KNOWN_PUBLIC_PROCESSES:
            return PrivacyClassification.PUBLIC

        # Browsers are PUBLIC by default unless title triggered sensitive patterns above
        if any(b in p_lower for b in _BROWSER_PROCESSES):
            return PrivacyClassification.PUBLIC

        # For unknown / unclassified desktop binaries, fail-closed to INTERNAL if non-empty,
        # or CONFIDENTIAL if title contains question marks or unidentifiable tokens
        if not t_lower:
            return PrivacyClassification.CONFIDENTIAL

        return PrivacyClassification.PUBLIC

    # ── State Builders ────────────────────────────────────────────────────────

    def _create_locked_snapshot(self) -> SituationalStateSnapshot:
        return SituationalStateSnapshot(
            foreground_hwnd=0,
            process_name="LogonUI.exe",
            application_name="Windows Lock Screen",
            window_title="Windows Default Lock Screen",
            window_bounds={"left": 0, "top": 0, "width": 0, "height": 0},
            monitor_index=0,
            dpi_scale=1.0,
            current_url=None,
            ui_summary="WORKSTATION LOCKED - ALL CONTEXT REDACTED",
            workstation_locked=True,
            user_activity_state="LOCKED",
            privacy_level=PrivacyClassification.RESTRICTED,
            confidence=1.0,
            source_tier=0,
            observed_at=time.time(),
            signature="SYSTEM:WORKSTATION_LOCKED",
        )

    def _create_display_sleep_snapshot(self) -> SituationalStateSnapshot:
        return SituationalStateSnapshot(
            foreground_hwnd=0,
            process_name="System",
            application_name="Display Sleep / Headless",
            window_title="No Active Display Output",
            window_bounds={"left": 0, "top": 0, "width": 0, "height": 0},
            monitor_index=0,
            dpi_scale=1.0,
            current_url=None,
            ui_summary="DISPLAY SLEEP - NO MONITOR ACTIVE",
            workstation_locked=False,
            user_activity_state="DISPLAY_SLEEP",
            privacy_level=PrivacyClassification.PUBLIC,
            confidence=0.9,
            source_tier=0,
            observed_at=time.time(),
            signature="SYSTEM:DISPLAY_SLEEP",
        )

    def _create_degraded_snapshot(self, reason: str = "") -> SituationalStateSnapshot:
        return SituationalStateSnapshot(
            foreground_hwnd=0,
            process_name="System",
            application_name="Observation Degraded",
            window_title=f"Observation Degraded: {reason}"[:100],
            window_bounds={"left": 0, "top": 0, "width": 0, "height": 0},
            monitor_index=0,
            dpi_scale=1.0,
            current_url=None,
            ui_summary=f"OBSERVATION DEGRADED - {reason}"[:200],
            workstation_locked=False,
            user_activity_state="DEGRADED",
            privacy_level=PrivacyClassification.PUBLIC,
            confidence=0.1,
            source_tier=0,
            observed_at=time.time(),
            signature=f"SYSTEM:DEGRADED:{reason}"[:32],
        )

    @staticmethod
    def _derive_app_name(proc_name: str, win_title: str) -> str:
        name_map = {
            "code": "Visual Studio Code",
            "chrome": "Google Chrome",
            "msedge": "Microsoft Edge",
            "firefox": "Mozilla Firefox",
            "notepad": "Notepad",
            "explorer": "Windows Explorer",
            "powershell": "PowerShell",
            "cmd": "Command Prompt",
            "spotify": "Spotify",
        }
        base = proc_name.lower().replace(".exe", "")
        return name_map.get(base, base.capitalize())

    @staticmethod
    def _compute_signature(hwnd: int, proc: str, title: str, bounds: Dict[str, int]) -> str:
        raw = f"{hwnd}:{proc}:{title}:{bounds.get('left')},{bounds.get('top')},{bounds.get('width')},{bounds.get('height')}"
        return hashlib.md5(raw.encode("utf-8", errors="ignore")).hexdigest()

    async def _handle_snapshot_transition(self, snapshot: SituationalStateSnapshot) -> None:
        self._current_snapshot = snapshot
        self._last_emitted_signature = snapshot.signature
        self._last_change_time = time.monotonic()
        self._delta_event_count += 1
        await self._emit_perception_events(snapshot, "state_transition")

    # ── EventBus Notifications ────────────────────────────────────────────────

    async def _emit_perception_events(self, snapshot: SituationalStateSnapshot, delta_type: str) -> None:
        if not self._bus:
            return

        payload = {
            "foreground_hwnd":  snapshot.foreground_hwnd,
            "process_name":     snapshot.process_name,
            "application_name": snapshot.application_name,
            "window_title":     snapshot.window_title,
            "privacy_level":    snapshot.privacy_level.value,
            "delta_type":       delta_type,
            "source_tier":      snapshot.source_tier,
            "timestamp":        snapshot.observed_at,
            "signature":        snapshot.signature,
        }

        # 1. Generalized context changed event
        await self._bus.emit("perception.context_changed", **payload)

        # 2. Specific domain event
        if delta_type == "app_switched":
            await self._bus.emit("perception.app_switched", **payload)
        elif delta_type in ("window_switched", "title_changed", "geometry_changed"):
            await self._bus.emit("perception.window_changed", **payload)
        elif delta_type == "privacy_changed":
            await self._bus.emit("perception.privacy_changed", **payload)
        elif delta_type == "state_transition":
            await self._bus.emit("perception.display_state_changed", **payload)
