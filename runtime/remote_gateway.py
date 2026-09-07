"""
Remote Gateway Service for J.A.R.V.I.S.
Binds RemoteTransport to JARVIS Core:
- Handshake & Challenge-Response Authentication
- Session Management & Monotonic Sequence Checking
- Command Routing & Idempotency Enforcement
- Gated Remote Terminal Execution
- Durable Outbox Replay & Monotonic Client ACKs
- Disconnect & Revocation Cleanup
"""

from __future__ import annotations
import asyncio
import dataclasses
import datetime
import json
import logging
import time
from typing import Any, Dict, Optional, Set

from core.command_tracker import CommandRecord, CommandState, CommandTracker
from core.devices import DeviceIdentity, DeviceRegistry, DeviceRole
from core.distributed_events import (
    EventPriority,
    JARVISEventEnvelope,
    SecurityClassification,
    create_event,
)
from core.outbox import DurableOutboxStore
from core.pairing import PairingCeremonyManager
from core.sessions import RemoteSession, SessionManager
from core.transport import RemoteTransport, TransportPeer
from agent.tools.remote_terminal import SupervisedRemoteTerminal, TerminalReceipt
from runtime.lifecycle import HealthReport, ServiceModule, ServicePhase

logger = logging.getLogger("runtime.remote_gateway")


class RemoteGatewayService(ServiceModule):
    """
    JARVIS Core Remote Gateway Service.
    Acts as the secure multi-client bridge between distributed endpoints
    (Android phone, desktop HUD, tablet) and sovereign JARVIS Core.
    """

    name = "remote_gateway"
    depends_on = ["event_bus"]

    def __init__(
        self,
        transport: RemoteTransport,
        registry: DeviceRegistry,
        sessions: SessionManager,
        outbox: DurableOutboxStore,
        command_tracker: CommandTracker,
        terminal: SupervisedRemoteTerminal,
        bus: Any,
        pairing_manager: Optional[PairingCeremonyManager] = None,
        mission_store: Optional[Any] = None,
        agent_bridge: Optional[Any] = None
    ) -> None:
        self.transport = transport
        self.registry = registry
        self.sessions = sessions
        self.outbox = outbox
        self.command_tracker = command_tracker
        self.terminal = terminal
        self.bus = bus
        self.pairing_manager = pairing_manager or PairingCeremonyManager(registry)
        self.mission_store = mission_store
        self.agent_bridge = agent_bridge
        if self.agent_bridge and hasattr(self.agent_bridge, "set_gateway"):
            self.agent_bridge.set_gateway(self)

        self._active_peer_sessions: Dict[str, str] = {} # peer_id -> session_id
        self._session_peers: Dict[str, str] = {}        # session_id -> peer_id
        self._device_sequences: Dict[str, int] = {}     # device_id -> monotonic send sequence

    async def start(self) -> None:
        self.transport.register_message_handler(self._on_peer_message)
        self.transport.register_connection_handler(self._on_peer_connection)
        await self.transport.start()
        logger.info("RemoteGatewayService started successfully.")

    async def stop(self) -> None:
        self.transport.unregister_message_handler(self._on_peer_message)
        self.transport.unregister_connection_handler(self._on_peer_connection)
        await self.transport.stop()
        self._active_peer_sessions.clear()
        self._session_peers.clear()
        logger.info("RemoteGatewayService stopped.")

    async def health(self) -> HealthReport:
        active_peers = len(self.transport.list_peers())
        active_sessions = len(self._session_peers)
        return HealthReport(
            name=self.name,
            phase=ServicePhase.RUNNING if self.transport.is_running else ServicePhase.STOPPED,
            healthy=self.transport.is_running,
            details={
                "transport_type": self.transport.transport_type.value,
                "active_peers": active_peers,
                "active_sessions": active_sessions,
            }
        )

    def _on_peer_connection(self, peer: TransportPeer, connected: bool) -> None:
        if not connected:
            session_id = self._active_peer_sessions.pop(peer.peer_id, None)
            if session_id:
                self._session_peers.pop(session_id, None)
                self.sessions.terminate_session(session_id)
                logger.info(f"Cleaned up session {session_id} on disconnect of peer {peer.peer_id}")

    def _get_next_sequence(self, device_id: str) -> int:
        seq = self._device_sequences.get(device_id, 0) + 1
        self._device_sequences[device_id] = seq
        return seq

    async def emit_durable_event(
        self,
        event_type: str,
        destination_device: str,
        payload: Dict[str, Any],
        priority: EventPriority = EventPriority.NORMAL,
        correlation_id: Optional[str] = None,
        mission_id: Optional[str] = None,
        ttl_seconds: int = 86400
    ) -> JARVISEventEnvelope:
        """
        Creates, enqueues to outbox, and attempts direct delivery of a durable event.
        """
        seq = self._get_next_sequence(destination_device)
        envelope = create_event(
            event_id=f"evt_{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H%M%S')}_{seq}",
            event_type=event_type,
            source_device="core_host",
            destination_device=destination_device,
            sequence_num=seq,
            payload=payload,
            durable=True,
            priority=priority,
            correlation_id=correlation_id,
            mission_id=mission_id,
            ttl_seconds=ttl_seconds
        )
        self.outbox.enqueue(envelope)

        # If device has an active peer session, deliver frame immediately
        for sess_id, peer_id in self._session_peers.items():
            session = self.sessions.get_session(sess_id)
            if session and session.device_id == destination_device:
                await self.transport.send(peer_id, envelope.to_bytes())
                break

        return envelope

    async def _on_peer_message(self, peer_id: str, data: bytes) -> None:
        """Incoming message multiplexer & protocol handler."""
        try:
            raw_msg = json.loads(data.decode("utf-8"))
        except Exception as e:
            logger.error(f"Malformed JSON frame from peer {peer_id}: {e}")
            return

        msg_type = raw_msg.get("type")

        # ── Unauthenticated Handshake Messages ──────────────────────────────
        if msg_type == "pairing.initiate":
            await self._handle_pairing_initiate(peer_id, raw_msg)
            return

        if msg_type == "pairing.complete":
            await self._handle_pairing_complete(peer_id, raw_msg)
            return

        if msg_type == "auth.challenge_request":
            await self._handle_challenge_request(peer_id, raw_msg)
            return

        if msg_type == "auth.challenge_response":
            await self._handle_challenge_response(peer_id, raw_msg)
            return

        # ── Authenticated Messages (Require Active Session) ──────────────────
        session_id = raw_msg.get("session_id")
        session = self.sessions.get_session(session_id) if session_id else None
        if not session:
            await self._send_error(peer_id, "UNAUTHENTICATED", "Invalid or expired session.", correlation_id=raw_msg.get("correlation_id"))
            return

        # Verify peer_id matches session
        if session.peer_id != peer_id:
            await self._send_error(peer_id, "PEER_MISMATCH", "Session bound to different peer connection.")
            return

        # Verify device is not revoked
        if self.registry:
            dev = self.registry.get_device(session.device_id)
            if not dev or dev.status.value != "ACTIVE":
                await self._send_error(peer_id, "UNAUTHORIZED_DEVICE", "Device is revoked or not active.", correlation_id=raw_msg.get("correlation_id"))
                return

        # Verify Monotonic Sequence to reject replays (event.publish enforces strict contiguous sequence checking)
        seq_num = raw_msg.get("sequence_num")
        if seq_num is not None and msg_type != "event.publish":
            if not session.validate_and_increment_sequence(int(seq_num)):
                await self._send_error(peer_id, "REPLAY_DETECTED", "Monotonic sequence violation.", correlation_id=raw_msg.get("correlation_id"))
                return

        # Route authenticated action
        if msg_type == "sync.hello":
            await self._handle_sync_hello(peer_id, session, raw_msg)
        elif msg_type == "sync.ack":
            await self._handle_sync_ack(peer_id, session, raw_msg)
        elif msg_type == "command.execute":
            await self._handle_command_execute(peer_id, session, raw_msg)
        elif msg_type == "command.confirm":
            await self._handle_command_confirm(peer_id, session, raw_msg)
        elif msg_type == "event.publish":
            await self._handle_event_publish(peer_id, session, raw_msg)
        elif msg_type == "ping":
            await self.transport.send(peer_id, json.dumps({"type": "pong", "timestamp": time.time()}).encode("utf-8"))
        else:
            await self._send_error(peer_id, "UNKNOWN_MSG_TYPE", f"Unsupported message type: {msg_type}")

    # ── Handshake Handlers ──────────────────────────────────────────────────

    async def _handle_pairing_initiate(self, peer_id: str, msg: dict) -> None:
        try:
            pid, sas = self.pairing_manager.initiate_pairing(
                device_id=msg["device_id"],
                device_name=msg["device_name"],
                device_type=msg["device_type"],
                public_key_b64=msg["public_key_b64"],
                requested_role=DeviceRole(msg.get("requested_role", "TRUSTED_MOBILE"))
            )
            resp = {
                "type": "pairing.initiated",
                "pairing_id": pid,
                "sas_code": sas,
                "ttl_seconds": self.pairing_manager.ttl_seconds
            }
            await self.transport.send(peer_id, json.dumps(resp).encode("utf-8"))
        except Exception as e:
            await self._send_error(peer_id, "PAIRING_FAILED", str(e))

    async def _handle_pairing_complete(self, peer_id: str, msg: dict) -> None:
        success, identity, err = self.pairing_manager.complete_pairing(
            pairing_id=msg["pairing_id"],
            pairing_secret=msg["pairing_secret"]
        )
        if not success:
            await self._send_error(peer_id, "PAIRING_COMPLETION_FAILED", err)
            return

        resp = {
            "type": "pairing.completed",
            "device_id": identity.device_id,
            "role": identity.role.value,
            "status": identity.status.value
        }
        await self.transport.send(peer_id, json.dumps(resp).encode("utf-8"))

    async def _handle_challenge_request(self, peer_id: str, msg: dict) -> None:
        try:
            chal_id, nonce_b64 = self.sessions.create_challenge(msg["device_id"])
            resp = {
                "type": "auth.challenge",
                "challenge_id": chal_id,
                "nonce_b64": nonce_b64
            }
            await self.transport.send(peer_id, json.dumps(resp).encode("utf-8"))
        except Exception as e:
            await self._send_error(peer_id, "CHALLENGE_FAILED", str(e))

    async def _handle_challenge_response(self, peer_id: str, msg: dict) -> None:
        success, session, err = self.sessions.authenticate_challenge(
            challenge_id=msg["challenge_id"],
            signature_b64=msg["signature_b64"],
            peer_id=peer_id,
            timestamp_iso=msg["timestamp_iso"]
        )
        if not success or not session:
            await self._send_error(peer_id, "AUTH_FAILED", err)
            return

        self._active_peer_sessions[peer_id] = session.session_id
        self._session_peers[session.session_id] = peer_id

        resp = {
            "type": "auth.session_established",
            "session_id": session.session_id,
            "device_id": session.device_id,
            "role": session.role,
            "expires_at": session.expires_at
        }
        await self.transport.send(peer_id, json.dumps(resp).encode("utf-8"))

    # ── Authenticated Command Handlers ──────────────────────────────────────

    async def _handle_sync_hello(self, peer_id: str, session: RemoteSession, msg: dict) -> None:
        """
        Client sends its protocol version, supported capabilities, and last acknowledged sequence number.
        Core negotiates protocol version, returns Core capabilities, and streams unacknowledged events.
        """
        client_proto_version = int(msg.get("protocol_version", 1))
        client_caps = msg.get("capabilities", ["terminal", "events"])
        supported_proto_version = 1
        if client_proto_version != supported_proto_version:
            await self._send_error(
                peer_id, "UNSUPPORTED_PROTOCOL_VERSION",
                f"Core supports protocol version {supported_proto_version}, client requested {client_proto_version}."
            )
            return

        # Return negotiation response
        hello_ack = {
            "type": "sync.hello_ack",
            "protocol_version": supported_proto_version,
            "core_capabilities": ["terminal_job_sandbox", "durable_outbox", "gated_confirmation", "cross_device_context"],
            "negotiated_capabilities": [c for c in client_caps if c in ["terminal", "events", "voice"]]
        }
        await self.transport.send(peer_id, json.dumps(hello_ack).encode("utf-8"))

        client_last_ack = int(msg.get("last_ack_seq", 0))
        backlog = self.outbox.get_unacknowledged(session.device_id, since_seq=client_last_ack)
        for envelope in backlog:
            await self.transport.send(peer_id, envelope.to_bytes())

    async def _handle_sync_ack(self, peer_id: str, session: RemoteSession, msg: dict) -> None:
        """Client acknowledges receipt of events up to ack_seq."""
        ack_seq = int(msg.get("ack_seq", 0))
        self.outbox.acknowledge(session.device_id, ack_seq)

    async def _handle_event_publish(self, peer_id: str, session: RemoteSession, msg: dict) -> None:
        """
        Receives an inbound event envelope published by a trusted client device.
        Validates the event schema, verifies authorization & active device status,
        checks payload constraints, publishes to Core EventBus, and returns a sync.ack.
        """
        correlation_id = msg.get("correlation_id")

        # 1. Authorize: Verify device is currently registered and ACTIVE (not revoked)
        if self.registry:
            device = self.registry.get_device(session.device_id)
            if not device or device.status.value != "ACTIVE":
                await self._send_error(peer_id, "UNAUTHORIZED_DEVICE", "Device is revoked or not active.", correlation_id)
                return

        raw_envelope = msg.get("envelope")
        if not raw_envelope or not isinstance(raw_envelope, dict):
            await self._send_error(peer_id, "MALFORMED_ENVELOPE", "Envelope must be a non-empty dictionary.", correlation_id)
            return

        # 2. Spoofing Prevention: Envelope source_device must match authenticated session
        env_source = raw_envelope.get("source_device")
        if env_source and env_source != session.device_id:
            await self._send_error(peer_id, "SOURCE_SPOOFING_DETECTED", "Envelope source_device does not match authenticated session.", correlation_id)
            return

        # 3. Schema & Type Validation
        event_type = raw_envelope.get("event_type")
        if not event_type or not isinstance(event_type, str) or not event_type.strip():
            await self._send_error(peer_id, "INVALID_EVENT_TYPE", "Missing or invalid event_type.", correlation_id)
            return

        # Namespace constraint: Remote mobile clients can only publish to "mobile.*" namespaces
        if not event_type.startswith("mobile.") and not event_type.startswith("device."):
            await self._send_error(peer_id, "FORBIDDEN_EVENT_NAMESPACE", f"Cannot publish to unauthorized namespace: {event_type}", correlation_id)
            return

        # Security classification check
        sec_class = raw_envelope.get("security_classification")
        valid_classifications = {"PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"}
        if sec_class and sec_class not in valid_classifications:
            await self._send_error(peer_id, "INVALID_CLASSIFICATION", f"Unknown security classification: {sec_class}", correlation_id)
            return

        # Priority check
        priority = raw_envelope.get("priority")
        valid_priorities = {"LOW", "NORMAL", "HIGH", "IMPORTANT", "CRITICAL"}
        if priority and priority not in valid_priorities:
            await self._send_error(peer_id, "INVALID_PRIORITY", f"Unknown event priority: {priority}", correlation_id)
            return

        # 4. Payload Size Limit (Max 64KB per event payload)
        payload = raw_envelope.get("payload", {})
        if not isinstance(payload, dict):
            await self._send_error(peer_id, "INVALID_PAYLOAD", "Payload must be a dictionary.", correlation_id)
            return

        try:
            payload_str = json.dumps(payload)
            if len(payload_str.encode("utf-8")) > 65536:
                await self._send_error(peer_id, "PAYLOAD_TOO_LARGE", "Event payload exceeds 64KB limit.", correlation_id)
                return
        except Exception:
            await self._send_error(peer_id, "INVALID_PAYLOAD", "Payload is not serializable.", correlation_id)
            return

        # 5. Sequence Validation: Enforce strict contiguous sequence progression (seq_num == last_seen + 1)
        # Rejects gaps to prevent accepting an advanced sequence while the missing sequence is later rejected as stale.
        seq_num = raw_envelope.get("sequence_num")
        if seq_num is None:
            seq_num = msg.get("sequence_num")

        if seq_num is not None:
            seq_num = int(seq_num)
            current_highest = getattr(session, "highest_seen_sequence", getattr(session, "last_sequence_num", 0))
            expected_seq = current_highest + 1
            if seq_num < expected_seq:
                await self._send_error(peer_id, "REPLAY_DETECTED", f"Stale or duplicate sequence {seq_num}, expected {expected_seq}.", correlation_id)
                return
            elif seq_num > expected_seq:
                await self._send_error(peer_id, "SEQUENCE_GAP_DETECTED", f"Sequence gap detected: received {seq_num}, expected contiguous sequence {expected_seq}.", correlation_id)
                return
            # Exact contiguous match: advance session sequence
            session.validate_and_increment_sequence(seq_num)

        seq_num = int(msg.get("sequence_num", raw_envelope.get("sequence_num", 0)))

        # 6. Emit to local Core EventBus if available
        if self.bus:
            await self.bus.emit(
                event_type,
                source_device=session.device_id,
                event_id=raw_envelope.get("event_id"),
                priority=priority or "NORMAL",
                security_classification=sec_class or "INTERNAL",
                **payload
            )

        # 7. Return sync.ack to acknowledge contiguous event sequence
        ack_msg = {
            "type": "sync.ack",
            "ack_seq": seq_num,
            "device_id": session.device_id
        }
        await self.transport.send(peer_id, json.dumps(ack_msg).encode("utf-8"))

    async def _handle_command_execute(self, peer_id: str, session: RemoteSession, msg: dict) -> None:
        """
        Executes a remote command with non-re-entrant idempotency and
        Supervised Remote Terminal sandboxing.
        """
        client_command_id = msg["client_command_id"]
        command_type = msg.get("command_type", "REMOTE_TERMINAL")
        correlation_id = msg.get("correlation_id", f"corr_{client_command_id}")

        # Verify device spoofing prevention: command message must not claim a different device_id
        msg_device = msg.get("device_id")
        if msg_device and msg_device != session.device_id:
            await self._send_error(peer_id, "SOURCE_SPOOFING_DETECTED", "Command device_id does not match authenticated session.", correlation_id)
            return

        payload = msg.get("payload")
        if payload is None or not isinstance(payload, dict):
            await self._send_error(peer_id, "INVALID_PAYLOAD", "Command payload must be a dictionary.", correlation_id)
            return

        try:
            payload_str = json.dumps(payload, sort_keys=True)
            if len(payload_str.encode("utf-8")) > 65536:
                await self._send_error(peer_id, "PAYLOAD_TOO_LARGE", "Command payload exceeds 64KB limit.", correlation_id)
                return
        except Exception:
            await self._send_error(peer_id, "INVALID_PAYLOAD", "Payload is not serializable.", correlation_id)
            return

        # 1. Register with Idempotency Tracker
        try:
            record, is_new = self.command_tracker.register_command(
                client_command_id=client_command_id,
                device_id=session.device_id,
                correlation_id=correlation_id,
                command_type=command_type,
                command_payload_str=payload_str,
                mission_id=msg.get("mission_id")
            )
        except ValueError as ve:
            await self._send_error(peer_id, "IDEMPOTENCY_VIOLATION", str(ve), correlation_id)
            return

        # If duplicate, return current state/receipt immediately
        if not is_new:
            resp = {
                "type": "command.status",
                "client_command_id": record.client_command_id,
                "state": record.state.value,
                "is_duplicate": True,
                "result_receipt": record.result_receipt,
                "error_message": record.error_message
            }
            await self.transport.send(peer_id, json.dumps(resp).encode("utf-8"))
            return

        # 2. Capability Check
        device = self.registry.get_device(session.device_id)
        if not device or device.role in (DeviceRole.GUEST_VIEWER, DeviceRole.SATELLITE_DISPLAY):
            self.command_tracker.transition_state(
                client_command_id, CommandState.REJECTED, error_message="Insufficient role capabilities."
            )
            await self._send_error(peer_id, "FORBIDDEN", "Device role cannot execute commands.", correlation_id)
            return

        # 3. Handle REMOTE_TERMINAL command type
        if command_type == "REMOTE_TERMINAL":
            raw_cmd = payload.get("command_str", "")
            classification = self.terminal.classify(raw_cmd) if hasattr(self.terminal, "classify") else None

            # Check if confirmation required
            from agent.tools.remote_terminal import PowerShellASTAnalyzer
            cls_result = PowerShellASTAnalyzer.classify(raw_cmd)

            if cls_result.is_blocked:
                rec = self.command_tracker.transition_state(
                    client_command_id, CommandState.REJECTED,
                    error_message=f"Command blocked by policy: {', '.join(cls_result.matched_reasons)}"
                )
                await self._send_command_status(peer_id, rec)
                return

            if cls_result.requires_confirmation:
                conf_id = f"conf_{client_command_id[:12]}"
                rec = self.command_tracker.transition_state(
                    client_command_id, CommandState.CONFIRMATION_REQUIRED,
                    confirmation_id=conf_id,
                    authorization_decision="CONFIRM_REQUIRED"
                )
                # Emit confirmation required durable event to endpoint
                await self.emit_durable_event(
                    event_type="confirmation.required",
                    destination_device=session.device_id,
                    payload={
                        "confirmation_id": conf_id,
                        "client_command_id": client_command_id,
                        "action_summary": f"Execute: {raw_cmd}",
                        "risk_score": cls_result.risk_score,
                        "reasons": cls_result.matched_reasons
                    },
                    priority=EventPriority.HIGH,
                    correlation_id=correlation_id
                )
                await self._send_command_status(peer_id, rec)
                return

            # Autonomous execution
            await self._execute_terminal_command(peer_id, session.device_id, client_command_id, raw_cmd, payload.get("working_dir"))
        elif command_type == "MISSION_RECONCILIATION":
            prov_id = payload.get("provisional_id", "mob_unknown")
            title = payload.get("title", "Provisional Mobile Mission")
            canonical_id = f"msn_canon_{prov_id}"
            receipt = {
                "provisional_id": prov_id,
                "canonical_mission_id": canonical_id,
                "status": "ACCEPTED",
                "reconciled_at": datetime.datetime.now(datetime.timezone.utc).isoformat()
            }
            rec = self.command_tracker.transition_state(
                client_command_id, CommandState.SUCCEEDED,
                result_receipt=receipt
            )
            await self._send_command_status(peer_id, rec)
        elif command_type == "AGENT_DIRECTIVE":
            if not self.agent_bridge:
                rec = self.command_tracker.transition_state(
                    client_command_id, CommandState.REJECTED, error_message="Core Agent Bridge is not configured on this host."
                )
                await self._send_command_status(peer_id, rec)
                return

            from core.remote_agent_bridge import validate_agent_directive_payload
            clean_payload, val_err = validate_agent_directive_payload(payload)
            if val_err:
                rec = self.command_tracker.transition_state(
                    client_command_id, CommandState.REJECTED, error_message=val_err
                )
                await self._send_command_status(peer_id, rec)
                return

            eff_payload = dict(clean_payload or payload)
            if msg.get("mission_id") and not eff_payload.get("mission_id"):
                eff_payload["mission_id"] = msg.get("mission_id")

            success, receipt, err_msg = await self.agent_bridge.execute_directive(
                client_command_id=client_command_id,
                device_id=session.device_id,
                correlation_id=correlation_id,
                payload=eff_payload,
            )

            # Check if execution triggered a tool confirmation gate
            rec = self.command_tracker.get_command(client_command_id)
            if rec and rec.state == CommandState.CONFIRMATION_REQUIRED:
                conf_id = rec.confirmation_id or f"conf_{client_command_id[:12]}"
                await self.emit_durable_event(
                    event_type="confirmation.required",
                    destination_device=session.device_id,
                    payload={
                        "confirmation_id": conf_id,
                        "client_command_id": client_command_id,
                        "action_summary": clean_payload.get("directive", "") if clean_payload else "",
                        "risk_score": 0.8,
                        "reasons": ["Agent tool requires sovereign user approval."],
                    },
                    priority=EventPriority.HIGH,
                    correlation_id=correlation_id,
                )
                await self._send_command_status(peer_id, rec)
                return

            new_state = CommandState.SUCCEEDED if success else CommandState.FAILED
            rec = self.command_tracker.transition_state(
                client_command_id=client_command_id,
                new_state=new_state,
                result_receipt=receipt,
                error_message=err_msg
            )
            await self._send_command_status(peer_id, rec)
        else:
            # Unsupported command type for Phase 9 remote terminal
            rec = self.command_tracker.transition_state(
                client_command_id, CommandState.REJECTED, error_message=f"Unsupported command type: {command_type}"
            )
            await self._send_command_status(peer_id, rec)

    async def _handle_command_confirm(self, peer_id: str, session: RemoteSession, msg: dict) -> None:
        client_command_id = msg["client_command_id"]
        confirmation_id = msg["confirmation_id"]
        approved = bool(msg.get("approved", False))

        record = self.command_tracker.get_command(client_command_id)
        if not record or record.state != CommandState.CONFIRMATION_REQUIRED:
            await self._send_error(peer_id, "INVALID_STATE", "Command not awaiting confirmation.")
            return

        # Verification: confirmation must originate from the authorized device that registered or is targeted
        if record.device_id != session.device_id:
            await self._send_error(peer_id, "UNAUTHORIZED_DEVICE", "Confirmation rejected: originating device mismatch.")
            return

        if self.registry:
            dev = self.registry.get_device(session.device_id)
            if not dev or dev.status.value != "ACTIVE":
                await self._send_error(peer_id, "UNAUTHORIZED_DEVICE", "Device is revoked or not active.")
                return

        if record.confirmation_id != confirmation_id:
            await self._send_error(peer_id, "CONFIRMATION_MISMATCH", "Invalid confirmation ID.")
            return

        if not approved:
            rec = self.command_tracker.transition_state(client_command_id, CommandState.CANCELLED, error_message="User denied confirmation.")
            if record.command_type == "AGENT_DIRECTIVE" and self.agent_bridge:
                await self.agent_bridge.resolve_remote_confirmation(client_command_id, confirmation_id, approved=False)
            await self._send_command_status(peer_id, rec)
            return

        # Transition to CONFIRMED and execute
        self.command_tracker.transition_state(client_command_id, CommandState.CONFIRMED)

        # If AGENT_DIRECTIVE, resolve via agent_bridge and resume
        if record.command_type == "AGENT_DIRECTIVE":
            if self.agent_bridge:
                await self.agent_bridge.resolve_remote_confirmation(client_command_id, confirmation_id, approved=True)
            rec = self.command_tracker.transition_state(
                client_command_id,
                CommandState.SUCCEEDED,
                result_receipt={"status": "RESUMED_AND_EXECUTED", "confirmation_id": confirmation_id}
            )
            await self._send_command_status(peer_id, rec)
            return

        # Extract command from record payload_json or confirm message
        raw_cmd = msg.get("command_str")
        working_dir = msg.get("working_dir")
        if not raw_cmd and record.payload_json:
            try:
                p_data = json.loads(record.payload_json)
                raw_cmd = p_data.get("command_str", "")
                if not working_dir:
                    working_dir = p_data.get("working_dir")
            except Exception:
                raw_cmd = ""

        await self._execute_terminal_command(peer_id, session.device_id, client_command_id, raw_cmd or "", working_dir)

    async def _execute_terminal_command(
        self,
        peer_id: str,
        device_id: str,
        client_command_id: str,
        command_str: str,
        working_dir: Optional[str]
    ) -> None:
        self.command_tracker.transition_state(client_command_id, CommandState.EXECUTING)
        success, receipt = await self.terminal.execute_command(
            client_command_id=client_command_id,
            device_id=device_id,
            command_str=command_str,
            working_dir=working_dir
        )

        receipt_dict = dataclasses.asdict(receipt)
        new_state = CommandState.SUCCEEDED if success else CommandState.FAILED
        rec = self.command_tracker.transition_state(
            client_command_id=client_command_id,
            new_state=new_state,
            result_receipt=receipt_dict,
            error_message=receipt.redacted_output if not success else None
        )
        await self._send_command_status(peer_id, rec)

    async def _send_command_status(self, peer_id: str, record: CommandRecord) -> None:
        resp = {
            "type": "command.status",
            "client_command_id": record.client_command_id,
            "state": record.state.value,
            "confirmation_id": record.confirmation_id,
            "result_receipt": record.result_receipt,
            "error_message": record.error_message
        }
        await self.transport.send(peer_id, json.dumps(resp).encode("utf-8"))

    async def _send_error(self, peer_id: str, code: str, message: str, correlation_id: Optional[str] = None) -> None:
        err_msg = {
            "type": "error",
            "code": code,
            "message": message,
            "correlation_id": correlation_id,
            "timestamp": time.time()
        }
        await self.transport.send(peer_id, json.dumps(err_msg).encode("utf-8"))
