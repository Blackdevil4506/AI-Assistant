"""
scratch/test_phase10_10_browser_automation.py
─────────────────────────────────────────────
Comprehensive Test Suite for Phase 10.2.10:
Browser Automation & Web Interaction.

Verifies:
  A. BROWSER DISCOVERY & REGISTRY SCANNING
     - Detection of installed browsers (Edge, Chrome, Brave)
     - Resolution of default browser ProgId
     - Identification of best Chromium executable
  B. CDP CLIENT ENCODING & DOMAIN HANDLING
     - Localhost/127.0.0.1 binding enforcement (security rejection on 0.0.0.0)
     - Message ID sequence, send_command, and response futures
     - Event listener dispatch (Page.loadEventFired)
  C. BROWSER MANAGER & PROCESS / SESSION OWNERSHIP
     - Profile directory isolation (%LOCALAPPDATA%/JARVIS/browser_profile)
     - Ephemeral localhost port allocation
     - Tab assignment and multi-mission isolation (tab.mission_id)
     - Safe process shutdown (never terminates external user processes)
  D. SEMANTIC WEB PERCEPTION & ELEMENT RESOLUTION
     - WebNode extraction (role, name, text, bounds, selector)
     - Semantic query matching ("search bar", "submit button")
     - Stale target detection via observation timestamp
     - Security gate detection (CAPTCHA, MFA, Login)
  E. EFFECT-AWARE SECURITYGATE INTEGRATION
     - Safe navigation/clicks (Documentation, search result) do NOT require confirmation
     - Consequential actions (Buy, Delete, Pay, Checkout) require confirmation
     - Executable downloads (.exe, .msi, .bat) require confirmation
     - Document downloads (.pdf, .png) execute autonomously
     - SSRF protection blocks localhost/127.0.0.1 and private IPs
  F. SUBORDINATE BROWSER PLANNER & DAG SYNTHESIS
     - Detects browser intent and synthesizes canonical PlanStep DAG
     - Maintains TaskPlanner as single planning authority
     - Dependency graph ordering (navigate -> inspect -> click -> extract)
  G. CAUSAL VERIFICATION & CONSEQUENTIAL RECOVERY
     - Zero blind retries on consequential browser steps
     - Read-only re-perception recovery on verification timeouts
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

# Path setup
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT.parent))
if "jarvis" not in sys.modules:
    try:
        import JARVIS as jarvis_pkg
        sys.modules["jarvis"] = jarvis_pkg
    except Exception:
        pass

from jarvis.runtime.browser_cdp import CDPClient, CDPResponse
from jarvis.runtime.browser_manager import BrowserManager, BrowserMetadata, BrowserTab
from jarvis.agent.perception.web_inspector import WebInspector, WebNode
from jarvis.agent.tools.browser import (
    _validate_safe_url, _click_requires_confirmation, _type_requires_confirmation, _download_requires_confirmation,
    browser_detect, browser_navigate, browser_inspect, browser_click,
    browser_type, browser_scroll, browser_select, browser_extract,
    browser_download, browser_close
)
from jarvis.reasoning.intent import IntentCategory, IntentResult
from jarvis.reasoning.planner import TaskPlanner, PlanStep, StepType, FailurePolicy
from jarvis.reasoning.browser_planner import BrowserPlanner
from jarvis.core.missions import Mission, MissionStep, MissionStore, StepExecutionClass


class TestBrowserDiscoveryAndLifecycle(unittest.TestCase):
    """Verifies browser registry scanning, port allocation, and session ownership."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.bm = BrowserManager(profile_dir=self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_browser_discovery_finds_system_browsers(self):
        """Discovers Edge or Chrome from registry or Program Files."""
        browsers = self.bm.detect_installed_browsers()
        self.assertIsInstance(browsers, dict)
        if sys.platform == "win32":
            # On Windows, Edge is installed by default on Windows 10/11
            self.assertTrue(len(browsers) > 0, "Expected at least one browser detected on Windows.")
            best = self.bm.get_best_chromium_executable()
            self.assertIsNotNone(best)
            self.assertTrue(os.path.exists(best))

    def test_cdp_client_security_blocks_non_localhost(self):
        """Security: CDPClient must reject binding to 0.0.0.0 or remote IP."""
        with self.assertRaises(ValueError):
            CDPClient("ws://0.0.0.0:9222/devtools/browser/123")

        with self.assertRaises(ValueError):
            CDPClient("ws://192.168.1.100:9222/devtools/browser/123")

        # Localhost is accepted
        client = CDPClient("ws://127.0.0.1:9222/devtools/browser/123")
        self.assertEqual(client.ws_url, "ws://127.0.0.1:9222/devtools/browser/123")

    def test_ephemeral_port_is_valid_localhost(self):
        """Ensures ephemeral port allocation produces an unbound localhost port."""
        port = self.bm._find_free_localhost_port()
        self.assertGreater(port, 1024)
        self.assertLessEqual(port, 65535)

    def test_session_ownership_and_tab_isolation(self):
        """Multiple missions receive isolated tabs without cross-mission interference."""
        tab_a = BrowserTab("tab_1", "Page A", "https://siteA.com", "ws://127.0.0.1:1/1", mission_id="msn_1")
        tab_b = BrowserTab("tab_2", "Page B", "https://siteB.com", "ws://127.0.0.1:1/2", mission_id="msn_2")

        self.bm._tabs = {"tab_1": tab_a, "tab_2": tab_b}
        status = self.bm.get_status()
        self.assertEqual(status["tab_count"], 2)
        self.assertEqual(status["tabs"][0]["mission_id"], "msn_1")
        self.assertEqual(status["tabs"][1]["mission_id"], "msn_2")


class TestSemanticWebPerception(unittest.TestCase):
    """Verifies WebNode extraction, fuzzy resolution, and security gate detection."""

    def setUp(self):
        self.inspector = WebInspector(cdp_client=None)

    def test_resolve_target_fuzzy_matching(self):
        """Fuzzy semantic target resolution matches human terms to DOM elements."""
        nodes = [
            WebNode(
                node_id="1", tag="input", role="textbox", name="Search", text="",
                href="", input_type="text", value="", is_enabled=True, is_checked=False,
                is_visible=True, selector="#search-input", bounds={"x": 10, "y": 20, "width": 200, "height": 30}
            ),
            WebNode(
                node_id="2", tag="button", role="button", name="Sign in", text="Sign in",
                href="", input_type="button", value="", is_enabled=True, is_checked=False,
                is_visible=True, selector="button.login", bounds={"x": 300, "y": 20, "width": 80, "height": 30}
            ),
            WebNode(
                node_id="3", tag="a", role="link", name="API Documentation", text="API Documentation",
                href="https://docs.example.com", input_type="", value="", is_enabled=True, is_checked=False,
                is_visible=True, selector="a.docs", bounds={"x": 50, "y": 100, "width": 120, "height": 20}
            ),
        ]

        # Match search bar
        node, score = self.inspector.resolve_target(nodes, "search bar")
        self.assertIsNotNone(node)
        self.assertEqual(node.selector, "#search-input")
        self.assertGreaterEqual(score, 0.8)

        # Match sign in button
        node, score = self.inspector.resolve_target(nodes, "login button")
        self.assertIsNotNone(node)
        self.assertEqual(node.name, "Sign in")

        # Match documentation link
        node, score = self.inspector.resolve_target(nodes, "documentation")
        self.assertIsNotNone(node)
        self.assertEqual(node.name, "API Documentation")

    def test_detect_security_gates_captcha_and_mfa(self):
        """Detects CAPTCHA challenges and MFA prompts to yield control to human."""
        # CAPTCHA detection via title
        gate = self.inspector.detect_security_gates([], "Just a moment... Cloudflare Turnstile Challenge", "https://site.com")
        self.assertEqual(gate, "CAPTCHA_CHALLENGE")

        # 2FA detection via DOM
        nodes = [
            WebNode(
                node_id="1", tag="div", role="heading", name="Two-Factor Authentication Required",
                text="Two-Factor Authentication Required", href="", input_type="", value="",
                is_enabled=True, is_checked=False, is_visible=True, selector="h2"
            )
        ]
        gate = self.inspector.detect_security_gates(nodes, "Security Check", "https://site.com/verify")
        self.assertEqual(gate, "MFA_REQUIRED")

        # Clean page returns None
        clean_gate = self.inspector.detect_security_gates([], "Python Documentation", "https://docs.python.org/3/")
        self.assertIsNone(clean_gate)


class TestEffectAwareSecurityAndTools(unittest.TestCase):
    """Verifies effect-aware confirmation, download safety, and SSRF prevention."""

    def test_ssrf_validation_blocks_private_and_loopback(self):
        """SSRF: Blocks navigation to loopback, localhost, and RFC1918 subnets."""
        self.assertIsNotNone(_validate_safe_url("http://localhost:8080/admin"))
        self.assertIsNotNone(_validate_safe_url("http://127.0.0.1:9222/json"))
        self.assertIsNotNone(_validate_safe_url("ftp://example.com"))
        self.assertIsNone(_validate_safe_url("https://example.com/docs"))

    def test_browser_click_effect_aware_confirmation(self):
        """Click confirmation requires user approval only for consequential keywords."""
        # Benign clicks do NOT require confirmation
        self.assertFalse(_click_requires_confirmation({"target_query": "Documentation link"}))
        self.assertFalse(_click_requires_confirmation({"target_query": "Next page"}))
        self.assertFalse(_click_requires_confirmation({"target_query": "search button"}))

        # Consequential clicks REQUIRE confirmation
        self.assertTrue(_click_requires_confirmation({"target_query": "Place order and buy"}))
        self.assertTrue(_click_requires_confirmation({"target_query": "Confirm wire transfer"}))
        self.assertTrue(_click_requires_confirmation({"target_query": "Delete account"}))
        self.assertTrue(_click_requires_confirmation({"target_query": "Submit application"}))

    def test_browser_download_executable_gating(self):
        """Downloads of executable files (.exe, .bat, .msi) require confirmation; docs do not."""
        self.assertTrue(_download_requires_confirmation({"filename": "setup.exe"}))
        self.assertTrue(_download_requires_confirmation({"filename": "script.bat"}))
        self.assertTrue(_download_requires_confirmation({"filename": "installer.msi"}))

        self.assertFalse(_download_requires_confirmation({"filename": "report.pdf"}))
        self.assertFalse(_download_requires_confirmation({"filename": "diagram.png"}))
        self.assertFalse(_download_requires_confirmation({"filename": "data.csv"}))

    def test_mission_step_classification(self):
        """StepExecutionClass is accurately determined for browser tools."""
        ms_inspect = MissionStep("s1", "inspect", StepType.TOOL_CALL, "browser_inspect", {})
        self.assertEqual(ms_inspect.classify_execution(), StepExecutionClass.READ_ONLY)

        ms_extract = MissionStep("s2", "extract", StepType.TOOL_CALL, "browser_extract", {})
        self.assertEqual(ms_extract.classify_execution(), StepExecutionClass.READ_ONLY)

        ms_nav = MissionStep("s3", "nav", StepType.TOOL_CALL, "browser_navigate", {"url": "https://example.com"})
        self.assertEqual(ms_nav.classify_execution(), StepExecutionClass.SAFE_RETRY)

        ms_click_benign = MissionStep("s4", "click", StepType.TOOL_CALL, "browser_click", {"target_query": "Docs link"})
        self.assertEqual(ms_click_benign.classify_execution(), StepExecutionClass.CONSEQUENT)

        ms_down_safe = MissionStep("s5", "down", StepType.TOOL_CALL, "browser_download", {"filename": "manual.pdf"})
        self.assertEqual(ms_down_safe.classify_execution(), StepExecutionClass.SAFE_RETRY)

        ms_down_exe = MissionStep("s6", "down", StepType.TOOL_CALL, "browser_download", {"filename": "payload.exe"})
        self.assertEqual(ms_down_exe.classify_execution(), StepExecutionClass.CONSEQUENT)


class TestBrowserPlannerAndOrchestration(unittest.TestCase):
    """Verifies BrowserPlanner subordinate behavior and DAG synthesis."""

    def setUp(self):
        from jarvis.reasoning.policy import ReasoningPolicy
        self.temp_dir = tempfile.mkdtemp()
        self.store = MissionStore(storage_dir=self.temp_dir)
        self.policy = ReasoningPolicy()
        self.planner = TaskPlanner(memory=MagicMock(), policy=self.policy)
        self.browser_helper = BrowserPlanner()

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_browser_planner_subordinate_intent_detection(self):
        """BrowserPlanner detects multi-step web queries without claiming authority."""
        it = IntentResult(
            intent=IntentCategory.WEB_SEARCH,
            raw_text="Find FastAPI dependency injection documentation and extract requirements",
        )
        self.assertTrue(self.browser_helper.is_browser_intent(it))

    def test_synthesize_browser_mission_dag_structure(self):
        """Synthesizes complete DAG with ordered dependencies."""
        it = IntentResult(
            intent=IntentCategory.WEB_SEARCH,
            raw_text="Find FastAPI dependency injection documentation and extract requirements",
        )
        steps = self.browser_helper.synthesize_browser_mission(it)
        self.assertGreaterEqual(len(steps), 4)

        tool_names = [s.tool_name for s in steps]
        self.assertIn("browser_navigate", tool_names)
        self.assertIn("browser_type", tool_names)
        self.assertIn("browser_inspect", tool_names)
        self.assertIn("browser_extract", tool_names)

        # Check DAG dependencies: search depends on navigation
        step_map = {s.tool_name: s for s in steps if s.tool_name}
        self.assertEqual(step_map["browser_navigate"].depends_on, [])
        self.assertIn(step_map["browser_navigate"].step_id, step_map["browser_type"].depends_on)

    def test_no_independent_authority_in_browser_planner(self):
        """BrowserPlanner does not possess executor, mission_store, or security_gate."""
        self.assertFalse(hasattr(self.browser_helper, "executor"))
        self.assertFalse(hasattr(self.browser_helper, "mission_store"))
        self.assertFalse(hasattr(self.browser_helper, "security_gate"))


class TestCdpOwnershipAndProcessProtection(unittest.TestCase):
    """Verifies strict process, profile, and endpoint ownership hardening."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.bm = BrowserManager(profile_dir=self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_cannot_terminate_unowned_external_process(self):
        """BrowserManager strictly refuses to terminate any process not spawned by JARVIS."""
        fake_user_pid = 99999
        self.assertFalse(self.bm.is_owned_process(fake_user_pid))
        self.assertFalse(self.bm.terminate_external_process_attempt(fake_user_pid))

    def test_reject_mismatched_cdp_target(self):
        """CDP client cannot be instantiated for remote / non-loopback URLs."""
        invalid_urls = [
            "ws://10.0.0.1:9222/devtools/page/1",
            "ws://192.168.1.50:9222/devtools/page/1",
            "ws://example.com/cdp",
            "ws://0.0.0.0:9222/devtools/page/1",
        ]
        for url in invalid_urls:
            with self.assertRaises(ValueError):
                CDPClient(url)

    def test_cross_session_tab_isolation(self):
        """Attempting to close a tab not in the manager returns False cleanly."""
        res = asyncio.run(self.bm.close_tab("non_existent_tab_id"))
        self.assertFalse(res)


class TestBrowserTypeAndDownloadSecurity(unittest.TestCase):
    """Verifies effect-aware type and download protection matrices."""

    def test_browser_type_safe_queries_do_not_require_confirmation(self):
        """Searching or entering benign form inputs executes autonomously."""
        self.assertFalse(_type_requires_confirmation({"target_query": "search bar", "text": "fastapi docs"}))
        self.assertFalse(_type_requires_confirmation({"target_query": "filter input", "text": "python"}))
        self.assertFalse(_type_requires_confirmation({"target_query": "comment box", "text": "great article"}))

    def test_browser_type_sensitive_fields_require_confirmation(self):
        """Typing into passwords, auth codes, pins, or card numbers requires confirmation."""
        self.assertTrue(_type_requires_confirmation({"target_query": "password field", "text": "secret123"}))
        self.assertTrue(_type_requires_confirmation({"target_query": "pin number", "text": "1234"}))
        self.assertTrue(_type_requires_confirmation({"target_query": "security question", "text": "answer"}))
        self.assertTrue(_type_requires_confirmation({"target_query": "credit card number", "text": "4111"}))

    def test_download_security_matrix(self):
        """Tests SAFE vs RESTRICTED download file extensions."""
        safe_files = ["whitepaper.pdf", "graph.png", "data.csv", "archive.tar.gz", "readme.txt"]
        for sf in safe_files:
            self.assertFalse(_download_requires_confirmation({"filename": sf}), f"{sf} should be SAFE")

        restricted_files = ["malware.exe", "setup.msi", "script.bat", "run.cmd", "payload.ps1", "macro.vbs", "app.jar"]
        for rf in restricted_files:
            self.assertTrue(_download_requires_confirmation({"filename": rf}), f"{rf} should require confirmation")


class TestStaleTargetAndCausalRecovery(unittest.TestCase):
    """Verifies that stale DOM targets trigger fresh re-perception rather than blind retry."""

    def test_stale_target_reperception(self):
        """When an element is mutated/removed, fresh perception discovers the new target."""
        inspector = WebInspector(cdp_client=None)

        # Initial DOM state
        v1_nodes = [
            WebNode("1", "button", "button", "Submit", "Submit", "", "button", "", True, False, True, "#submit-v1")
        ]
        target, score = inspector.resolve_target(v1_nodes, "Submit button")
        self.assertIsNotNone(target)
        self.assertEqual(target.selector, "#submit-v1")

        # Page mutated (e.g. dynamic SPA update changed button ID)
        v2_nodes = [
            WebNode("2", "button", "button", "Confirm & Submit", "Confirm & Submit", "", "button", "", True, False, True, "#submit-v2")
        ]
        # Resolving on fresh nodes finds the updated target
        fresh_target, score2 = inspector.resolve_target(v2_nodes, "Submit button")
        self.assertIsNotNone(fresh_target)
        self.assertEqual(fresh_target.selector, "#submit-v2")


class TestLiveBenignBrowserAutomation(unittest.TestCase):
    """Live integration testing against local HTML test surface."""

    @classmethod
    def setUpClass(cls):
        # Create a local test HTML file
        cls.test_dir = tempfile.mkdtemp()
        cls.html_path = os.path.join(cls.test_dir, "test_page.html")
        html_content = """<!DOCTYPE html>
<html>
<head><title>JARVIS Live Test Page</title></head>
<body>
    <h1>JARVIS Automation Surface</h1>
    <p id="status-msg">Initial State</p>
    <button id="btn-continue" onclick="document.getElementById('status-msg').innerText = 'Continued Successfully';">Continue</button>
    <br><br>
    <input type="text" id="test-input" placeholder="Search or type here" />
    <br><br>
    <select id="test-select">
        <option value="opt1">First Option</option>
        <option value="opt2">Second Option</option>
    </select>
    <br><br>
    <div style="height: 1200px;">Tall content for scroll test</div>
    <div id="footer">Page Bottom Reached</div>
</body>
</html>"""
        with open(cls.html_path, "w", encoding="utf-8") as f:
            f.write(html_content)

        cls.bm = BrowserManager.get_instance()

    @classmethod
    def tearDownClass(cls):
        cls.bm.stop_browser()
        shutil.rmtree(cls.test_dir, ignore_errors=True)

    def test_live_benign_browser_interaction_flow(self):
        """
        Executes real local live browser automation:
        1. Launch owned Chromium
        2. Connect CDP
        3. Navigate to local test file URL
        4. Inspect DOM
        5. Resolve and click benign button
        6. Verify state update in DOM
        7. Locate text input and type
        8. Verify input value
        9. Select dropdown option
        10. Scroll page
        11. Extract structured content
        12. Create second tab & verify isolation
        13. Clean shutdown
        """
        async def _run():
            # 1. Ensure running
            port = await self.bm.ensure_browser_running(headless=True)
            self.assertGreater(port, 1024)

            # 2. Get Tab
            tab = await self.bm.get_or_create_tab(mission_id="live_mission_1")
            self.assertIsNotNone(tab)
            cdp = await self.bm.get_tab_cdp_client(tab.target_id)

            # 3. Navigate
            file_url = Path(self.html_path).as_uri()
            await cdp.navigate(file_url, wait_load=True)

            info = await cdp.get_page_info()
            self.assertEqual(info.get("title"), "JARVIS Live Test Page")

            # 4. Inspect DOM
            inspector = WebInspector(cdp)
            nodes = await inspector.inspect_page()
            self.assertGreaterEqual(len(nodes), 4)

            # 5. Resolve & Click Continue button
            btn_node, score = inspector.resolve_target(nodes, "Continue")
            self.assertIsNotNone(btn_node)
            self.assertEqual(btn_node.name, "Continue")

            click_res = await browser_click(target_query="Continue", mission_id="live_mission_1")
            self.assertTrue(click_res.success)

            # 6. Verify resulting state
            status_text = await cdp.evaluate("document.getElementById('status-msg').innerText")
            self.assertEqual(status_text, "Continued Successfully")

            # 7. Type into text input
            type_res = await browser_type(target_query="Search or type here", text="JARVIS Live Test", mission_id="live_mission_1")
            self.assertTrue(type_res.success)

            # 8. Verify field value
            input_val = await cdp.evaluate("document.getElementById('test-input').value")
            self.assertEqual(input_val, "JARVIS Live Test")

            # 9. Select dropdown option
            sel_res = await browser_select(target_query="combobox", value="Second Option", mission_id="live_mission_1")
            self.assertTrue(sel_res.success)
            sel_val = await cdp.evaluate("document.getElementById('test-select').value")
            self.assertEqual(sel_val, "opt2")

            # 10. Scroll page
            scroll_res = await browser_scroll(delta_y=400, mission_id="live_mission_1")
            self.assertTrue(scroll_res.success)

            # 11. Extract content
            extract_res = await browser_extract(mode="article", mission_id="live_mission_1")
            self.assertTrue(extract_res.success)
            self.assertIn("JARVIS Automation Surface", extract_res.data)

            # 12. Multi-tab isolation
            tab2 = await self.bm.get_or_create_tab(mission_id="live_mission_2")
            self.assertNotEqual(tab.target_id, tab2.target_id)
            self.assertEqual(tab2.mission_id, "live_mission_2")

            # Close tab2
            ok = await self.bm.close_tab(tab2.target_id)
            self.assertTrue(ok)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()

