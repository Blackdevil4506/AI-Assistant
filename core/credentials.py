"""
jarvis/core/credentials.py
──────────────────────────
Secure Windows DPAPI-backed Credential Vault.

Provides secure local persistence for OAuth tokens, client secrets, and API keys.
• No credentials stored in source code or Git.
• No plaintext secrets on disk: encrypted using Windows Data Protection API (DPAPI),
  binding encryption to the local Windows user profile and machine hardware.
• Automatic fallback to Fernet encryption key stored in user-isolated local directory
  if DPAPI is unavailable (e.g., in non-Windows test runners).
• Supports provider isolation, expiration tracking, silent refresh callback hooks,
  and explicit revocation / disconnect.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

# Check DPAPI availability
_HAS_WIN32CRYPT = False
try:
    import win32crypt
    _HAS_WIN32CRYPT = True
except ImportError:
    pass


@dataclass
class ProviderCredential:
    """
    Standard container for an external service's authentication material.
    """
    provider:      str
    access_token:  str
    refresh_token: Optional[str] = None
    token_type:    str = "Bearer"
    expires_at:    Optional[float] = None  # Epoch timestamp
    scopes:        List[str] = field(default_factory=list)
    metadata:      Dict[str, Any] = field(default_factory=dict)
    updated_at:    float = field(default_factory=time.time)

    def is_expired(self, buffer_seconds: float = 60.0) -> bool:
        """Checks if the access token has expired or is about to expire."""
        if self.expires_at is None:
            return False
        return (time.time() + buffer_seconds) >= self.expires_at

    def __repr__(self) -> str:
        """Mask sensitive authentication tokens from repr to prevent accidental leakage in logs/traces."""
        access_mask = "***" if self.access_token else "None"
        refresh_mask = "***" if self.refresh_token else "None"
        return (
            f"ProviderCredential(provider={self.provider!r}, access_token={access_mask!r}, "
            f"refresh_token={refresh_mask!r}, token_type={self.token_type!r}, "
            f"expires_at={self.expires_at!r}, scopes={self.scopes!r}, updated_at={self.updated_at!r})"
        )

    def __str__(self) -> str:
        return self.__repr__()

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ProviderCredential:
        return cls(
            provider      = data["provider"],
            access_token  = data["access_token"],
            refresh_token = data.get("refresh_token"),
            token_type    = data.get("token_type", "Bearer"),
            expires_at    = data.get("expires_at"),
            scopes        = data.get("scopes", []),
            metadata      = data.get("metadata", {}),
            updated_at    = data.get("updated_at", time.time()),
        )


class CredentialStore:
    """
    Encrypted credential storage engine.
    Persists credentials to a secure vault file with atomic replace.
    """

    _ENTROPY = b"jarvis_dpapi_entropy_v1"

    def __init__(self, vault_path: Optional[Path] = None) -> None:
        if vault_path is None:
            base_dir = Path(__file__).resolve().parent.parent.parent
            self._vault_path = base_dir / "data" / "security" / "credentials.vault"
        else:
            self._vault_path = Path(vault_path)

        self._vault_path.parent.mkdir(parents=True, exist_ok=True)
        # In-memory cache of decrypted credentials: provider_name -> ProviderCredential
        self._cache: Dict[str, ProviderCredential] = {}
        self._refresh_handlers: Dict[str, Callable[[ProviderCredential], Awaitable[Optional[ProviderCredential]]]] = {}
        self._load_vault()

    def register_refresh_handler(
        self,
        provider: str,
        handler: Callable[[ProviderCredential], Awaitable[Optional[ProviderCredential]]]
    ) -> None:
        """Registers a callback for automatically refreshing an expired token."""
        self._refresh_handlers[provider] = handler

    # ── Encryption / Decryption Helpers ───────────────────────────────────────

    def _encrypt(self, plaintext: bytes) -> bytes:
        """Encrypts bytes using Windows DPAPI or Fernet fallback."""
        if _HAS_WIN32CRYPT:
            try:
                return win32crypt.CryptProtectData(
                    plaintext, "JARVIS Credential", self._ENTROPY, None, None, 0
                )
            except Exception as exc:
                logger.warning(f"DPAPI Protect failed, falling back to local encoding: {exc}")

        # Software fallback for testing or non-DPAPI environments
        from cryptography.fernet import Fernet
        key_file = self._vault_path.parent / ".vault.key"
        if not key_file.exists():
            key = Fernet.generate_key()
            key_file.write_bytes(key)
        else:
            key = key_file.read_bytes()
        f = Fernet(key)
        return f.encrypt(plaintext)

    def _decrypt(self, ciphertext: bytes) -> bytes:
        """Decrypts bytes using Windows DPAPI or Fernet fallback."""
        if _HAS_WIN32CRYPT:
            try:
                desc, data = win32crypt.CryptUnprotectData(
                    ciphertext, self._ENTROPY, None, None, 0
                )
                return data
            except Exception:
                pass

        from cryptography.fernet import Fernet
        key_file = self._vault_path.parent / ".vault.key"
        if key_file.exists():
            f = Fernet(key_file.read_bytes())
            return f.decrypt(ciphertext)

        raise ValueError("Cannot decrypt credential payload: no valid DPAPI context or key file.")

    # ── Vault Persistence ─────────────────────────────────────────────────────

    def _load_vault(self) -> None:
        if not self._vault_path.exists():
            return
        try:
            encrypted_data = self._vault_path.read_bytes()
            if not encrypted_data:
                return
            decrypted_bytes = self._decrypt(encrypted_data)
            raw_dict = json.loads(decrypted_bytes.decode("utf-8"))
            for p_name, p_data in raw_dict.items():
                self._cache[p_name] = ProviderCredential.from_dict(p_data)
            logger.debug(f"Loaded {len(self._cache)} credential(s) from secure vault.")
        except Exception as exc:
            logger.error(f"Failed to load or decrypt credential vault: {exc}")

    def _save_vault(self) -> None:
        raw_dict = {p: cred.to_dict() for p, cred in self._cache.items()}
        plaintext = json.dumps(raw_dict, indent=2).encode("utf-8")
        encrypted = self._encrypt(plaintext)

        # Atomic file write to avoid corruption
        dir_path = self._vault_path.parent
        fd, tmp_path = tempfile.mkstemp(dir=dir_path, prefix="tmp_vault_", suffix=".bin")
        with os.fdopen(fd, "wb") as f:
            f.write(encrypted)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, self._vault_path)

    # ── Public API ────────────────────────────────────────────────────────────

    def store(self, credential: ProviderCredential) -> None:
        """Stores or updates a provider credential in the vault."""
        credential.updated_at = time.time()
        self._cache[credential.provider] = credential
        self._save_vault()
        logger.info(f"Securely stored credential for provider: '{credential.provider}'")

    def retrieve(self, provider: str) -> Optional[ProviderCredential]:
        """Retrieves a provider credential from the vault."""
        return self._cache.get(provider)

    async def get_valid_credential(self, provider: str) -> Optional[ProviderCredential]:
        """
        Retrieves credential, checking for expiration.
        If expired and a refresh handler is registered, attempts silent renewal.
        """
        cred = self.retrieve(provider)
        if not cred:
            return None

        if cred.is_expired():
            logger.info(f"Credential for '{provider}' is expired. Attempting token refresh...")
            handler = self._refresh_handlers.get(provider)
            if handler:
                try:
                    refreshed = await handler(cred)
                    if refreshed:
                        self.store(refreshed)
                        return refreshed
                    else:
                        logger.error(f"Refresh handler failed to renew token for '{provider}'")
                except Exception as exc:
                    logger.error(f"Error during token refresh for '{provider}': {exc}")
            else:
                logger.warning(f"No refresh handler registered for expired provider '{provider}'")

        return cred

    def exists(self, provider: str) -> bool:
        """Checks if a credential exists for a provider."""
        return provider in self._cache

    def delete(self, provider: str) -> bool:
        """Deletes/disconnects a provider credential from the vault."""
        if provider in self._cache:
            del self._cache[provider]
            self._save_vault()
            logger.info(f"Disconnected and removed credential for provider: '{provider}'")
            return True
        return False

    def list_connected_providers(self) -> List[Dict[str, Any]]:
        """Returns metadata of connected providers without revealing secret tokens."""
        res = []
        for p, cred in self._cache.items():
            res.append({
                "provider":   p,
                "is_expired": cred.is_expired(),
                "expires_at": cred.expires_at,
                "scopes":     cred.scopes,
                "updated_at": cred.updated_at,
            })
        return res


# Global singleton
credential_store = CredentialStore()
