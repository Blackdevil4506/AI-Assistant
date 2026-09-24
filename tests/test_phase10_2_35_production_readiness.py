"""
tests/test_phase10_2_35_production_readiness.py
Phase 10.2.35 -- Final Production Readiness & Project Closure Verification Suite
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import MagicMock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT.parent))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(PROJECT_ROOT.name)

import jarvis.agent.tools  # noqa: E402 -- registers all 67 tools

from jarvis.agent.tools.registry import canonical_tools, CANONICAL_TOOL_NAMES
from jarvis.core.agent_config import get_agent_config
from jarvis.core.capabilities import CapabilityReport, CapabilityState, get_system_health, probe_all_capabilities
from jarvis.voice.stt import build_stt_engine, STTEngine
from jarvis.voice.tts import build_tts_engine, TTSEngine


class TestProductionReadiness(unittest.TestCase):
    """Verifies all production readiness criteria, health probing, and zero leakage."""

    def test_01_system_health_clean_readiness(self):
        """Verifies get_system_health reports all subsystems ready with exactly 67 tools."""
        health = get_system_health()
        self.assertEqual(health["status"], "HEALTHY")
        self.assertEqual(health["canonical_tool_count"], 67)
        self.assertTrue(health["tool_count_invariant_met"])

        subsystems = health["subsystems"]
        self.assertIn("AgentCore", subsystems)
        self.assertEqual(subsystems["AgentCore"], "READY")
        self.assertIn("Dispatcher", subsystems)
        self.assertEqual(subsystems["Dispatcher"], "READY")
        self.assertIn("Tools", subsystems)
        self.assertEqual(subsystems["Tools"], "READY (67)")
        self.assertIn("VoicePipeline", subsystems)
        self.assertEqual(subsystems["VoicePipeline"], "READY")

    def test_02_capability_probe_resilience(self):
        """Verifies probe_all_capabilities returns valid typed reports without exception."""
        probes = probe_all_capabilities()
        self.assertIsInstance(probes, dict)
        for name in ("web_search", "edge_tts", "pyttsx3", "agent_llm", "memory"):
            self.assertIn(name, probes)
            report = probes[name]
            self.assertIsInstance(report, CapabilityReport)
            self.assertIsInstance(report.state, CapabilityState)
            self.assertIsInstance(report.details, str)

    def test_03_credential_safe_diagnostics(self):
        """Verifies that no secrets or API keys are exposed in configuration diagnostics."""
        cfg = get_agent_config(reload=True)
        diag = cfg.get_credential_diagnostics()
        self.assertIn(diag["groq_credential"], ("PRESENT", "UNCONFIGURED"))
        self.assertIn(diag["mistral_credential"], ("PRESENT", "UNCONFIGURED"))
        for key, val in diag.items():
            s_val = str(val)
            self.assertFalse(s_val.startswith("gsk_"), f"Credential leaked in key '{key}'")
            self.assertFalse(s_val.startswith("sk-"), f"Credential leaked in key '{key}'")

    def test_04_stt_fallback_chain_construction(self):
        """Verifies STT engine builds cleanly into an active STTEngine under any configuration."""
        mock_cfg = MagicMock()
        mock_cfg.stt_engine = "hybrid"
        mock_cfg.groq_api_key = ""
        mock_cfg.groq_stt_model = "whisper-large-v3"
        mock_cfg.local_whisper_model = "base"
        mock_cfg.local_whisper_device = "cpu"
        mock_cfg.local_whisper_compute_type = "int8"

        stt = build_stt_engine(mock_cfg)
        self.assertIsInstance(stt, STTEngine)

    def test_05_tts_fallback_chain_construction(self):
        """Verifies TTS engine builds cleanly into an active TTSEngine under missing cloud keys."""
        mock_cfg = MagicMock()
        mock_cfg.tts_engine = "hybrid"
        mock_cfg.elevenlabs_api_key = ""
        mock_cfg.elevenlabs_voice_id = "test"
        mock_cfg.edge_voice = "en-GB-RyanNeural"
        mock_cfg.tts_rate = "+0%"
        mock_cfg.tts_pitch = "+0Hz"
        mock_cfg.tts_volume = "+0%"

        tts = build_tts_engine(mock_cfg)
        self.assertIsInstance(tts, TTSEngine)

    def test_06_ui_production_artifacts_present(self):
        """Verifies that the compiled UI production bundle exists and is populated."""
        dist_dir = PROJECT_ROOT / "ui" / "dist"
        self.assertTrue(dist_dir.exists(), f"Missing UI dist directory at {dist_dir}")
        index_html = dist_dir / "index.html"
        self.assertTrue(index_html.exists(), f"Missing index.html at {index_html}")
        self.assertGreater(index_html.stat().st_size, 1000)

        assets_dir = dist_dir / "assets"
        self.assertTrue(assets_dir.exists(), f"Missing assets directory at {assets_dir}")
        js_files = list(assets_dir.glob("*.js"))
        css_files = list(assets_dir.glob("*.css"))
        self.assertGreater(len(js_files), 0, "No compiled JS bundle found")
        self.assertGreater(len(css_files), 0, "No compiled CSS bundle found")

    def test_07_frozen_files_and_canonical_tools(self):
        """Verifies strict adherence to the 67 canonical tools and 7 frozen files invariants."""
        # 1. Canonical Tools == 67
        c_tools = canonical_tools()
        self.assertEqual(len(c_tools), 67, f"Expected 67 canonical tools, got {len(c_tools)}")
        self.assertEqual(len(CANONICAL_TOOL_NAMES), 67)

        # 2. Frozen Files zero diff
        frozen_files = [
            "ui/jarvis-core.html",
            "ui/public/jarvis-core.html",
            "ui/public/three.min.js",
            "ui/src/scripts/hologram_visualizer.js",
            "ui/presence.py",
            "voice/stt.py",
            "voice/wake_word.py",
        ]
        r = subprocess.run(
            ["git", "diff", "--name-only", "--"] + frozen_files,
            capture_output=True, text=True, cwd=str(PROJECT_ROOT),
        )
        if r.returncode == 0:
            changed = [l.strip() for l in r.stdout.strip().splitlines() if l.strip()]
            self.assertEqual(changed, [], f"Frozen files modified: {changed}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
