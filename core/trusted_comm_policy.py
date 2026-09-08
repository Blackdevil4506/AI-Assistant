"""
jarvis/core/trusted_comm_policy.py
─────────────────────────────────
Explicit, Inspectable, Revocable Trusted Communication Policy Engine.

Enables user-configured policies for communication operations (e.g., auto-sending
benign messages to specific trusted family contacts like Appa or Amma) WITHOUT
bypassing the canonical SecurityGate.

Architectural Invariants:
• SecurityGate remains the single final security authority.
• TrustedPolicy is advisory input to SecurityGate; SecurityGate MUST always override
  trusted policies for:
    - High-risk content (passwords, credentials, PINs, cards, SSNs, financial/legal terms)
    - Consequential attachments (executable/script content, path traversal, archives)
    - Critical operations (account modifications, mass transmissions, deletions)
• Explicit: Rules can only be created by explicit user instruction, never silently inferred.
• Inspectable: Policies are serialized in JSON, listable via API/CLI.
• Revocable: Rules can be modified or deleted at any time.
• Scoped: Governed by person_id, channel, action, and condition.
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class TrustLevel(str, Enum):
    ALLOW_AUTONOMOUS = "ALLOW_AUTONOMOUS"       # Gated permission: SecurityGate may permit without modal
    CONFIRM_REQUIRED = "CONFIRM_REQUIRED"       # Explicit modal confirmation required
    DENY             = "DENY"                   # Prohibited


@dataclass
class TrustedCommunicationRule:
    rule_id:           str
    person_id:         Optional[str] = None     # Specific canonical Person ID (e.g. person_father_01)
    recipient_pattern: Optional[str] = None     # Exact address or domain (e.g. "university.edu", "+919876543210")
    channel:           Optional[str] = None     # "whatsapp", "email", "sms", "telegram", None = any
    action:            str = "send"             # "send", "reply", "draft", "forward"
    trust_level:       TrustLevel = TrustLevel.CONFIRM_REQUIRED
    allow_attachments: bool = False             # Whether attachments can be sent autonomously
    max_body_length:   int = 500                # Length ceiling for autonomous transmission
    created_at:        float = field(default_factory=time.time)
    description:       str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_id":           self.rule_id,
            "person_id":         self.person_id,
            "recipient_pattern": self.recipient_pattern,
            "channel":           self.channel,
            "action":            self.action,
            "trust_level":       self.trust_level.value if isinstance(self.trust_level, TrustLevel) else str(self.trust_level),
            "allow_attachments": self.allow_attachments,
            "max_body_length":   self.max_body_length,
            "created_at":        self.created_at,
            "description":       self.description,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> TrustedCommunicationRule:
        tl = data.get("trust_level", "CONFIRM_REQUIRED")
        if isinstance(tl, str):
            try:
                tl = TrustLevel(tl)
            except ValueError:
                tl = TrustLevel.CONFIRM_REQUIRED
        return cls(
            rule_id           = data["rule_id"],
            person_id         = data.get("person_id"),
            recipient_pattern = data.get("recipient_pattern"),
            channel           = data.get("channel"),
            action            = data.get("action", "send"),
            trust_level       = tl,
            allow_attachments = bool(data.get("allow_attachments", False)),
            max_body_length   = int(data.get("max_body_length", 500)),
            created_at        = float(data.get("created_at", time.time())),
            description       = data.get("description", ""),
        )


class TrustedCommunicationPolicyStore:
    """
    Manages explicit trusted-action communication rules.
    Persisted to data/security/trusted_comm_policies.json with atomic writes.
    """

    def __init__(self, storage_path: Optional[Path] = None) -> None:
        if storage_path is None:
            base_dir = Path(__file__).resolve().parent.parent.parent
            self._path = base_dir / "data" / "security" / "trusted_comm_policies.json"
        else:
            self._path = Path(storage_path)

        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._rules: Dict[str, TrustedCommunicationRule] = {}
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            for r_dict in raw:
                rule = TrustedCommunicationRule.from_dict(r_dict)
                self._rules[rule.rule_id] = rule
            logger.debug(f"[TrustedCommPolicy] Loaded {len(self._rules)} rule(s).")
        except Exception as exc:
            logger.error(f"[TrustedCommPolicy] Error loading rules from {self._path}: {exc}")

    def _save(self) -> None:
        data = [r.to_dict() for r in self._rules.values()]
        data_str = json.dumps(data, indent=2)
        fd, tmp_path = tempfile.mkstemp(dir=self._path.parent, prefix="tmp_comm_policy_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data_str)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, self._path)

    def add_rule(self, rule: TrustedCommunicationRule) -> None:
        self._rules[rule.rule_id] = rule
        self._save()
        logger.info(f"[TrustedCommPolicy] Added rule '{rule.rule_id}' for person={rule.person_id}, action={rule.action}.")

    def remove_rule(self, rule_id: str) -> bool:
        if rule_id in self._rules:
            del self._rules[rule_id]
            self._save()
            logger.info(f"[TrustedCommPolicy] Removed rule '{rule_id}'.")
            return True
        return False

    def list_rules(self) -> List[TrustedCommunicationRule]:
        return list(self._rules.values())

    def evaluate_policy(
        self,
        person_id: Optional[str],
        recipient_address: str,
        channel: str,
        action: str,
        has_attachments: bool = False,
        body_length: int = 0,
    ) -> TrustLevel:
        """
        Evaluates applicable trusted-action rules for a proposed communication.
        Returns the most permissive matching TrustLevel (or CONFIRM_REQUIRED if none).
        SecurityGate is responsible for applying mandatory safety overrides on top of this.
        """
        matching_levels: List[TrustLevel] = []

        recip_clean = recipient_address.strip().lower()
        chan_clean = channel.strip().lower()
        act_clean = action.strip().lower()

        for rule in self._rules.values():
            # Check action match
            if rule.action != act_clean:
                continue

            # Check channel match
            if rule.channel and rule.channel.lower() != chan_clean:
                continue

            # Check person or recipient match
            matched = False
            if person_id and rule.person_id and rule.person_id == person_id:
                matched = True
            elif rule.recipient_pattern:
                pat = rule.recipient_pattern.lower()
                if pat in recip_clean or recip_clean == pat:
                    matched = True

            if not matched:
                continue

            # Rule matched. Check conditions for autonomous allowance
            if rule.trust_level == TrustLevel.ALLOW_AUTONOMOUS:
                if has_attachments and not rule.allow_attachments:
                    # Attachment not authorized autonomously by this rule
                    continue
                if body_length > rule.max_body_length:
                    # Body exceeds autonomous length threshold
                    continue

            matching_levels.append(rule.trust_level)

        if not matching_levels:
            # Default is confirmation required for active communication
            return TrustLevel.CONFIRM_REQUIRED

        # If any rule explicitly denies, DENY takes precedence
        if TrustLevel.DENY in matching_levels:
            return TrustLevel.DENY

        # If any rule allows autonomously, return ALLOW_AUTONOMOUS
        if TrustLevel.ALLOW_AUTONOMOUS in matching_levels:
            return TrustLevel.ALLOW_AUTONOMOUS

        return TrustLevel.CONFIRM_REQUIRED


# Global instance
trusted_comm_store = TrustedCommunicationPolicyStore()
