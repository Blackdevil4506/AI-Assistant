"""
Pytest configuration and environment isolation fixtures for JARVIS tests.
Prevents .env leakage and resets config singletons between tests.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "live: marks tests that hit live network/API endpoints")


def pytest_collection_modifyitems(config, items):
    if os.environ.get("JARVIS_LIVE_TESTS") == "1":
        return
    skip_live = pytest.mark.skip(reason="Live network test skipped (set JARVIS_LIVE_TESTS=1 to run)")
    for item in items:
        if "live_web_search" in item.name or item.get_closest_marker("live"):
            item.add_marker(skip_live)

_SECRET_SUBSTRINGS = (
    "GROQ",
    "GEMINI",
    "GOOGLE",
    "OPENAI",
    "MISTRAL",
    "ELEVENLABS",
    "PORCUPINE",
    "API_KEY",
)


@pytest.fixture(scope="session", autouse=True)
def _isolate_test_env():
    """Disable .env loading and strip provider keys unless JARVIS_LIVE_TESTS=1."""
    if os.environ.get("JARVIS_LIVE_TESTS") == "1":
        from dotenv import load_dotenv

        load_dotenv(dotenv_path=Path(__file__).resolve().parent.parent / ".env", override=False)
        yield
        return

    from core.agent_config import AgentConfig

    saved_env_file = AgentConfig.model_config.get("env_file")
    AgentConfig.model_config["env_file"] = None

    removed: dict[str, str] = {}
    for key in list(os.environ.keys()):
        if any(sub in key for sub in _SECRET_SUBSTRINGS):
            removed[key] = os.environ.pop(key)

    try:
        yield
    finally:
        AgentConfig.model_config["env_file"] = saved_env_file
        os.environ.update(removed)


@pytest.fixture(autouse=True)
def _reset_env_and_singletons():
    """Snapshot os.environ and reset config singletons after each test."""
    snapshot = os.environ.copy()
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(snapshot)

        for mod_prefix in ("core", "jarvis.core"):
            for mod_name, attr in (
                (f"{mod_prefix}.agent_config", "_agent_cfg"),
                (f"{mod_prefix}.api_config", "_api_config"),
                (f"{mod_prefix}.config", "_config"),
            ):
                mod = sys.modules.get(mod_name)
                if mod is not None and hasattr(mod, attr):
                    setattr(mod, attr, None)
