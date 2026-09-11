"""
jarvis/agent/perception/__init__.py
───────────────────────────────────
Perception subsystem package for Windows semantic UI understanding,
target identification, structured screen context synthesis, and
continuous situational awareness coordination.
"""
from __future__ import annotations

from jarvis.agent.perception.screen_context import ScreenContext, ScreenContextSynthesizer
from jarvis.agent.perception.situational_coordinator import (
    SituationalAwarenessCoordinator,
    SituationalLifecycleState,
    SituationalStateSnapshot,
)
from jarvis.agent.perception.target_resolver import PerceptionSource, TargetResolver, UITargetDescriptor
from jarvis.agent.perception.uia_inspector import UIAInspector, UINode

__all__ = [
    "ScreenContext",
    "ScreenContextSynthesizer",
    "SituationalAwarenessCoordinator",
    "SituationalLifecycleState",
    "SituationalStateSnapshot",
    "PerceptionSource",
    "TargetResolver",
    "UITargetDescriptor",
    "UIAInspector",
    "UINode",
]
