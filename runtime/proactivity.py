"""
jarvis/runtime/proactivity.py
─────────────────────────────
ProactivityEngine — Context-aware, importance-filtered proactive intelligence.

Inputs:
  • System telemetry events (battery, RAM, disk, network, USB)
  • Activity & notification events (toasts, emails, messages)
  • Daily rhythm cadence & briefing triggers
  • Mission state transitions
  • Current user activity mode (NORMAL, CODING, GAMING, STUDYING, PRESENTATION, IDLE)

Importance Levels:
  • LOW       - Discard or log silently
  • NORMAL    - Deliver as subtle HUD feed item (no voice interruption)
  • IMPORTANT - Spoken aloud ONLY if not in quiet/meeting/presentation mode
  • CRITICAL  - Always alerts (both HUD and spoken) unless in full silent emergency lock

Interruption & Delivery Policy:
  • Subordinate delivery adapter logic answers: "Can this already-approved proactive event
    be delivered now, and through which surface?"
  • Strict Lock-Screen Privacy boundary: Hard spoken-output gate prevents TTS execution
    and redacts CONFIDENTIAL/RESTRICTED data while the workstation is locked.
  • Voice/Proactivity state synchronization: Syncs mute/sleep/speech-in-progress state
    with VoicePipeline to prevent speech overlap or unauthorized interruptions.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from enum import Enum
from typing import Any, Callable, Dict, List, Optional, Set

from jarvis.reasoning.briefing_synthesizer import (
    BriefingSynthesizer,
    BriefingType,
    PrivacyClassification,
    SituationalBriefing,
)
from jarvis.runtime.daily_rhythm import is_workstation_locked
from jarvis.runtime.lifecycle import HealthReport, ServiceModule, ServicePhase

logger = logging.getLogger(__name__)


# ── Enums ─────────────────────────────────────────────────────────────────────

class EventImportance(str, Enum):
    LOW       = "LOW"
    NORMAL    = "NORMAL"
    IMPORTANT = "IMPORTANT"
    CRITICAL  = "CRITICAL"


class UserActivityContext(str, Enum):
    NORMAL       = "NORMAL"
    CODING       = "CODING"
    GAMING       = "GAMING"
    STUDYING     = "STUDYING"
    PRESENTATION = "PRESENTATION"
    IDLE         = "IDLE"


class DeliveryChannel(str, Enum):
    HUD_ONLY     = "HUD_ONLY"
    HUD_AND_VOICE = "HUD_AND_VOICE"
    SILENT_DROP  = "SILENT_DROP"


# ── Subordinate Delivery Policy Adapter ───────────────────────────────────────

class DeliveryPolicyAdapter:
    """
    Subordinate policy adapter evaluating delivery feasibility and channel routing.
    Does NOT invent proactive events. Only answers:
    'Can this already-approved proactive event be delivered now, and through which surface?'
    """

    @staticmethod
    def evaluate_delivery(
        importance: EventImportance,
        context: UserActivityContext,
        quiet_mode: bool,
        is_locked: bool,
        privacy: PrivacyClassification = PrivacyClassification.INTERNAL,
        is_voice_muted: bool = False,
        is_voice_speaking: bool = False,
    ) -> DeliveryChannel:
        # 1. HARD PRIVACY GATE: If locked, no private content is ever spoken
        if is_locked and privacy in (PrivacyClassification.CONFIDENTIAL, PrivacyClassification.RESTRICTED):
            return DeliveryChannel.HUD_ONLY

        # If voice pipeline is muted or sleeping, voice cannot speak
        if is_voice_muted:
            return DeliveryChannel.HUD_ONLY

        # If TTS is currently speaking, do not overlap unless CRITICAL
        if is_voice_speaking and importance != EventImportance.CRITICAL:
            return DeliveryChannel.HUD_ONLY

        # 2. Quiet Mode: Never speak unless CRITICAL
        if quiet_mode and importance != EventImportance.CRITICAL:
            return DeliveryChannel.HUD_ONLY

        # 3. Presentation Mode: Zero spoken interruptions allowed
        if context == UserActivityContext.PRESENTATION:
            return DeliveryChannel.HUD_ONLY

        # 4. Gaming / Studying Modes: Only CRITICAL interruptions allowed
        if context in (UserActivityContext.GAMING, UserActivityContext.STUDYING):
            if importance == EventImportance.CRITICAL:
                return DeliveryChannel.HUD_AND_VOICE
            return DeliveryChannel.HUD_ONLY

        # 5. Low importance never speaks
        if importance == EventImportance.LOW:
            return DeliveryChannel.SILENT_DROP

        # 6. Normal importance: HUD only unless explicitly configured
        if importance == EventImportance.NORMAL:
            return DeliveryChannel.HUD_ONLY

        # 7. Important & Critical in Normal/Coding: HUD and Voice
        if importance in (EventImportance.IMPORTANT, EventImportance.CRITICAL):
            return DeliveryChannel.HUD_AND_VOICE

        return DeliveryChannel.HUD_ONLY


# ── Proactivity Engine ────────────────────────────────────────────────────────

class ProactivityEngine(ServiceModule):
    """
    Authoritative proactive-decision layer.
    Subscribes to EventBus events, filters noise according to user context
    and importance rating, and triggers HUD updates or spoken voice announcements.
    """

    name       = "proactivity_engine"
    depends_on = ["event_bus"]

    def __init__(
        self,
        bus,
        voice_pipeline = None,
        default_context: UserActivityContext = UserActivityContext.NORMAL,
        quiet_mode: bool = False,
        whisper_mode: bool = False,
        briefing_synthesizer: Optional[BriefingSynthesizer] = None,
    ) -> None:
        self._bus            = bus
        self._voice_pipeline = voice_pipeline
        self._context        = default_context
        self._quiet_mode     = quiet_mode
        self._whisper_mode   = whisper_mode
        self._running        = False

        self._synthesizer = briefing_synthesizer or BriefingSynthesizer()
        self._delivery_adapter = DeliveryPolicyAdapter()

        # Telemetry & intelligence caching for briefing synthesis
        self._latest_telemetry: Dict[str, Any] = {}
        self._latest_comms:     Dict[str, Any] = {}
        self._daily_rhythm_ref = None

        # History of generated proactive alerts for inspection / HUD
        self._alerts_history: List[Dict[str, Any]] = []
        self._active_briefing: Optional[SituationalBriefing] = None
        self._tts_lock = asyncio.Lock()

        # Phase 10.2.15: Idempotent mission event deduplication
        from pathlib import Path
        self._delivery_log_path = Path(os.environ.get("JARVIS_DATA_DIR", "data")) / "delivered_mission_events.json"
        self._delivered_mission_events: Set[str] = self._load_delivered_events()

    def set_user_context(self, context: UserActivityContext) -> None:
        old = self._context
        self._context = context
        logger.info(f"Proactivity context shifted: {old.value} -> {context.value}")
        self._bus.emit_sync("proactivity.context_changed", old=old.value, new=context.value)

    def set_quiet_mode(self, enabled: bool) -> None:
        self._quiet_mode = enabled
        logger.info(f"Proactivity quiet mode: {enabled}")
        self._bus.emit_sync("proactivity.quiet_mode_changed", enabled=enabled)

    def set_whisper_mode(self, enabled: bool) -> None:
        self._whisper_mode = enabled
        logger.info(f"Proactivity whisper mode: {enabled}")

    def attach_daily_rhythm(self, rhythm_manager) -> None:
        self._daily_rhythm_ref = rhythm_manager

    @property
    def current_context(self) -> UserActivityContext:
        return self._context

    @property
    def is_quiet_mode(self) -> bool:
        return self._quiet_mode

    @property
    def is_whisper_mode(self) -> bool:
        return self._whisper_mode

    @property
    def active_briefing(self) -> Optional[SituationalBriefing]:
        return self._active_briefing

    # ── ServiceModule Lifecycle ───────────────────────────────────────────────

    async def start(self) -> None:
        self._running = True
        self._subscribe_events()
        logger.info("ProactivityEngine started.")

    async def stop(self) -> None:
        self._running = False
        logger.info("ProactivityEngine stopped.")

    async def health(self) -> HealthReport:
        rhythm_status = self._daily_rhythm_ref.get_status() if self._daily_rhythm_ref else {}
        return HealthReport(
            name       = self.name,
            phase      = ServicePhase.RUNNING if self._running else ServicePhase.STOPPED,
            healthy    = self._running,
            message    = f"Context: {self._context.value} | Quiet: {self._quiet_mode} | Alerts: {len(self._alerts_history)}",
            details    = {
                "context":           self._context.value,
                "quiet_mode":        self._quiet_mode,
                "whisper_mode":      self._whisper_mode,
                "alerts_count":      len(self._alerts_history),
                "has_briefing":      self._active_briefing is not None,
                "is_locked":         is_workstation_locked(),
                "morning_delivered": rhythm_status.get("morning_delivered", False),
                "evening_delivered": rhythm_status.get("evening_delivered", False),
            }
        )

    # ── Event Subscriptions ───────────────────────────────────────────────────

    def _subscribe_events(self) -> None:
        # 1. System health alerts & caching
        @self._bus.on("system.metrics")
        async def _on_metrics(metrics: Dict[str, Any] = None, **_):
            if metrics:
                self._latest_telemetry = metrics

        @self._bus.on("system.battery.low")
        async def _on_batt_low(message: str = "", **_):
            await self.process_signal(
                title      = "Battery Critical",
                message    = message,
                importance = EventImportance.CRITICAL,
                category   = "hardware",
                privacy    = PrivacyClassification.PUBLIC,
            )

        @self._bus.on("system.ram.high")
        async def _on_ram_high(message: str = "", **_):
            await self.process_signal(
                title      = "High Memory Load",
                message    = message,
                importance = EventImportance.IMPORTANT,
                category   = "hardware",
                privacy    = PrivacyClassification.PUBLIC,
            )

        @self._bus.on("system.disk.low")
        async def _on_disk_low(message: str = "", **_):
            await self.process_signal(
                title      = "Low Disk Space",
                message    = message,
                importance = EventImportance.IMPORTANT,
                category   = "hardware",
                privacy    = PrivacyClassification.PUBLIC,
            )

        @self._bus.on("system.usb.connected")
        async def _on_usb_in(message: str = "", **_):
            await self.process_signal(
                title      = "External Device Connected",
                message    = message,
                importance = EventImportance.NORMAL,
                category   = "device",
                privacy    = PrivacyClassification.PUBLIC,
            )

        @self._bus.on("system.network.changed")
        async def _on_net(message: str = "", is_connected: bool = True, **_):
            imp = EventImportance.NORMAL if is_connected else EventImportance.IMPORTANT
            await self.process_signal(
                title      = "Network Status",
                message    = message,
                importance = imp,
                category   = "network",
                privacy    = PrivacyClassification.PUBLIC,
            )

        # 2. Activity events (toasts, emails, messages)
        @self._bus.on("activity.event")
        async def _on_activity(title: str = "", content: str = "", provider: str = "", **_):
            # Cache comms metadata
            if provider in ("gmail", "outlook", "whatsapp", "telegram", "discord"):
                self._latest_comms[f"{provider}_{int(time.time())}"] = {"title": title, "content": content}
            await self.process_signal(
                title      = title,
                message    = content,
                importance = EventImportance.NORMAL,
                category   = f"activity.{provider}",
                privacy    = PrivacyClassification.CONFIDENTIAL,
            )

        # 3. VoicePipeline synchronization hooks
        @self._bus.on("voice.muted")
        async def _on_voice_muted(**_):
            logger.info("ProactivityEngine noted VoicePipeline muted.")

        @self._bus.on("voice.unmuted")
        async def _on_voice_unmuted(**_):
            logger.info("ProactivityEngine noted VoicePipeline unmuted.")

        # 4. Context change event
        @self._bus.on("user.context")
        async def _on_context_change(context: str = "NORMAL", **_):
            try:
                self.set_user_context(UserActivityContext(context.upper()))
            except Exception:
                pass

        # 5. Phase 10.2.15: Background mission lifecycle events & deduplication
        @self._bus.on("mission.completed")
        async def _on_mission_completed(mission_id: str = "", objective: str = "", event_id: str = "", **_):
            e_id = event_id or f"{mission_id}:COMPLETED"
            if not self._record_delivered_event(e_id):
                logger.info(f"[ProactivityEngine] Suppressing duplicate delivery for mission event: {e_id}")
                return
            await self.process_signal(
                title      = "Mission Completed",
                message    = f"Sir, the task '{objective}' has completed successfully.",
                importance = EventImportance.IMPORTANT,
                category   = "mission",
                privacy    = PrivacyClassification.INTERNAL,
            )

        @self._bus.on("mission.failed")
        async def _on_mission_failed(mission_id: str = "", objective: str = "", error: str = "", event_id: str = "", **_):
            e_id = event_id or f"{mission_id}:FAILED"
            if not self._record_delivered_event(e_id):
                logger.info(f"[ProactivityEngine] Suppressing duplicate delivery for mission event: {e_id}")
                return
            err_text = f" ({error})" if error else ""
            await self.process_signal(
                title      = "Mission Failed",
                message    = f"Sir, the task '{objective}' failed to complete{err_text}.",
                importance = EventImportance.CRITICAL,
                category   = "mission",
                privacy    = PrivacyClassification.INTERNAL,
            )

        @self._bus.on("mission.blocked")
        async def _on_mission_blocked(mission_id: str = "", objective: str = "", error: str = "", event_id: str = "", **_):
            e_id = event_id or f"{mission_id}:BLOCKED"
            if not self._record_delivered_event(e_id):
                logger.info(f"[ProactivityEngine] Suppressing duplicate delivery for mission event: {e_id}")
                return
            await self.process_signal(
                title      = "Mission Blocked",
                message    = f"Sir, the task '{objective}' is blocked and awaiting authorization.",
                importance = EventImportance.CRITICAL,
                category   = "mission",
                privacy    = PrivacyClassification.INTERNAL,
            )

    def _load_delivered_events(self) -> Set[str]:
        """Loads delivered mission event IDs from disk for restart idempotency."""
        if not self._delivery_log_path.exists():
            return set()
        try:
            with open(self._delivery_log_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                return set(data) if isinstance(data, list) else set()
        except Exception as exc:
            logger.warning(f"[ProactivityEngine] Could not read delivery log {self._delivery_log_path}: {exc}")
            return set()

    def _record_delivered_event(self, event_id: str) -> bool:
        """
        Atomically records a delivered event ID.
        Returns True if newly recorded, False if already delivered (duplicate).
        """
        if not event_id or event_id in self._delivered_mission_events:
            return False
        self._delivered_mission_events.add(event_id)
        try:
            self._delivery_log_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = self._delivery_log_path.with_suffix(".tmp")
            with open(tmp_file, "w", encoding="utf-8") as f:
                json.dump(list(self._delivered_mission_events), f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_file, self._delivery_log_path)
        except Exception as exc:
            logger.warning(f"[ProactivityEngine] Could not persist delivery log: {exc}")
        return True


    # ── Signal Processing & Interruption Evaluation ───────────────────────────

    async def process_signal(
        self,
        title: str,
        message: str,
        importance: EventImportance,
        category: str = "general",
        privacy: PrivacyClassification = PrivacyClassification.INTERNAL,
    ) -> Dict[str, Any]:
        """
        Evaluates an inbound event against activity context, privacy rules, and interruption policies.
        Decides whether to speak, update HUD, or discard.
        """
        is_locked = is_workstation_locked()
        is_muted = getattr(self._voice_pipeline, "is_muted", False) if self._voice_pipeline else False
        is_speaking = getattr(self._voice_pipeline, "is_speaking", False) if self._voice_pipeline else False

        channel = self._delivery_adapter.evaluate_delivery(
            importance        = importance,
            context           = self._context,
            quiet_mode        = self._quiet_mode,
            is_locked         = is_locked,
            privacy           = privacy,
            is_voice_muted    = is_muted,
            is_voice_speaking = is_speaking,
        )

        can_speak = (channel == DeliveryChannel.HUD_AND_VOICE)

        # Privacy Redaction for HUD if locked
        hud_title = title
        hud_message = message
        if is_locked and privacy in (PrivacyClassification.CONFIDENTIAL, PrivacyClassification.RESTRICTED):
            hud_title = "Private Notification"
            hud_message = "Unlock workstation to view details, sir."

        record = {
            "title":      hud_title,
            "message":    hud_message,
            "importance": importance.value,
            "category":   category,
            "privacy":    privacy.value,
            "channel":    channel.value,
            "spoken":     can_speak,
            "context":    self._context.value,
            "is_locked":  is_locked,
            "timestamp":  time.time(),
        }
        self._alerts_history.append(record)

        # 1. Deliver to HUD unless silent drop
        if channel in (DeliveryChannel.HUD_ONLY, DeliveryChannel.HUD_AND_VOICE):
            await self._bus.emit(
                "proactivity.alert",
                alert      = record,
                title      = hud_title,
                message    = hud_message,
                importance = importance.value,
                privacy    = privacy.value,
            )

        # 2. Speak if authorized by delivery policy and not locked
        if can_speak and self._voice_pipeline and hasattr(self._voice_pipeline, "speak"):
            from jarvis.core.config import get_config
            if not getattr(get_config(), "proactive_speech_enabled", True):
                logger.info(f"[proactive] suppressed: {message}")
            elif not is_workstation_locked():
                logger.info(f"Proactive spoken alert: '{message}'")
                try:
                    async with self._tts_lock:
                        await self._voice_pipeline.speak(message)
                except Exception as exc:
                    logger.error(f"Failed triggering proactive speech: {exc}")

        return record

    # ── Situational Briefings ─────────────────────────────────────────────────

    async def generate_situational_briefing(
        self,
        briefing_type: BriefingType,
        force_refresh: bool = False,
    ) -> SituationalBriefing:
        """
        Assembles intelligence from SystemHealth, Communications, Scheduler, and Missions.
        Synthesizes a SituationalBriefing object.
        """
        items = []

        # 1. System Health
        items.extend(self._synthesizer.build_system_health_items(self._latest_telemetry))

        # 2. Communications Summary
        # Check active providers in launcher or mock
        comms_data = await self._collect_comms_digest()
        items.extend(self._synthesizer.build_communication_items(comms_data))

        # 3. Scheduler items
        sched_data = await self._collect_schedule_digest()
        items.extend(self._synthesizer.build_schedule_items(sched_data))

        # 4. Mission items
        msn_data = await self._collect_mission_digest()
        items.extend(self._synthesizer.build_mission_items(msn_data))

        # Synthesize via BriefingSynthesizer
        briefing = await self._synthesizer.synthesize_briefing(
            briefing_type = briefing_type,
            items         = items,
            user_name     = "sir",
            use_llm       = False, # Default to fast deterministic; LLM hook can be called if configured
        )

        self._active_briefing = briefing
        return briefing

    async def dispatch_situational_briefing(
        self,
        briefing_type: BriefingType,
        briefing: Optional[SituationalBriefing] = None,
    ) -> Optional[SituationalBriefing]:
        """
        Dispatches an already approved or freshly generated briefing to HUD and Voice.
        Authoritative delivery gate.
        """
        b = briefing or await self.generate_situational_briefing(briefing_type=briefing_type)
        if not b:
            return None

        is_locked = is_workstation_locked()
        is_muted = getattr(self._voice_pipeline, "is_muted", False) if self._voice_pipeline else False
        is_speaking = getattr(self._voice_pipeline, "is_speaking", False) if self._voice_pipeline else False

        # Evaluate delivery channel
        channel = self._delivery_adapter.evaluate_delivery(
            importance        = EventImportance.IMPORTANT,
            context           = self._context,
            quiet_mode        = self._quiet_mode,
            is_locked         = is_locked,
            privacy           = b.max_privacy,
            is_voice_muted    = is_muted,
            is_voice_speaking = is_speaking,
        )

        # 1. Deliver to HUD
        hud_display = b.display_text
        if is_locked and b.max_privacy in (PrivacyClassification.CONFIDENTIAL, PrivacyClassification.RESTRICTED):
            hud_display = f"# {b.headline}\n\n*Detailed briefing is confidential. Unlock workstation to view, sir.*"

        await self._bus.emit(
            "proactivity.briefing",
            briefing_id   = b.briefing_id,
            briefing_type = b.briefing_type.value,
            headline      = b.headline,
            display_text  = hud_display,
            spoken_text   = b.spoken_text,
            is_locked     = is_locked,
            timestamp     = b.timestamp,
        )

        # 2. Voice delivery if permitted by policy and not locked
        if channel == DeliveryChannel.HUD_AND_VOICE and self._voice_pipeline:
            # HARD LOCK GATE: verify workstation is not locked immediately before speaking
            if not is_workstation_locked():
                try:
                    spoken = b.spoken_text
                    if self._whisper_mode:
                        spoken = f"[whispering] {spoken}"
                    logger.info(f"Delivering spoken {briefing_type.value} briefing: '{spoken[:60]}...'")
                    async with self._tts_lock:
                        await self._voice_pipeline.speak(spoken)
                except Exception as exc:
                    logger.error(f"Error speaking situational briefing: {exc}")

        return b

    # ── Internal Intelligence Collectors ──────────────────────────────────────

    async def _collect_comms_digest(self) -> Dict[str, Any]:
        """Collects unread emails and messages across registered communication channels."""
        summary = {"total_unread": 0, "vip_messages": []}
        try:
            from jarvis.runtime.launcher import get_service
            from jarvis.runtime.activity_supervisor import ActivityCapability, PersonalActivitySupervisor
            supervisor: Optional[PersonalActivitySupervisor] = get_service("personal_activity_supervisor")
            if supervisor:
                # Query unread across providers
                for p_name, provider in supervisor._providers.items():
                    if hasattr(provider, "category") and provider.category == "communication":
                        if ActivityCapability.READ in provider.supported_capabilities:
                            res = await provider._handle_capability(ActivityCapability.READ, {"limit": 5})
                            if res and res.success and isinstance(res.data, list):
                                unread = [m for m in res.data if m.get("is_unread", True)]
                                summary["total_unread"] += len(unread)
                                for u in unread:
                                    # Check VIP status
                                    sender = u.get("sender", "")
                                    if any(vip in sender.lower() for vip in ("appa", "amma", "professor", "boss", "supervisor")):
                                        summary["vip_messages"].append({
                                            "sender":  sender,
                                            "subject": u.get("subject", "No subject"),
                                            "channel": p_name,
                                        })
        except Exception as exc:
            logger.debug(f"Comms digest collection error: {exc}")

        return summary

    async def _collect_schedule_digest(self) -> Dict[str, Any]:
        """Queries PersistentScheduler for today's scheduled objectives."""
        result = {"today_schedules": []}
        try:
            from jarvis.runtime.launcher import get_service
            from jarvis.runtime.scheduler import PersistentScheduler
            sched: Optional[PersistentScheduler] = get_service("persistent_scheduler")
            if sched:
                now = time.time()
                for s in sched.list_schedules():
                    if s.is_active and s.next_fire_at:
                        # Check if within next 18 hours
                        if 0 <= (s.next_fire_at - now) <= 64800:
                            from datetime import datetime
                            t_str = datetime.fromtimestamp(s.next_fire_at).strftime("%I:%M %p").lstrip("0")
                            result["today_schedules"].append({
                                "name":        s.name,
                                "objective":   s.objective,
                                "time_str":    t_str,
                                "schedule_id": s.schedule_id,
                            })
        except Exception as exc:
            logger.debug(f"Schedule digest collection error: {exc}")

        return result

    async def _collect_mission_digest(self) -> Dict[str, Any]:
        """Queries MissionStore for currently active missions."""
        result = {"active_missions": []}
        try:
            from jarvis.core.missions import mission_store
            active = await mission_store.list_active()
            for m in active:
                result["active_missions"].append({
                    "mission_id": m.mission_id,
                    "objective":  m.objective,
                    "status":     m.status.value,
                })
        except Exception as exc:
            logger.debug(f"Mission digest collection error: {exc}")

        return result
