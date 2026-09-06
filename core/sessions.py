"""
Session Authentication & Challenge-Response Handshake for J.A.R.V.I.S.
Provides:
- Nonce generation and freshness verification
- Cryptographic proof of private key ownership
- Ephemeral session tokens (60 min TTL)
- Monotonic sequence tracking per session to reject replays
"""

from __future__ import annotations
import base64
import dataclasses
import datetime
import logging
import secrets
import time
from typing import Dict, Optional, Tuple

from core.devices import DeviceIdentity, DeviceRegistry, DeviceStatus

logger = logging.getLogger("core.sessions")


@dataclasses.dataclass
class SessionChallenge:
    challenge_id: str
    device_id: str
    nonce: bytes             # 32 random bytes
    created_at: float
    expires_at: float        # Unix timestamp (default 60s TTL)


@dataclasses.dataclass
class RemoteSession:
    session_id: str
    device_id: str
    peer_id: str
    role: str
    created_at: float
    expires_at: float
    last_activity: float
    highest_seen_sequence: int = 0
    is_active: bool = True

    def is_expired(self) -> bool:
        return time.time() > self.expires_at or not self.is_active

    def validate_and_increment_sequence(self, incoming_seq: int) -> bool:
        """Enforces strictly increasing monotonic sequence numbers to prevent replays."""
        if incoming_seq <= self.highest_seen_sequence:
            logger.warning(
                f"Replay detected or out-of-order sequence on session {self.session_id}: "
                f"incoming={incoming_seq}, highest_seen={self.highest_seen_sequence}"
            )
            return False
        self.highest_seen_sequence = incoming_seq
        self.last_activity = time.time()
        return True


class SessionManager:
    """
    Manages cryptographic challenge-response handshakes and authenticated sessions.
    """

    def __init__(self, registry: DeviceRegistry, session_ttl_seconds: int = 3600) -> None:
        self.registry = registry
        self.session_ttl = session_ttl_seconds
        self._challenges: Dict[str, SessionChallenge] = {}
        self._sessions: Dict[str, RemoteSession] = {}

    def create_challenge(self, device_id: str) -> Tuple[str, str]:
        """
        Creates a 32-byte cryptographic challenge for a device.
        Returns (challenge_id, nonce_b64).
        """
        # Validate device exists and is active
        device = self.registry.get_device(device_id)
        if not device or device.status != DeviceStatus.ACTIVE:
            raise ValueError(f"Device {device_id} is not an active trusted device.")

        challenge_id = f"chal_{secrets.token_hex(8)}"
        nonce = secrets.token_bytes(32)
        now = time.time()
        self._challenges[challenge_id] = SessionChallenge(
            challenge_id=challenge_id,
            device_id=device_id,
            nonce=nonce,
            created_at=now,
            expires_at=now + 60.0 # 60 second freshness window
        )
        return challenge_id, base64.b64encode(nonce).decode("ascii")

    def authenticate_challenge(
        self,
        challenge_id: str,
        signature_b64: str,
        peer_id: str,
        timestamp_iso: str
    ) -> Tuple[bool, Optional[RemoteSession], str]:
        """
        Verifies the signature over (nonce || device_id || timestamp_iso).
        If valid, issues an ephemeral RemoteSession.
        """
        challenge = self._challenges.pop(challenge_id, None)
        if not challenge:
            return False, None, "Challenge not found or already consumed."
        if time.time() > challenge.expires_at:
            return False, None, "Challenge has expired."

        device = self.registry.get_device(challenge.device_id)
        if not device or device.status != DeviceStatus.ACTIVE:
            return False, None, "Device is revoked or not registered."

        # Reconstruct canonical signed payload: nonce || device_id || timestamp_iso
        try:
            signature = base64.b64decode(signature_b64)
            canonical_payload = challenge.nonce + challenge.device_id.encode("utf-8") + timestamp_iso.encode("utf-8")
        except Exception as e:
            return False, None, f"Invalid signature format: {e}"

        # Verify cryptographic signature using device's registered public key
        if not device.verify_signature(signature, canonical_payload):
            logger.warning(f"Signature verification FAILED for device {device.device_id}")
            return False, None, "Cryptographic signature verification failed."

        # Session created
        now = time.time()
        session_id = f"sess_{secrets.token_hex(16)}"
        session = RemoteSession(
            session_id=session_id,
            device_id=device.device_id,
            peer_id=peer_id,
            role=device.role.value,
            created_at=now,
            expires_at=now + self.session_ttl,
            last_activity=now
        )
        self._sessions[session_id] = session
        self.registry.update_last_seen(device.device_id)
        logger.info(f"Authenticated session {session_id} for device {device.device_id} ({device.role.value})")
        return True, session, "Authenticated"

    def get_session(self, session_id: str) -> Optional[RemoteSession]:
        session = self._sessions.get(session_id)
        if not session:
            return None
        if session.is_expired():
            self._sessions.pop(session_id, None)
            return None
        # Verify device is not revoked mid-session
        if not self.registry.is_trusted(session.device_id):
            session.is_active = False
            self._sessions.pop(session_id, None)
            logger.warning(f"Terminated session {session_id} because device {session.device_id} was revoked.")
            return None
        return session

    def terminate_session(self, session_id: str) -> bool:
        session = self._sessions.pop(session_id, None)
        if session:
            session.is_active = False
            return True
        return False

    def terminate_all_for_device(self, device_id: str) -> int:
        terminated = 0
        for sid, sess in list(self._sessions.items()):
            if sess.device_id == device_id:
                sess.is_active = False
                self._sessions.pop(sid, None)
                terminated += 1
        return terminated
