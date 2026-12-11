"""
jarvis/core/agent_config.py
────────────────────────────
Configuration for the JARVIS Agent Core.
Env prefix: JARVIS_AGENT_

Example .env additions:
    JARVIS_AGENT_GROQ_MODEL=llama-3.3-70b-versatile
    JARVIS_AGENT_USER_NAME=sir
    JARVIS_AGENT_ALLOWED_DIRS=["~/Desktop","~/Documents","~/Projects"]
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent


class AgentConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_prefix="JARVIS_AGENT_",
        extra="ignore",
    )

    # ── LLM ───────────────────────────────────────────────────────────────────
    llm_engine: str = Field(
        "groq",
        description="groq | mistral | hybrid  (hybrid = Groq first, Mistral on failure)",
    )
    # Groq — primary. Best tool-calling model as of 2025.
    groq_api_key: str = Field("", description="Reuses JARVIS_GROQ_API_KEY if not set separately")
    groq_model: str = Field(
        "llama-3.3-70b-versatile",
        description="Groq model for agent reasoning. "
                    "llama-3.3-70b-versatile supports parallel tool calls.",
    )
    # Mistral — fallback
    mistral_api_key: str = ""
    mistral_model: str = Field(
        "mistral-large-latest",
        description="Mistral model for fallback. mistral-large-latest supports function calling.",
    )
    # Gemini
    gemini_api_key: Optional[str] = Field(
        None,
        validation_alias=AliasChoices("JARVIS_AGENT_GEMINI_API_KEY", "GEMINI_API_KEY"),
        description="Gemini API key (reads JARVIS_AGENT_GEMINI_API_KEY or GEMINI_API_KEY).",
    )
    gemini_model: str = Field(
        "gemini-3.5-flash-lite",
        validation_alias=AliasChoices("JARVIS_AGENT_GEMINI_MODEL", "GEMINI_MODEL"),
        description="Default Gemini model.",
    )

    # ── Response behaviour ────────────────────────────────────────────────────
    max_tokens: int = Field(
        512,
        description=(
            "Max tokens per LLM response. Keep low — responses are spoken aloud. "
            "Agent will offer to elaborate for complex answers."
        ),
    )
    temperature: float = Field(0.7, ge=0.0, le=1.0)
    max_tool_turns: int = Field(
        5,
        description="Max tool-calling rounds per user message before forcing a text answer.",
    )
    history_turns: int = Field(
        10,
        description="Number of conversation turns to keep in the LLM context window.",
    )

    # ── Persona ────────────────────────────────────────────────────────────────
    user_name: str = Field(
        "sir",
        description="How JARVIS addresses the user. Change to your name if preferred.",
    )
    user_domain: str = Field(
        "cybersecurity research and Python development",
        description="User's primary domain — injected into the system prompt for context.",
    )

    # ── File security ─────────────────────────────────────────────────────────
    allowed_dirs: List[str] = Field(
        default=[
            "~/Desktop",
            "~/Documents",
            "~/Downloads",
            "~/Pictures",
            "~/Videos",
            "~/Music",
            "~/Projects",
        ],
        description=(
            "Directories the file tools can read from and write to. "
            "Paths are expanded (~ → user home) and resolved to absolute paths."
        ),
    )

    # ── Command security ──────────────────────────────────────────────────────
    require_cmd_confirmation: bool = Field(
        True,
        description=(
            "Require WebSocket confirmation from the user before executing shell commands. "
            "The UI shows a dialog; the user approves or denies within confirm_timeout_s."
        ),
    )
    confirm_timeout_s: float = Field(30.0, description="Seconds to wait for user confirmation")
    blocked_cmd_patterns: List[str] = Field(
        default=[
            "rm -rf", "rmdir /s", "del /f /s /q",
            "format ", "mkfs", "dd if=",
            ":(){ :|:& };:",  # fork bomb
            "reg delete", "bcdedit",
        ],
        description="Shell command substrings that are always blocked.",
    )

    # ── Web search ────────────────────────────────────────────────────────────
    web_search_max_results: int = Field(5, description="Max DuckDuckGo results per query")

    # ── Validators ────────────────────────────────────────────────────────────
    @field_validator("allowed_dirs", "blocked_cmd_patterns", mode="before")
    @classmethod
    def _parse_list(cls, v):
        if isinstance(v, str):
            try:
                return json.loads(v)
            except json.JSONDecodeError:
                return [x.strip() for x in v.split(",")]
        return v

    # ── Deterministic Credential Precedence ─────────────────────────────────────
    @property
    def effective_groq_api_key(self) -> str:
        """
        Deterministic precedence for Groq API credential:
        1. Explicit JARVIS_AGENT_GROQ_API_KEY (from env or init)
        2. Legacy JARVIS_GROQ_API_KEY (from env)
        3. Config file / .env fallback via VoiceConfig
        4. Empty string (unavailable / unconfigured)
        """
        if self.groq_api_key:
            return self.groq_api_key.strip()
        import os
        legacy = os.getenv("JARVIS_GROQ_API_KEY", "").strip()
        if legacy:
            return legacy
        try:
            from jarvis.core.config import get_config
            cfg = get_config()
            if getattr(cfg, "groq_api_key", ""):
                return cfg.groq_api_key.strip()
        except Exception:
            pass
        return ""

    @property
    def effective_mistral_api_key(self) -> str:
        """
        Deterministic precedence for Mistral API credential:
        1. Explicit JARVIS_AGENT_MISTRAL_API_KEY (from env or init)
        2. Legacy JARVIS_MISTRAL_API_KEY (from env)
        3. Empty string (unavailable / unconfigured)
        """
        if self.mistral_api_key:
            return self.mistral_api_key.strip()
        import os
        legacy = os.getenv("JARVIS_MISTRAL_API_KEY", "").strip()
        if legacy:
            return legacy
        return ""

    def get_credential_diagnostics(self) -> dict[str, str]:
        """
        Safe runtime configuration diagnostic.
        Returns safe string representations: PRESENT, UNCONFIGURED, or UNAVAILABLE.
        NEVER returns or exposes the raw secret key.
        """
        groq_state = "PRESENT" if bool(self.effective_groq_api_key) else "UNCONFIGURED"
        mistral_state = "PRESENT" if bool(self.effective_mistral_api_key) else "UNCONFIGURED"

        engine = self.llm_engine.lower()
        if engine == "groq":
            provider_state = "AVAILABLE" if groq_state == "PRESENT" else "UNCONFIGURED"
            active_model = self.groq_model
            active_cred = groq_state
        elif engine == "mistral":
            provider_state = "AVAILABLE" if mistral_state == "PRESENT" else "UNCONFIGURED"
            active_model = self.mistral_model
            active_cred = mistral_state
        elif engine == "hybrid":
            if groq_state == "PRESENT" and mistral_state == "PRESENT":
                provider_state = "AVAILABLE"
            elif groq_state == "PRESENT" or mistral_state == "PRESENT":
                provider_state = "AVAILABLE (DEGRADED)"
            else:
                provider_state = "UNCONFIGURED"
            active_model = f"{self.groq_model} -> {self.mistral_model}"
            active_cred = f"Groq:{groq_state},Mistral:{mistral_state}"
        else:
            provider_state = "UNAVAILABLE"
            active_model = "unknown"
            active_cred = "UNCONFIGURED"

        return {
            "llm_engine": self.llm_engine,
            "provider_status": provider_state,
            "active_model": active_model,
            "groq_credential": groq_state,
            "mistral_credential": mistral_state,
            "active_credential": active_cred,
        }


_agent_cfg: Optional[AgentConfig] = None


def get_agent_config(reload: bool = False) -> AgentConfig:
    global _agent_cfg
    if _agent_cfg is None or reload:
        _agent_cfg = AgentConfig()
    return _agent_cfg
