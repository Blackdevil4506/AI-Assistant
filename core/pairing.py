"""
Secure Pairing Ceremony Subsystem for J.A.R.V.I.S.
Provides out-of-band Short Authentication String (SAS) pairing,
ephemeral pairing secrets with short TTL, and mutual verification.
"""

from __future__ import annotations
import dataclasses
import datetime
import hashlib
import logging
import secrets
import time
from typing import Dict, Optional, Tuple

from core.devices import DeviceIdentity, DeviceRegistry, DeviceRole

logger = logging.getLogger("core.pairing")


@dataclasses.dataclass
class PairingRequest:
    pairing_id: str
    device_id: str
    device_name: str
    device_type: str
    public_key_b64: str
    requested_role: DeviceRole
    sas_code: str              # 6-digit numeric code displayed to operator
    pairing_secret: str        # Cryptographic shared token sent back on confirmation
    created_at: float
    expires_at: float          # Unix timestamp (default 5 min TTL)
    is_approved: bool = False
    is_rejected: bool = False


class PairingCeremonyManager:
    """
    Manages out-of-band device pairing.
    Workflow:
    1. Endpoint calls `initiate_pairing(device_id, name, type, pubkey, role)` -> returns (pairing_id, sas_code).
    2. Endpoint displays SAS code to the user.
    3. User confirms the SAS code on the primary Windows console/HUD via `confirm_pairing(pairing_id, sas_code)`.
    4. Endpoint completes pairing via `complete_pairing(pairing_id, pairing_secret)` -> Device registered in DeviceRegistry.
    """

    def __init__(self, registry: DeviceRegistry, ttl_seconds: int = 300) -> None:
        self.registry = registry
        self.ttl_seconds = ttl_seconds
        self._pending_requests: Dict[str, PairingRequest] = {}

    def initiate_pairing(
        self,
        device_id: str,
        device_name: str,
        device_type: str,
        public_key_b64: str,
        requested_role: DeviceRole = DeviceRole.TRUSTED_MOBILE
    ) -> Tuple[str, str]:
        """
        Starts a pairing ceremony. Returns (pairing_id, sas_code).
        Generates a 6-digit SAS code and a secure 32-byte pairing secret.
        """
        # Purge expired requests first
        self.prune_expired()

        # Check if already registered and active
        existing = self.registry.get_device(device_id)
        if existing and existing.status.value == "ACTIVE":
            raise ValueError(f"Device {device_id} is already actively registered.")

        pairing_id = f"pair_{secrets.token_hex(8)}"
        # Cryptographically secure 6-digit code (e.g. "492813")
        sas_code = f"{secrets.randbelow(1_000_000):06d}"
        pairing_secret = secrets.token_urlsafe(32)
        now = time.time()

        req = PairingRequest(
            pairing_id=pairing_id,
            device_id=device_id,
            device_name=device_name,
            device_type=device_type,
            public_key_b64=public_key_b64,
            requested_role=requested_role,
            sas_code=sas_code,
            pairing_secret=pairing_secret,
            created_at=now,
            expires_at=now + self.ttl_seconds
        )
        self._pending_requests[pairing_id] = req
        logger.info(f"Initiated pairing request {pairing_id} for device {device_name} ({device_id}). SAS: {sas_code}")
        return pairing_id, sas_code

    def get_pending_request(self, pairing_id: str) -> Optional[PairingRequest]:
        req = self._pending_requests.get(pairing_id)
        if req and time.time() <= req.expires_at and not req.is_rejected:
            return req
        return None

    def confirm_pairing(self, pairing_id: str, sas_code: str) -> Tuple[bool, str]:
        """
        Invoked by the PRIMARY OPERATOR on Windows console/HUD to approve the pairing.
        Returns (success, pairing_secret or error_message).
        """
        req = self._pending_requests.get(pairing_id)
        if not req:
            return False, "Pairing request not found."
        if time.time() > req.expires_at:
            self._pending_requests.pop(pairing_id, None)
            return False, "Pairing request has expired."
        if req.sas_code != sas_code:
            logger.warning(f"Invalid SAS code submitted for pairing {pairing_id}.")
            return False, "Invalid SAS code."

        req.is_approved = True
        logger.info(f"Operator APPROVED pairing {pairing_id} for device {req.device_name} ({req.device_id}).")
        return True, req.pairing_secret

    def complete_pairing(self, pairing_id: str, pairing_secret: str) -> Tuple[bool, Optional[DeviceIdentity], str]:
        """
        Invoked by the ENDPOINT presenting the approved pairing_secret to complete registration.
        """
        req = self._pending_requests.get(pairing_id)
        if not req:
            return False, None, "Pairing request not found."
        if time.time() > req.expires_at:
            self._pending_requests.pop(pairing_id, None)
            return False, None, "Pairing request has expired."
        if not req.is_approved:
            return False, None, "Pairing request has not been approved by operator."
        if req.pairing_secret != pairing_secret:
            return False, None, "Invalid pairing secret."

        # Register device into canonical DeviceRegistry
        identity = self.registry.register_device(
            device_id=req.device_id,
            device_name=req.device_name,
            device_type=req.device_type,
            public_key_b64=req.public_key_b64,
            role=req.requested_role,
            metadata={"paired_via": "SAS_CEREMONY", "pairing_id": pairing_id}
        )
        self._pending_requests.pop(pairing_id, None)
        logger.info(f"Device {identity.device_name} ({identity.device_id}) successfully paired and activated.")
        return True, identity, "Success"

    def reject_pairing(self, pairing_id: str, reason: str = "Rejected by operator") -> bool:
        req = self._pending_requests.get(pairing_id)
        if req:
            req.is_rejected = True
            self._pending_requests.pop(pairing_id, None)
            logger.warning(f"Pairing {pairing_id} REJECTED: {reason}")
            return True
        return False

    def prune_expired(self) -> int:
        now = time.time()
        expired = [pid for pid, req in self._pending_requests.items() if req.expires_at < now or req.is_rejected]
        for pid in expired:
            self._pending_requests.pop(pid, None)
        return len(expired)
