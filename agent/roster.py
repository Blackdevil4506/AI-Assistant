"""
Canonical 27-agent roster data and lookup helpers.

Pure data and standard-library helpers only; no imports from agent.core,
reasoning, runtime, or api.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Optional


class AgentStatus(str, Enum):
    IMPLEMENTED = "IMPLEMENTED"
    PARTIAL = "PARTIAL"
    PLANNED = "PLANNED"
    UNVERIFIED = "UNVERIFIED"


CLUSTER_COLORS: dict[str, str] = {
    "core": "#00d4ff",
    "operations": "#4f86ff",
    "knowledge": "#a06bff",
    "personal": "#ff5fa8",
    "intelligence": "#ff8a3d",
    "awareness": "#c9d6e8",
}

NEUTRAL_COLOR = "#8a94a6"
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


@dataclass(frozen=True)
class AgentProfile:
    slug: str
    codename: str
    class_name: str
    cluster: str
    responsibility: str
    color_hex: str
    aliases: tuple[str, ...] = ()
    status: AgentStatus = AgentStatus.PLANNED
    maps_to: Optional[str] = None
    notes: str = ""


def _p(
    slug: str,
    codename: str,
    class_name: str,
    cluster: str,
    aliases: tuple[str, ...],
    responsibility: str,
    status: AgentStatus,
    maps_to: Optional[str],
    notes: str = "",
) -> AgentProfile:
    return AgentProfile(
        slug=slug,
        codename=codename,
        class_name=class_name,
        cluster=cluster,
        responsibility=responsibility,
        color_hex=CLUSTER_COLORS[cluster],
        aliases=aliases,
        status=status,
        maps_to=maps_to,
        notes=notes,
    )


ROSTER: tuple[AgentProfile, ...] = (
    _p(
        "jarvis", "JARVIS", "OrchestratorAgent", "core", (),
        "planning, delegation, self-correction",
        AgentStatus.IMPLEMENTED, "agent/core.py",
        "AgentCore + ReasoningEngine + PlanExecutor.",
    ),
    _p(
        "war_machine", "WAR MACHINE", "SystemAgent", "operations", ("SYSTEM",),
        "Windows control, apps, volume, PowerShell",
        AgentStatus.IMPLEMENTED, "agent/tools/system.py",
        "Covered by system tools and runtime/service_manager.py.",
    ),
    _p(
        "coulson", "COULSON", "FileAgent", "operations", ("FILES",),
        "search, summarize, organize, delete files",
        AgentStatus.IMPLEMENTED, "agent/tools/files.py",
        "Covered by file tools.",
    ),
    _p(
        "edith", "EDITH", "BrowserAgent", "operations", ("BROWSER",),
        "URLs, Playwright, Edge/Brave selection",
        AgentStatus.PARTIAL, "agent/tools/browser.py",
        "Browser tools and runtime/browser_manager.py exist.",
    ),
    _p(
        "mimir", "MIMIR", "MemoryAgent", "knowledge", ("MEMORY",),
        "remember, forget, search, preferences",
        AgentStatus.IMPLEMENTED, "memory/manager.py",
        "MemoryManager + agent/tools/memory.py.",
    ),
    _p(
        "karen", "KAREN", "CommunicationAgent", "personal", ("COMMS",),
        "Gmail, Outlook, calendar",
        AgentStatus.PARTIAL, "agent/tools/communication.py",
        "Communication tools and runtime/communications.py exist.",
    ),
    _p(
        "taskmaster", "TASKMASTER", "SecurityAgent", "awareness", ("SECURITY",),
        "script analysis, Defender scans, eJPT help",
        AgentStatus.PARTIAL, "runtime/security_copilot.py",
        "SecurityCopilot exists; eJPT/Defender scope partial.",
    ),
    _p(
        "athena", "ATHENA", "StrategyAgent", "intelligence", (),
        "goals, strategies, blockers",
        AgentStatus.PLANNED, None,
        "No dedicated strategy module.",
    ),
    _p(
        "oracle", "ORACLE", "ResearchAgent", "intelligence", (),
        "web search, deep research, news",
        AgentStatus.IMPLEMENTED, "agent/tools/web.py",
        "Covered by web search and fetch tools.",
    ),
    _p(
        "zeus", "ZEUS", "OperationsAgent", "operations", (),
        "workflows, maintenance, services",
        AgentStatus.PARTIAL, "runtime/service_manager.py",
        "ServiceManager and scheduler exist; no unified workflow ops agent.",
    ),
    _p(
        "friday", "FRIDAY", "DailyBriefingAgent", "personal", (),
        "morning and evening briefings",
        AgentStatus.PARTIAL, "runtime/daily_rhythm.py",
        "DailyRhythm exists; full briefing agent partial.",
    ),
    _p(
        "hercules", "HERCULES", "FitnessAgent", "personal", (),
        "workouts, fitness progress",
        AgentStatus.PLANNED, None,
        "No fitness module in repo.",
    ),
    _p(
        "vision", "VISION", "VisionAgent", "awareness", (),
        "screenshots, OCR, camera sessions",
        AgentStatus.PARTIAL, "agent/tools/screen_capture.py",
        "Screen capture and agent/perception/ exist; camera sessions partial.",
    ),
    _p(
        "atlas", "ATLAS", "KnowledgeAgent", "knowledge", (),
        "Neo4j graph, learning paths, knowledge gaps",
        AgentStatus.PLANNED, None,
        "No Neo4j graph or learning-path module.",
    ),
    _p(
        "spectre", "SPECTRE", "MonitoringSecurityAgent", "awareness", (),
        "threats, CVE feeds, network anomalies",
        AgentStatus.PARTIAL, "runtime/security_copilot.py",
        "SecurityCopilot monitors threats; CVE/network feeds partial.",
    ),
    _p(
        "korg", "KORG", "EntertainmentAgent", "personal", ("JEROME",),
        "music, movie, game recommendations",
        AgentStatus.PARTIAL, "runtime/media.py",
        "runtime/media.py exists with partial/stubbed controls.",
    ),
    _p(
        "thor", "THOR", "TaskForceAgent", "operations", (),
        "parallel multi-agent task forces",
        AgentStatus.PLANNED, None,
        "No multi-agent task-force orchestrator.",
    ),
    _p(
        "steve", "STEVE", "LeadershipAgent", "personal", (),
        "goal alignment, weekly reviews",
        AgentStatus.PLANNED, None,
        "No leadership/weekly-review module.",
    ),
    _p(
        "pepper", "PEPPER", "PersonalAssistantAgent", "personal", (),
        "calendar, reminders, deadlines",
        AgentStatus.PARTIAL, "runtime/scheduler.py",
        "Scheduler and communications exist; unified assistant partial.",
    ),
    _p(
        "banner", "BANNER", "MedicalScientificAgent", "knowledge", (),
        "papers, concepts, statistics",
        AgentStatus.PLANNED, None,
        "No medical/scientific module in repo.",
    ),
    _p(
        "veronica", "VERONICA", "InfrastructureAgent", "operations", (),
        "Docker, Git, environment setup",
        AgentStatus.PLANNED, None,
        "No dedicated Docker/Git infra agent.",
    ),
    _p(
        "wong", "WONG", "NotificationAgent", "personal", ("HERALD",),
        "alert routing, do-not-disturb, rate limits",
        AgentStatus.IMPLEMENTED, "runtime/proactivity.py",
        "Proactivity engine + test_proactive_speech.py.",
    ),
    _p(
        "shuri", "SHURI", "WorkflowAutomationAgent", "operations", ("WORKFLOW",),
        "create and run workflows",
        AgentStatus.PARTIAL, "runtime/scheduler.py",
        "Scheduler and missions exist; workflow builder partial.",
    ),
    _p(
        "the_collector", "THE COLLECTOR", "LongTermMemoryAgent", "knowledge", ("ARCHIVIST",),
        "consolidate, prune, audit memory",
        AgentStatus.PARTIAL, "memory/distillation.py",
        "Distillation and profile_projector exist.",
    ),
    _p(
        "nick_fury", "NICK FURY", "InternetMonitoringAgent", "intelligence", ("SCOUT",),
        "news, CVEs, GitHub trends, internships",
        AgentStatus.PLANNED, None,
        "No internet-monitoring daemon in repo.",
    ),
    _p(
        "sentinel", "SENTINEL", "SystemProtectionAgent", "awareness", ("GUARDIAN",),
        "quarantine, blocking, system lockdown",
        AgentStatus.PARTIAL, "core/redaction.py",
        "Redaction/security gate exist; quarantine/lockdown partial.",
    ),
    _p(
        "uatu", "UATU", "TelemetryAgent", "awareness", ("OBSERVER",),
        "system statistics and health",
        AgentStatus.IMPLEMENTED, "runtime/system_health.py",
        "SystemHealth + runtime/health.py + api/routes/system.py.",
    ),
)


def _build_index() -> dict[str, AgentProfile]:
    idx: dict[str, AgentProfile] = {}
    for agent in ROSTER:
        idx[agent.slug.lower()] = agent
        idx[agent.codename.lower()] = agent
        for alias in agent.aliases:
            idx[alias.lower()] = agent
    return idx


_INDEX: dict[str, AgentProfile] = _build_index()


def get_agent(identifier: str) -> Optional[AgentProfile]:
    """Match slug, codename, or alias case-insensitively; return None if unknown."""
    if not identifier:
        return None
    return _INDEX.get(str(identifier).strip().lower())


def list_agents(cluster: Optional[str] = None) -> tuple[AgentProfile, ...]:
    """Return all agents, or those belonging to `cluster` (case-insensitive)."""
    if cluster is None:
        return ROSTER
    target = cluster.strip().lower()
    return tuple(a for a in ROSTER if a.cluster.lower() == target)


def clusters() -> tuple[str, ...]:
    """Return the ordered tuple of distinct cluster names."""
    seen: list[str] = []
    for a in ROSTER:
        if a.cluster not in seen:
            seen.append(a.cluster)
    return tuple(seen)


def color_for(identifier: str) -> str:
    """Return the cluster hex colour for `identifier`, or neutral grey if unknown."""
    agent = get_agent(identifier)
    return agent.color_hex if agent is not None else NEUTRAL_COLOR


def validate_roster() -> list[str]:
    """Return a list of integrity problems (empty list means valid)."""
    problems: list[str] = []
    if len(ROSTER) != 27:
        problems.append(f"Expected 27 agents, found {len(ROSTER)}")

    seen_slugs: set[str] = set()
    seen_names: set[str] = set()

    for agent in ROSTER:
        s_low = agent.slug.lower()
        if s_low in seen_slugs:
            problems.append(f"Duplicate slug: {agent.slug}")
        seen_slugs.add(s_low)

        c_low = agent.codename.lower()
        if c_low in seen_names:
            problems.append(f"Duplicate codename/alias: {agent.codename}")
        seen_names.add(c_low)

        for alias in agent.aliases:
            a_low = alias.lower()
            if a_low in seen_names:
                problems.append(f"Duplicate alias: {alias}")
            seen_names.add(a_low)

        if not _HEX_RE.match(agent.color_hex):
            problems.append(f"Invalid hex colour for {agent.slug}: {agent.color_hex}")

    return problems
