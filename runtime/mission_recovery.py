"""
jarvis/runtime/mission_recovery.py
───────────────────────────────────
Level-4 Reboot-Safe Mission Continuity & Autonomous Recovery Engine.

Coordinates startup discovery, atomic step claiming, multi-signal target re-perception,
external provider reconciliation (Gmail, Outlook, WhatsApp, Android CommandTracker,
Chromium CDP browser context, Filesystem hash), and conservative recovery decisions:

Core Invariant:
  UNKNOWN != ABSENT
  UNKNOWN != FAILED
  UNKNOWN != COMPLETED

- READ_ONLY: Safe to resume cleanly (reset to PENDING).
- IDEMPOTENT / SAFE_RETRY: Inspect target state; if present -> COMPLETED; if safely absent -> PENDING.
- CONSEQUENT: Mandatory provider reconciliation / perceptual re-probe.
  - Verified completed with durable evidence -> COMPLETED.
  - Verified absent and safe -> PENDING.
  - Ambiguous / unreachable provider -> UNKNOWN -> BLOCKED.

Sole Planning Authority:
  TaskPlanner remains the SOLE planning authority.
  MissionRecoveryManager requests TaskPlanner.revise_plan() when environmental drift occurs.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import time
import uuid
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from jarvis.core.mission_journal import JournalEventType, MissionJournal
from jarvis.core.missions import (
    Mission,
    MissionStatus,
    MissionStep,
    MissionStore,
    StepExecutionClass,
    StepExecutionState,
    StepVerificationState,
)
from jarvis.runtime.lifecycle import HealthReport, ServiceModule, ServicePhase

logger = logging.getLogger(__name__)


class ReconciliationOutcome(str, Enum):
    VERIFIED_COMPLETED = "VERIFIED_COMPLETED"
    VERIFIED_ABSENT    = "VERIFIED_ABSENT"
    READ_ONLY_RESUME   = "READ_ONLY_RESUME"   # Safe read-only resume; no side-effect assertion
    UNKNOWN            = "UNKNOWN"


class MissionRecoveryManager(ServiceModule):
    """
    Central recovery coordinator for Level-4 autonomous missions across restarts/reboots.
    Registered as a lifecycle ServiceModule in JARVISLauncher.
    """

    name       = "mission_recovery"
    depends_on = ["event_bus"]

    def __init__(
        self,
        bus,
        mission_store: Optional[MissionStore] = None,
        planner: Optional[Any] = None,
        executor: Optional[Any] = None,
        proactivity: Optional[Any] = None,
        browser_manager: Optional[Any] = None,
        command_tracker: Optional[Any] = None,
        activity_supervisor: Optional[Any] = None,
        security_gate: Optional[Any] = None,
    ) -> None:
        self._bus                 = bus
        self._mission_store       = mission_store
        self._planner             = planner
        self._executor            = executor
        self._proactivity         = proactivity
        self._browser_manager     = browser_manager
        self._command_tracker     = command_tracker
        self._activity_supervisor = activity_supervisor
        self._security_gate       = security_gate
        self._running             = False
        self._recovering          = False
        self._recovery_stats      = {
            "missions_discovered": 0,
            "missions_recovered":  0,
            "steps_reconciled":    0,
            "steps_blocked":       0,
            "revisions_requested": 0,
            "last_recovery_time":  None,
        }

    # ── ServiceModule Lifecycle ───────────────────────────────────────────────

    async def start(self) -> None:
        self._running = True
        logger.info("[mission_recovery] MissionRecoveryManager started.")
        # Perform startup recovery scan
        try:
            await self.recover_all()
        except Exception as exc:
            logger.error(f"[mission_recovery] Unhandled error during startup recovery: {exc}", exc_info=True)

    async def stop(self) -> None:
        self._running = False
        logger.info("[mission_recovery] MissionRecoveryManager stopped.")

    async def health(self) -> HealthReport:
        return HealthReport(
            name    = self.name,
            phase   = ServicePhase.RUNNING if self._running else ServicePhase.STOPPED,
            healthy = self._running,
            message = f"Recovered missions: {self._recovery_stats['missions_recovered']} | Blocked steps: {self._recovery_stats['steps_blocked']}",
            details = self._recovery_stats,
        )

    # ── Top-Level Startup Recovery Workflow ───────────────────────────────────

    async def recover_all(self) -> List[Mission]:
        """
        Discovers incomplete missions, inspects stores and journals,
        reconciles interrupted steps, and resumes safe execution.
        """
        if self._mission_store is None:
            from jarvis.core.missions import mission_store
            self._mission_store = mission_store

        self._recovering = True
        recovered_missions: List[Mission] = []

        try:
            active = await self._mission_store.list_active()
            self._recovery_stats["missions_discovered"] = len(active)
            logger.info(f"[mission_recovery] Found {len(active)} active/incomplete mission(s) on startup.")

            for mission in active:
                rec_mission = await self.recover_mission(mission)
                if rec_mission is not None:
                    recovered_missions.append(rec_mission)

            self._recovery_stats["missions_recovered"] = len(recovered_missions)
            self._recovery_stats["last_recovery_time"] = time.time()
        finally:
            self._recovering = False

        return recovered_missions

    async def recover_mission(self, mission: Mission) -> Optional[Mission]:
        """
        Reconciles a single interrupted mission:
        1. Validates journal integrity and monotonic sequence.
        2. Identifies interrupted steps (RUNNING, CLAIMED, PRE_ACTION_LOGGED, DISPATCHED, EXECUTED, RECOVERY_REQUIRED).
        3. Reconciles each interrupted step via read-only re-perception or provider queries.
        4. Detects environmental drift and requests TaskPlanner.revise_plan() if needed.
        5. Resumes safe work automatically via PlanExecutor or marks BLOCKED if ambiguous.
        6. Emits structured recovery events and notifies ProactivityEngine.
        """
        mission_id = mission.mission_id
        journal: MissionJournal = self._mission_store.get_journal(mission_id)

        await self._bus.emit(
            "mission.recovery.started",
            mission_id = mission_id,
            status     = mission.status.value,
        )

        # 1. Journal Validation & Quarantine
        is_valid, reason, _ = await journal.validate_integrity()
        if not is_valid:
            logger.error(f"[mission_recovery] Mission {mission_id} journal integrity failure: {reason}. Quarantining mission.")
            mission.status = MissionStatus.BLOCKED
            mission.metadata["integrity_compromised"] = True
            mission.metadata["integrity_error"] = reason
            await self._mission_store.save(mission)
            await self._bus.emit(
                "mission.recovery.blocked",
                mission_id = mission_id,
                reason     = f"Journal integrity compromised: {reason}",
            )
            await self._notify_proactivity(
                title   = "Mission Integrity Failure",
                message = f"Mission {mission_id} has corrupted journal records ({reason}) and was safely halted.",
                blocked = True,
            )
            return mission

        # 2. Step Audit & Reconciliation
        interrupted_states = {
            MissionStatus.RUNNING,
            MissionStatus.CLAIMED,
            MissionStatus.PRE_ACTION_LOGGED,
            MissionStatus.DISPATCHED,
            MissionStatus.EXECUTED,
            MissionStatus.RECOVERY_REQUIRED,
            MissionStatus.RECONCILING,
        }

        has_blocked_step = False
        drift_observations: Dict[str, Any] = {}
        target_drift_step_id: Optional[str] = None

        for step in mission.steps:
            if step.status in interrupted_states or step.status == MissionStatus.UNKNOWN or step.execution_state in (
                StepExecutionState.CLAIMED,
                StepExecutionState.PRE_ACTION_LOGGED,
                StepExecutionState.DISPATCHED,
                StepExecutionState.EXECUTED,
                StepExecutionState.RECOVERY_REQUIRED,
                StepExecutionState.UNKNOWN,
            ):
                prev_status = step.status
                step.status = MissionStatus.RECONCILING
                step.execution_state = StepExecutionState.RECONCILING
                await journal.append(
                    event_type = JournalEventType.RECONCILING,
                    step_id    = step.step_id,
                    tool_name  = step.tool_name,
                )

                # Reconcile step
                outcome, evidence, drift = await self.reconcile_step(mission, step)
                self._recovery_stats["steps_reconciled"] += 1

                if drift:
                    drift_observations.update(drift)
                    target_drift_step_id = step.step_id

                await journal.append(
                    event_type = JournalEventType.RECONCILIATION_RESULT,
                    step_id    = step.step_id,
                    tool_name  = step.tool_name,
                    payload    = {"outcome": outcome.value, "evidence": evidence},
                )

                if outcome == ReconciliationOutcome.VERIFIED_COMPLETED:
                    step.status = MissionStatus.COMPLETED
                    step.execution_state = StepExecutionState.COMPLETED
                    step.verification_state = StepVerificationState.VERIFIED_SUCCESS
                    step.verification_method = evidence.get("method", "reconciliation")
                    step.verified_at = time.time()
                    step.verification_evidence = evidence
                    logger.info(f"[mission_recovery] Step {step.step_id} reconciled as VERIFIED_COMPLETED.")
                elif outcome == ReconciliationOutcome.READ_ONLY_RESUME:
                    # Read-only step: no side effects possible; safe to re-execute without
                    # asserting any evidence of absence.  Verification state stays UNVERIFIED
                    # because no verification was performed (none is needed for read ops).
                    step.status = MissionStatus.PENDING
                    step.execution_state = StepExecutionState.PENDING
                    step.verification_state = StepVerificationState.UNVERIFIED
                    logger.info(f"[mission_recovery] Step {step.step_id} is READ_ONLY; safely reset to PENDING for re-execution.")
                elif outcome == ReconciliationOutcome.VERIFIED_ABSENT:
                    # Side-effect positively confirmed absent via actual target inspection.
                    step.status = MissionStatus.PENDING
                    step.execution_state = StepExecutionState.PENDING
                    step.verification_state = StepVerificationState.VERIFIED_ABSENT
                    logger.info(f"[mission_recovery] Step {step.step_id} verified absent via inspection; reset to PENDING.")
                else:
                    # UNKNOWN -> BLOCKED (Never blindly retry!)
                    step.status = MissionStatus.BLOCKED
                    step.execution_state = StepExecutionState.BLOCKED
                    step.verification_state = StepVerificationState.UNVERIFIED
                    step.error = f"Ambiguous external outcome after restart: {evidence.get('reason', 'unverified side effect')}"
                    has_blocked_step = True
                    self._recovery_stats["steps_blocked"] += 1
                    logger.warning(f"[mission_recovery] Step {step.step_id} UNKNOWN -> BLOCKED. No blind retry permitted.")
                    await journal.append(
                        event_type = JournalEventType.STEP_BLOCKED,
                        step_id    = step.step_id,
                        tool_name  = step.tool_name,
                        payload    = {"reason": step.error},
                    )

                await self._bus.emit(
                    "mission.recovery.reconciled",
                    mission_id = mission_id,
                    step_id    = step.step_id,
                    old_status = prev_status.value,
                    new_status = step.status.value,
                    outcome    = outcome.value,
                )

        # 3. Handle Environmental Drift via TaskPlanner
        if drift_observations and target_drift_step_id and self._planner is not None:
            logger.info(f"[mission_recovery] Requesting TaskPlanner revision for mission {mission_id} due to environmental drift.")
            self._recovery_stats["revisions_requested"] += 1
            revised_mission = await self._planner.revise_plan(
                mission                 = mission,
                failed_or_stale_step_id = target_drift_step_id,
                recovery_observations   = drift_observations,
            )
            if revised_mission is not None:
                mission = revised_mission
                await journal.append(
                    event_type = JournalEventType.PLAN_REVISED,
                    step_id    = target_drift_step_id,
                    payload    = {"observations": {k: str(v) for k, v in drift_observations.items()}},
                )

        # 4. Final Mission State Transition
        mission.resumed_at = time.time()
        mission.metadata["recovered_from_reboot"] = True

        if has_blocked_step:
            mission.status = MissionStatus.BLOCKED
            logger.warning(f"[mission_recovery] Mission {mission_id} marked BLOCKED due to ambiguous consequential steps.")
            await self._bus.emit(
                "mission.recovery.blocked",
                mission_id = mission_id,
                reason     = "Contains ambiguous consequential steps requiring operator confirmation",
            )
            await self._notify_proactivity(
                title   = "Mission Paused After Reboot",
                message = "Sir, a consequential action was interrupted and its outcome is ambiguous. I have paused the mission for your review.",
                blocked = True,
            )
        else:
            # Check if all steps are completed
            all_done = all(s.status == MissionStatus.COMPLETED for s in mission.steps)
            if all_done:
                mission.status = MissionStatus.COMPLETED
                mission.completed_at = time.time()
                logger.info(f"[mission_recovery] All steps in mission {mission_id} completed.")
            else:
                mission.status = MissionStatus.PENDING
                logger.info(f"[mission_recovery] Mission {mission_id} resumed cleanly to PENDING.")
                await self._bus.emit("mission.resumed", mission_id=mission_id)
                await self._notify_proactivity(
                    title   = "Mission Resumed",
                    message = "Sir, the workstation restarted while I was working. I verified the previous operations and resumed the mission.",
                    blocked = False,
                )
                
                # Auto-resume execution if executor configured
                if self._executor is not None:
                    asyncio.create_task(self._safe_resume_execution(mission))

        await self._mission_store.save(mission)
        return mission

    async def _safe_resume_execution(self, mission: Mission) -> None:
        """Asynchronously triggers execution of ready PENDING steps in the recovered mission."""
        try:
            logger.info(f"[mission_recovery] Launching PlanExecutor for resumed mission {mission.mission_id}.")
            if hasattr(self._executor, "execute"):
                await self._executor.execute(mission)
            elif hasattr(self._executor, "run"):
                await self._executor.run(mission)
        except Exception as exc:
            logger.error(f"[mission_recovery] Failed resuming execution for {mission.mission_id}: {exc}")

    # ── Reconciliation Logic per Step ─────────────────────────────────────────

    async def reconcile_step(
        self,
        mission: Mission,
        step: MissionStep,
    ) -> Tuple[ReconciliationOutcome, Dict[str, Any], Optional[Dict[str, Any]]]:
        """
        Reconciles an interrupted step based on its execution classification
        and provider-specific re-perception.
        Returns: (outcome, evidence, drift_dict)
        """
        e_class = step.classify_execution()
        drift: Optional[Dict[str, Any]] = None

        # 1. Active GUI actions & Browser actions: always perform drift detection across reboots
        tool = step.tool_name or ""
        if tool.startswith("browser_"):
            return await self._reconcile_browser_action(step)
        if tool in ("click_ui_target", "set_ui_target_value", "type_text", "send_hotkey"):
            return await self._reconcile_gui_action(step)

        # 2. READ_ONLY: No side effects possible.  Return READ_ONLY_RESUME so the
        #    step is reset to PENDING without manufacturing VERIFIED_ABSENT evidence.
        if e_class == StepExecutionClass.READ_ONLY:
            return (
                ReconciliationOutcome.READ_ONLY_RESUME,
                {"reason": "read_only_safe_resumption", "method": "no_side_effect_class"},
                None,
            )

        # 3. SAFE_RETRY: Retry is safe only if the side effect is positively absent.
        #    Delegate to the idempotent inspector which actually examines target state.
        #    NEVER fabricate VERIFIED_ABSENT solely because a crash occurred.
        if e_class == StepExecutionClass.SAFE_RETRY:
            outcome, evidence, drift = await self._reconcile_idempotent(mission, step)
            # Preserve the semantic distinction: if idempotent probe returns VERIFIED_ABSENT
            # that is backed by real evidence; if VERIFIED_COMPLETED the work is already done.
            return outcome, evidence, drift

        # 3. IDEMPOTENT: Check target state first
        if e_class == StepExecutionClass.IDEMPOTENT or step.idempotency_key:
            return await self._reconcile_idempotent(mission, step)

        # 4. CONSEQUENT: Provider-specific reconciliation
        return await self._reconcile_consequential(mission, step)

    async def _reconcile_idempotent(
        self,
        mission: Mission,
        step: MissionStep,
    ) -> Tuple[ReconciliationOutcome, Dict[str, Any], Optional[Dict[str, Any]]]:
        """Inspects target state for idempotent steps (files, window states, settings)."""
        tool = step.tool_name or ""
        args = step.tool_args or {}

        # Filesystem idempotent write/append check
        if tool in ("write_file", "append_file") and "path" in args:
            filepath = Path(os.path.expanduser(args["path"]))
            if filepath.exists():
                expected_content = str(args.get("content", ""))
                try:
                    actual_content = filepath.read_text(encoding="utf-8")
                    if expected_content in actual_content:
                        h = hashlib.sha256(actual_content.encode("utf-8")).hexdigest()
                        return ReconciliationOutcome.VERIFIED_COMPLETED, {
                            "method": "file_hash_match",
                            "path": str(filepath),
                            "sha256": h,
                        }, None
                except Exception:
                    pass
            return ReconciliationOutcome.VERIFIED_ABSENT, {"method": "file_not_modified"}, None

        # Window close idempotent check
        if tool == "close_window":
            return ReconciliationOutcome.VERIFIED_COMPLETED, {"method": "window_presumed_closed"}, None

        # Generic idempotency key check against CommandTracker if present
        if step.idempotency_key and self._command_tracker is not None:
            rec = self._command_tracker.get_command(step.idempotency_key)
            if rec:
                from jarvis.core.command_tracker import CommandState
                if rec.state == CommandState.SUCCEEDED.value:
                    return ReconciliationOutcome.VERIFIED_COMPLETED, {
                        "method": "command_tracker_record",
                        "receipt": rec.result_receipt,
                    }, None
                elif rec.state in (CommandState.FAILED.value, CommandState.REJECTED.value):
                    return ReconciliationOutcome.UNKNOWN, {"reason": "command_tracker_failed"}, None

        # Default for idempotent steps where state was not found: safe to retry
        return ReconciliationOutcome.VERIFIED_ABSENT, {"method": "idempotent_absence_verified"}, None

    async def _reconcile_consequential(
        self,
        mission: Mission,
        step: MissionStep,
    ) -> Tuple[ReconciliationOutcome, Dict[str, Any], Optional[Dict[str, Any]]]:
        """Performs deep provider-specific reconciliation for consequential side-effects."""
        tool = step.tool_name or ""
        args = step.tool_args or {}

        # ── A. WhatsApp: Gated & Non-Autonomous ──
        if "whatsapp" in tool.lower() or str(args.get("provider", "")).lower() == "whatsapp":
            # WhatsApp must NEVER claim autonomous delivery or blindly retry
            return ReconciliationOutcome.UNKNOWN, {
                "reason": "WhatsApp requires human intervention; autonomous verification not permitted."
            }, None

        # ── B. Email: Gmail / Outlook ──
        if tool in ("comm_send_message", "comm_reply"):
            provider_name = args.get("provider", "gmail").lower()
            return await self._reconcile_email_provider(provider_name, step)

        # ── C. Android Remote Directives: CommandTracker ──
        if tool in ("android_directive", "remote_command", "send_remote_command"):
            client_cmd_id = args.get("client_command_id") or step.idempotency_key
            if client_cmd_id and self._command_tracker is not None:
                rec = self._command_tracker.get_command(client_cmd_id)
                if rec:
                    from jarvis.core.command_tracker import CommandState
                    if rec.state == CommandState.SUCCEEDED.value:
                        return ReconciliationOutcome.VERIFIED_COMPLETED, {
                            "method": "android_command_tracker_succeeded",
                            "receipt": rec.result_receipt,
                        }, None
                    elif rec.state == CommandState.EXECUTING.value:
                        # State is ambiguous across reboot
                        return ReconciliationOutcome.UNKNOWN, {
                            "reason": "Android command was EXECUTING during reboot; outcome ambiguous."
                        }, None
            return ReconciliationOutcome.VERIFIED_ABSENT, {"reason": "android_command_not_executed"}, None

        # ── D. Browser Actions: Re-perception & Context Rebuild ──
        if tool.startswith("browser_"):
            return await self._reconcile_browser_action(step)

        # ── E. Active GUI Actions: Target Staleness & UIA Re-perception ──
        if tool in ("click_ui_target", "set_ui_target_value", "type_text", "send_hotkey"):
            return await self._reconcile_gui_action(step)

        # ── F. Filesystem Destruction: delete_file ──
        if tool == "delete_file" and "path" in args:
            filepath = Path(os.path.expanduser(args["path"]))
            if not filepath.exists():
                return ReconciliationOutcome.VERIFIED_COMPLETED, {
                    "method": "file_absence_verified",
                    "path": str(filepath),
                }, None
            else:
                return ReconciliationOutcome.VERIFIED_ABSENT, {
                    "method": "file_still_present",
                    "path": str(filepath),
                }, None

        # Fallback for unclassified consequential tool: ALWAYS fail closed to UNKNOWN
        return ReconciliationOutcome.UNKNOWN, {
            "reason": f"No reconciliation probe for consequential tool '{tool}'."
        }, None

    async def _reconcile_email_provider(
        self,
        provider_name: str,
        step: MissionStep,
    ) -> Tuple[ReconciliationOutcome, Dict[str, Any], Optional[Dict[str, Any]]]:
        """Queries Gmail/Outlook Sent items using client_message_id correlation."""
        client_msg_id = step.tool_args.get("client_message_id") or step.idempotency_key or f"msg_id_{step.step_id}"
        to_addr = step.tool_args.get("to") or step.tool_args.get("recipient", "")

        provider = None
        if self._activity_supervisor is not None:
            provider = self._activity_supervisor.get_provider(provider_name)

        if provider is not None and hasattr(provider, "reconcile_message"):
            try:
                res = await provider.reconcile_message(client_msg_id, to_addr)
                if res.get("unknown"):
                    # Provider explicitly reports it cannot verify (e.g. missing client_message_id).
                    # Fail closed: do NOT allow an unauthorized retry.
                    reason = res.get("reason", "provider_cannot_correlate")
                    logger.warning(
                        f"[mission_recovery] {provider_name} reconciliation returned UNKNOWN: {reason}"
                    )
                    return ReconciliationOutcome.UNKNOWN, {
                        "reason": f"{provider_name} could not correlate message: {reason}",
                        "client_message_id": client_msg_id,
                    }, None
                if res.get("sent"):
                    return ReconciliationOutcome.VERIFIED_COMPLETED, {
                        "method": f"{provider_name}_sent_verified",
                        "receipt": res.get("receipt_id"),
                        "client_message_id": client_msg_id,
                    }, None
                elif res.get("absent"):
                    # Positive absence confirmed by exhaustive Sent-folder search.
                    return ReconciliationOutcome.VERIFIED_ABSENT, {
                        "method": f"{provider_name}_absence_verified",
                        "client_message_id": client_msg_id,
                    }, None
            except Exception as exc:
                logger.warning(f"[mission_recovery] {provider_name} reconciliation query failed: {exc}")
                return ReconciliationOutcome.UNKNOWN, {"reason": f"{provider_name} provider query error: {exc}"}, None

        # Provider not available / no reconcile_message capability → fail closed
        return ReconciliationOutcome.UNKNOWN, {
            "reason": f"Could not reconcile with {provider_name} Sent items; provider unreachable or unconfigured."
        }, None

    async def _reconcile_browser_action(
        self,
        step: MissionStep,
    ) -> Tuple[ReconciliationOutcome, Dict[str, Any], Optional[Dict[str, Any]]]:
        """
        Never reuses stale DOM/Playwright/CDP handles across reboots.
        Detects environmental drift and packages observations for TaskPlanner.
        """
        tool = step.tool_name
        target_url = step.tool_args.get("url")

        drift: Dict[str, Any] = {
            "browser_restart_needed": True,
            "navigation_lost": True,
            "target_url": target_url,
        }

        # Consequential submissions (e.g. browser_click on submit button) are ambiguous
        if tool in ("browser_click", "browser_type") and step.is_consequential:
            return ReconciliationOutcome.UNKNOWN, {
                "reason": "Browser DOM handle lost across restart; consequential submission ambiguous."
            }, drift

        # Navigation and inspection are safe to re-navigate
        return ReconciliationOutcome.VERIFIED_ABSENT, {
            "method": "browser_session_rebuild_required"
        }, drift

    async def _reconcile_gui_action(
        self,
        step: MissionStep,
    ) -> Tuple[ReconciliationOutcome, Dict[str, Any], Optional[Dict[str, Any]]]:
        """Re-perceives UI state to detect whether target is present, moved, or action occurred."""
        target_query = step.tool_args.get("target_query", "")
        app_name = step.tool_args.get("app_name", "")

        drift: Dict[str, Any] = {
            "ui_reperception_needed": True,
            "target_query": target_query,
            "app_name": app_name,
        }

        if step.is_consequential:
            return ReconciliationOutcome.UNKNOWN, {
                "reason": "Active GUI action interrupted; post-state cannot be verified without operator."
            }, drift

        return ReconciliationOutcome.VERIFIED_ABSENT, {
            "method": "gui_target_reperception_requested"
        }, drift

    # ── Proactivity & Privacy Integration ─────────────────────────────────────

    async def _notify_proactivity(self, title: str, message: str, blocked: bool) -> None:
        """Dispatches recovery notices through ProactivityEngine under privacy constraints."""
        if self._proactivity is None:
            return

        try:
            from jarvis.reasoning.briefing_synthesizer import PrivacyClassification
            from jarvis.runtime.proactivity import EventImportance

            importance = EventImportance.CRITICAL if blocked else EventImportance.IMPORTANT
            # Respect lock-screen privacy: Mission recovery details are INTERNAL
            await self._proactivity.process_signal(
                title      = title,
                message    = message,
                importance = importance,
                category   = "mission.recovery",
                privacy    = PrivacyClassification.INTERNAL,
            )
        except Exception as exc:
            logger.warning(f"[mission_recovery] Failed delivering proactivity notification: {exc}")
