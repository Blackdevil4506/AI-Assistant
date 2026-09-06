"""
Distributed Event Protocol for J.A.R.V.I.S.
Defines the canonical, versioned distributed event envelope:
- Monotonic sequence numbering
- Source & destination routing
- Durability flag (EPHEMERAL vs DURABLE)
- Priority and security classification
- Validation & strict serialization
"""

from __future__ import annotations
import dataclasses
import datetime
import enum
import json
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger("core.distributed_events")


class EventPriority(enum.Enum):
    LOW = "LOW"
    NORMAL = "NORMAL"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


class SecurityClassification(enum.Enum):
    PUBLIC = "PUBLIC"            # Non-sensitive status / public telemetry
    INTERNAL = "INTERNAL"        # Standard agent status, safe for trusted mobile
    CONFIDENTIAL = "CONFIDENTIAL"# Sensitive data, requires authenticated display
    RESTRICTED = "RESTRICTED"    # Highly sensitive (credentials/audit), never leaves primary host


@dataclasses.dataclass
class JARVISEventEnvelope:
    event_id: str
    event_version: str                         # e.g., "1.0"
    event_type: str                            # e.g., "mission.step.completed"
    source_device: str                         # device_id of sender
    destination_device: str                    # device_id of receiver, or "*" for broadcast
    timestamp_utc: str                         # ISO-8601 UTC
    sequence_num: int                          # Monotonic counter per stream
    durable: bool = False                      # If True, routed through DurableOutbox
    correlation_id: Optional[str] = None       # Trace ID
    mission_id: Optional[str] = None           # Linked mission if applicable
    command_id: Optional[str] = None           # Linked command if applicable
    priority: EventPriority = EventPriority.NORMAL
    security_classification: SecurityClassification = SecurityClassification.INTERNAL
    expiry_utc: Optional[str] = None           # ISO-8601 UTC when durable event expires
    payload: Dict[str, Any] = dataclasses.field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "event_id": self.event_id,
            "event_version": self.event_version,
            "event_type": self.event_type,
            "source_device": self.source_device,
            "destination_device": self.destination_device,
            "timestamp_utc": self.timestamp_utc,
            "sequence_num": self.sequence_num,
            "durable": self.durable,
            "correlation_id": self.correlation_id,
            "mission_id": self.mission_id,
            "command_id": self.command_id,
            "priority": self.priority.value,
            "security_classification": self.security_classification.value,
            "expiry_utc": self.expiry_utc,
            "payload": self.payload,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict())

    def to_bytes(self) -> bytes:
        return self.to_json().encode("utf-8")

    @classmethod
    def from_dict(cls, data: dict) -> JARVISEventEnvelope:
        # Strict validation of required fields
        required_fields = [
            "event_id", "event_version", "event_type", "source_device",
            "destination_device", "timestamp_utc", "sequence_num"
        ]
        for field in required_fields:
            if field not in data:
                raise ValueError(f"Missing required envelope field: {field}")

        return cls(
            event_id=data["event_id"],
            event_version=data["event_version"],
            event_type=data["event_type"],
            source_device=data["source_device"],
            destination_device=data["destination_device"],
            timestamp_utc=data["timestamp_utc"],
            sequence_num=int(data["sequence_num"]),
            durable=bool(data.get("durable", False)),
            correlation_id=data.get("correlation_id"),
            mission_id=data.get("mission_id"),
            command_id=data.get("command_id"),
            priority=EventPriority(data.get("priority", "NORMAL")),
            security_classification=SecurityClassification(data.get("security_classification", "INTERNAL")),
            expiry_utc=data.get("expiry_utc"),
            payload=data.get("payload", {}),
        )

    @classmethod
    def from_json(cls, json_str: str) -> JARVISEventEnvelope:
        data = json.loads(json_str)
        return cls.from_dict(data)

    @classmethod
    def from_bytes(cls, raw_bytes: bytes) -> JARVISEventEnvelope:
        return cls.from_json(raw_bytes.decode("utf-8"))


def create_event(
    event_id: str,
    event_type: str,
    source_device: str,
    destination_device: str,
    sequence_num: int,
    payload: Dict[str, Any],
    durable: bool = False,
    priority: EventPriority = EventPriority.NORMAL,
    security_classification: SecurityClassification = SecurityClassification.INTERNAL,
    correlation_id: Optional[str] = None,
    mission_id: Optional[str] = None,
    command_id: Optional[str] = None,
    ttl_seconds: Optional[int] = None
) -> JARVISEventEnvelope:
    now_dt = datetime.datetime.now(datetime.timezone.utc)
    now_iso = now_dt.isoformat()
    expiry_iso = None
    if ttl_seconds:
        expiry_iso = (now_dt + datetime.timedelta(seconds=ttl_seconds)).isoformat()

    return JARVISEventEnvelope(
        event_id=event_id,
        event_version="1.0",
        event_type=event_type,
        source_device=source_device,
        destination_device=destination_device,
        timestamp_utc=now_iso,
        sequence_num=sequence_num,
        durable=durable,
        correlation_id=correlation_id,
        mission_id=mission_id,
        command_id=command_id,
        priority=priority,
        security_classification=security_classification,
        expiry_utc=expiry_iso,
        payload=payload
    )
