"""
jarvis/agent/action/__init__.py
───────────────────────────────
Active Windows Interaction, Input Ownership & Verification Subsystem.
Phase 10.2.8 implementation.
"""
from __future__ import annotations

from jarvis.agent.action.input_controller import (
    WindowsInputController,
    InputOwnershipLedger,
    JARVIS_INPUT_SIGNATURE,
)
from jarvis.agent.action.interference_monitor import (
    InterferenceMonitor,
    InputProvenance,
)
from jarvis.agent.action.focus_manager import (
    FocusManager,
    FocusState,
)
from jarvis.agent.action.verification_engine import (
    VerificationEngine,
    VerificationPredicate,
    VerificationResult,
)
from jarvis.agent.action.action_dispatcher import (
    ActionDispatcher,
    UIActionDescriptor,
    UIActionType,
    ActionDispatchResult,
)

__all__ = [
    "WindowsInputController",
    "InputOwnershipLedger",
    "JARVIS_INPUT_SIGNATURE",
    "InterferenceMonitor",
    "InputProvenance",
    "FocusManager",
    "FocusState",
    "VerificationEngine",
    "VerificationPredicate",
    "VerificationResult",
    "ActionDispatcher",
    "UIActionDescriptor",
    "UIActionType",
    "ActionDispatchResult",
]
