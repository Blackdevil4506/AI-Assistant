"""
Device Identity & Registry Subsystem for J.A.R.V.I.S.
Manages hardware-bound cryptographic identities, Ed25519 public keys,
device roles, pairing status, and revocation.
"""

from __future__ import annotations
import base64
import dataclasses
import datetime
import enum
import json
import logging
import os
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives import serialization
from cryptography.exceptions import InvalidSignature

logger = logging.getLogger("core.devices")


class DeviceRole(enum.Enum):
    PRIMARY_ADMIN = "PRIMARY_ADMIN"        # Primary host / Full administrative rights
    SECONDARY_ADMIN = "SECONDARY_ADMIN"    # Secondary authorized administrator workstation
    TRUSTED_MOBILE = "TRUSTED_MOBILE"      # Paired phone: voice, HUD, gated commands, terminal
    SATELLITE_DISPLAY = "SATELLITE_DISPLAY"# Wall display/HUD: read-only telemetry, waveform, notifications
    GUEST_VIEWER = "GUEST_VIEWER"          # Heavily constrained: read-only public status


class DeviceStatus(enum.Enum):
    PENDING_PAIRING = "PENDING_PAIRING"
    ACTIVE = "ACTIVE"
    REVOKED = "REVOKED"


@dataclasses.dataclass
class DeviceIdentity:
    device_id: str
    device_name: str
    device_type: str                       # e.g., "android_phone", "windows_laptop", "smart_display"
    public_key_b64: str                    # Ed25519 public key in Base64
    role: DeviceRole
    status: DeviceStatus
    paired_at: str                         # ISO-8601 UTC
    last_seen_at: str                      # ISO-8601 UTC
    revoked_at: Optional[str] = None       # ISO-8601 UTC if revoked
    protocol_version: str = "1.0"
    metadata: Dict[str, str] = dataclasses.field(default_factory=dict)

    @property
    def public_key_bytes(self) -> bytes:
        return base64.b64decode(self.public_key_b64)

    def verify_signature(self, signature: bytes, message: bytes) -> bool:
        """Verifies an Ed25519 signature against this device's public key."""
        try:
            public_key = ed25519.Ed25519PublicKey.from_public_bytes(self.public_key_bytes)
            public_key.verify(signature, message)
            return True
        except (InvalidSignature, ValueError, Exception) as e:
            logger.debug(f"Signature verification failed for device {self.device_id}: {e}")
            return False

    def to_dict(self) -> dict:
        return {
            "device_id": self.device_id,
            "device_name": self.device_name,
            "device_type": self.device_type,
            "public_key_b64": self.public_key_b64,
            "role": self.role.value,
            "status": self.status.value,
            "paired_at": self.paired_at,
            "last_seen_at": self.last_seen_at,
            "revoked_at": self.revoked_at,
            "protocol_version": self.protocol_version,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: dict) -> DeviceIdentity:
        return cls(
            device_id=data["device_id"],
            device_name=data["device_name"],
            device_type=data["device_type"],
            public_key_b64=data["public_key_b64"],
            role=DeviceRole(data["role"]),
            status=DeviceStatus(data["status"]),
            paired_at=data["paired_at"],
            last_seen_at=data["last_seen_at"],
            revoked_at=data.get("revoked_at"),
            protocol_version=data.get("protocol_version", "1.0"),
            metadata=data.get("metadata", {}),
        )


class DeviceRegistry:
    """
    Persistent Device Registry.
    Authoritative storage on JARVIS Core host: `data/security/devices.json`.
    """

    def __init__(self, storage_path: str = "data/security/devices.json") -> None:
        self.storage_path = Path(storage_path)
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        self._devices: Dict[str, DeviceIdentity] = {}
        self._load()

    def _load(self) -> None:
        if not self.storage_path.exists():
            self._devices = {}
            return
        try:
            with open(self.storage_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
                for item in raw.get("devices", []):
                    identity = DeviceIdentity.from_dict(item)
                    self._devices[identity.device_id] = identity
            logger.info(f"Loaded {len(self._devices)} devices from registry.")
        except Exception as e:
            logger.error(f"Failed to load devices from {self.storage_path}: {e}")
            self._devices = {}

    def _save(self) -> None:
        try:
            tmp_path = self.storage_path.with_suffix(".tmp")
            data = {"devices": [dev.to_dict() for dev in self._devices.values()]}
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp_path, self.storage_path)
        except Exception as e:
            logger.error(f"Failed to save devices to {self.storage_path}: {e}")

    def register_device(
        self,
        device_id: str,
        device_name: str,
        device_type: str,
        public_key_b64: str,
        role: DeviceRole = DeviceRole.TRUSTED_MOBILE,
        metadata: Optional[Dict[str, str]] = None
    ) -> DeviceIdentity:
        """Registers or updates a paired device."""
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        identity = DeviceIdentity(
            device_id=device_id,
            device_name=device_name,
            device_type=device_type,
            public_key_b64=public_key_b64,
            role=role,
            status=DeviceStatus.ACTIVE,
            paired_at=now,
            last_seen_at=now,
            metadata=metadata or {},
        )
        self._devices[device_id] = identity
        self._save()
        logger.info(f"Registered device {device_id} ({device_name}) with role {role.value}")
        return identity

    def get_device(self, device_id: str) -> Optional[DeviceIdentity]:
        return self._devices.get(device_id)

    def list_devices(self, include_revoked: bool = False) -> List[DeviceIdentity]:
        if include_revoked:
            return list(self._devices.values())
        return [d for d in self._devices.values() if d.status == DeviceStatus.ACTIVE]

    def update_last_seen(self, device_id: str) -> bool:
        dev = self._devices.get(device_id)
        if dev and dev.status == DeviceStatus.ACTIVE:
            dev.last_seen_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
            self._save()
            return True
        return False

    def revoke_device(self, device_id: str, reason: str = "Admin revocation") -> bool:
        """Revokes a device immediately. Revoked devices cannot authenticate."""
        dev = self._devices.get(device_id)
        if not dev:
            return False
        dev.status = DeviceStatus.REVOKED
        dev.revoked_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        dev.metadata["revocation_reason"] = reason
        self._save()
        logger.warning(f"REVOKED device {device_id} ({dev.device_name}): {reason}")
        return True

    def is_trusted(self, device_id: str) -> bool:
        dev = self._devices.get(device_id)
        return dev is not None and dev.status == DeviceStatus.ACTIVE


def generate_ed25519_keypair() -> Tuple[str, str]:
    """Helper to generate an Ed25519 keypair for tests or endpoints (private_b64, public_b64)."""
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key = private_key.public_key()
    priv_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption()
    )
    pub_bytes = public_key.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw
    )
    return base64.b64encode(priv_bytes).decode("ascii"), base64.b64encode(pub_bytes).decode("ascii")


def sign_message_ed25519(private_key_b64: str, message: bytes) -> bytes:
    """Helper to sign a message using an Ed25519 private key in Base64."""
    priv_bytes = base64.b64decode(private_key_b64)
    private_key = ed25519.Ed25519PrivateKey.from_private_bytes(priv_bytes)
    return private_key.sign(message)
