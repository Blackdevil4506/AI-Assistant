"""
jarvis/agent/tools/proactivity.py
─────────────────────────────────
Proactivity tools for the JARVIS agent.

Tools registered:
  get_daily_briefing     — Fetch the active or freshly generated situational briefing.
  set_activity_context   — Adjust the user activity context (NORMAL, CODING, GAMING, PRESENTATION).
  get_proactivity_status — Inspect proactivity engine, quiet mode, and daily rhythm state.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from jarvis.agent.tools.registry import ToolResult, ToolStatus, tool
from jarvis.reasoning.briefing_synthesizer import BriefingType

logger = logging.getLogger(__name__)


# ── get_daily_briefing ────────────────────────────────────────────────────────

@tool(
    name        = "get_daily_briefing",
    description = (
        "Generate or retrieve a structured situational briefing (morning, evening, or quick status update). "
        "Aggregates system health, communications, scheduled agenda, and active missions. "
        "Safe and purely observational (READ_ONLY)."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "briefing_type": {
                "type": "string",
                "enum": ["MORNING", "EVENING", "QUICK"],
                "description": "The category of situational briefing to produce. Defaults to 'QUICK'.",
            },
            "force_refresh": {
                "type": "boolean",
                "description": "If true, synthesizes fresh telemetry and communications even if already delivered today.",
            },
        },
        "required": [],
    },
    category    = "proactivity",
)
async def get_daily_briefing(
    briefing_type: str = "QUICK",
    force_refresh: bool = False,
) -> ToolResult:
    from jarvis.runtime.launcher import get_service
    from jarvis.runtime.proactivity import ProactivityEngine

    # Try resolving proactivity engine
    engine: Optional[ProactivityEngine] = get_service("proactivity_engine")
    if engine is None:
        # Standalone synthesis fallback if running without full launcher
        from jarvis.reasoning.briefing_synthesizer import BriefingSynthesizer, BriefingType
        b_type = BriefingType(briefing_type.upper()) if briefing_type.upper() in BriefingType.__members__ else BriefingType.QUICK
        synth = BriefingSynthesizer()
        briefing = await synth.synthesize_briefing(b_type, [], user_name="sir", use_llm=False)
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=briefing.display_text,
            metadata=briefing.to_dict(),
        )

    b_type_enum = BriefingType.QUICK
    try:
        b_type_enum = BriefingType(briefing_type.upper())
    except Exception:
        pass

    briefing = await engine.generate_situational_briefing(briefing_type=b_type_enum, force_refresh=force_refresh)
    if not briefing:
        return ToolResult(status=ToolStatus.FAILURE, data="Unable to synthesize situational briefing at this time.")

    return ToolResult(
        status=ToolStatus.SUCCESS,
        data=briefing.display_text,
        metadata=briefing.to_dict(),
    )


# ── set_activity_context ──────────────────────────────────────────────────────

@tool(
    name        = "set_activity_context",
    description = (
        "Set the active user context to adjust JARVIS interruption and proactivity policy. "
        "Modes: NORMAL (standard voice/HUD), CODING (essential alerts), "
        "GAMING (strictly critical alerts), PRESENTATION (silent HUD only, zero spoken voice), "
        "STUDYING (critical alerts only)."
    ),
    parameters  = {
        "type": "object",
        "properties": {
            "context": {
                "type": "string",
                "enum": ["NORMAL", "CODING", "GAMING", "STUDYING", "PRESENTATION", "IDLE"],
                "description": "User activity mode.",
            },
            "quiet_mode": {
                "type": "boolean",
                "description": "Optional toggle to enable/disable overall quiet mode.",
            },
        },
        "required": ["context"],
    },
    category    = "proactivity",
)
async def set_activity_context(context: str, quiet_mode: Optional[bool] = None) -> ToolResult:
    from jarvis.runtime.launcher import get_service
    from jarvis.runtime.proactivity import ProactivityEngine, UserActivityContext

    engine: Optional[ProactivityEngine] = get_service("proactivity_engine")
    if not engine:
        return ToolResult(status=ToolStatus.FAILURE, data="ProactivityEngine not active in runtime.")

    try:
        ctx_enum = UserActivityContext(context.upper())
    except Exception:
        return ToolResult(status=ToolStatus.INVALID_ARGUMENTS, data=f"Invalid context: '{context}'.")

    engine.set_user_context(ctx_enum)
    if quiet_mode is not None:
        engine.set_quiet_mode(quiet_mode)

    msg = f"User activity context updated to {ctx_enum.value}."
    if quiet_mode is not None:
        msg += f" Quiet mode set to {quiet_mode}."

    return ToolResult(
        status=ToolStatus.SUCCESS,
        data=msg,
        metadata={"context": ctx_enum.value, "quiet_mode": engine.is_quiet_mode},
    )


# ── get_proactivity_status ────────────────────────────────────────────────────

@tool(
    name        = "get_proactivity_status",
    description = (
        "Inspect the status of the proactive intelligence engine: user activity context, "
        "quiet mode, workstation lock state, daily rhythm delivery records, and recent proactive alerts."
    ),
    parameters  = {"type": "object", "properties": {}, "required": []},
    category    = "proactivity",
)
async def get_proactivity_status() -> ToolResult:
    from jarvis.runtime.launcher import get_service
    from jarvis.runtime.proactivity import ProactivityEngine

    engine: Optional[ProactivityEngine] = get_service("proactivity_engine")
    if not engine:
        return ToolResult(status=ToolStatus.FAILURE, data="ProactivityEngine not active in runtime.")

    report = await engine.health()
    details = report.details or {}

    lines = [
        "J.A.R.V.I.S. Proactivity Status:",
        f"- Current Context: {engine.current_context.value}",
        f"- Quiet Mode: {engine.is_quiet_mode}",
        f"- Workstation Locked: {details.get('is_locked', False)}",
        f"- Morning Briefing: {'Delivered' if details.get('morning_delivered') else 'Pending'}",
        f"- Evening Summary: {'Delivered' if details.get('evening_delivered') else 'Pending'}",
        f"- Total Alerts Emitted: {details.get('alerts_count', 0)}",
    ]

    return ToolResult(
        status=ToolStatus.SUCCESS,
        data="\n".join(lines),
        metadata=details,
    )
