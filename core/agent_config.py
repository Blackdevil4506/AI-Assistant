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

from pydantic import Field, field_validator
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


_agent_cfg: Optional[AgentConfig] = None


def get_agent_config() -> AgentConfig:
    global _agent_cfg
    if _agent_cfg is None:
        _agent_cfg = AgentConfig()
    return _agent_cfg
