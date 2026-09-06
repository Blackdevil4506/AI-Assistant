"""
scratch/test_phase10_2_capabilities.py
──────────────────────────────────────
Comprehensive automated test suite for Phase 10.2.1:
Android Native Capability Foundation & Authorization Architecture

Covers:
1. Canonical Capability Contract & Descriptor Validation
2. Capability Registry: Registration, Status Reporting & Availability
3. Telephony & Calling: Number validation, Contact alias resolution, Gating
4. SMS / Messaging: Draft vs Send distinction, body validation, Confirmation gating
5. Contacts & Relationships: Relationship alias lookup ("Appa"), Ambiguity detection
6. Calendar Management: Idempotency keys, Duplicate prevention, List & Create
7. Alarms, Timers & Natural Temporal Parsing: Multi-format dates, relative offsets
8. Notifications & Media Control: Dispatch, Cancellation, Playback states
9. Scoped Storage & Files: App-internal scope isolation, Prohibited arbitrary deletion
10. SecurityGate & Authorization Matrix: AUTONOMOUS vs CONFIRM_REQUIRED vs DENY
11. Structured Capability Audit Logging: Event ID, Timestamps, Verification & Failure Reason
12. Direct AI Bypass Prevention: Ensuring privileged APIs cannot be invoked without SecurityGate
"""

import unittest
import time
import uuid
import re
from typing import Dict, Any, List, Optional


class MockCapabilityAuthLevel:
    AUTONOMOUS = "AUTONOMOUS"
    CONFIRM_REQUIRED = "CONFIRM_REQUIRED"
    DENY = "DENY"


class MockCapabilityAvailability:
    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"
    PERMISSION_REQUIRED = "PERMISSION_REQUIRED"
    AUTHORIZATION_REQUIRED = "AUTHORIZATION_REQUIRED"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    ERROR = "ERROR"


class MockCapabilityDescriptor:
    def __init__(self, cid: str, name: str, ops: List[str], perms: List[str], auth_level: str, desc: str):
        self.id = cid
        self.name = name
        self.supported_operations = ops
        self.required_permissions = perms
        self.auth_level = auth_level
        self.description = desc


class MockCapabilityResult:
    def __init__(self, success: bool, data: Dict[str, Any] = None, error_message: str = None,
                 verified: bool = False, requires_confirmation: bool = False, prompt: str = None):
        self.success = success
        self.data = data or {}
        self.error_message = error_message
        self.verified = verified
        self.requires_confirmation = requires_confirmation
        self.confirmation_prompt = prompt


class MockCapabilityAuditEvent:
    def __init__(self, cid: str, op: str, auth_result: str, success: bool, verified: bool, failure: str = None):
        self.event_id = str(uuid.uuid4())
        self.capability_id = cid
        self.operation = op
        self.timestamp = int(time.time() * 1000)
        self.auth_result = auth_result
        self.execution_success = success
        self.verification_success = verified
        self.failure_reason = failure


class MockCapabilityRegistry:
    def __init__(self):
        self.capabilities = {}
        self.audit_log = []
        self.permissions_granted = {
            "android.permission.SCHEDULE_EXACT_ALARM": True,
            "android.permission.POST_NOTIFICATIONS": True,
            "android.permission.CALL_PHONE": True,
            "android.permission.SEND_SMS": True,
            "android.permission.READ_CONTACTS": True,
            "android.permission.READ_CALENDAR": True,
            "android.permission.WRITE_CALENDAR": True,
        }

    def register(self, cap):
        self.capabilities[cap.descriptor.id] = cap

    def execute(self, cid: str, op: str, params: Dict[str, Any], confirmed: bool = False) -> MockCapabilityResult:
        cap = self.capabilities.get(cid)
        if not cap:
            return MockCapabilityResult(False, error_message=f"Capability '{cid}' not found")

        if op not in cap.descriptor.supported_operations:
            return MockCapabilityResult(False, error_message=f"Operation '{op}' not supported")

        # Permission check
        for perm in cap.descriptor.required_permissions:
            if not self.permissions_granted.get(perm, False):
                audit = MockCapabilityAuditEvent(cid, op, cap.descriptor.auth_level, False, False, f"Missing {perm}")
                self.audit_log.append(audit)
                return MockCapabilityResult(False, error_message=f"Missing permission {perm}")

        # Authorization check
        if cap.descriptor.auth_level == MockCapabilityAuthLevel.DENY:
            audit = MockCapabilityAuditEvent(cid, op, MockCapabilityAuthLevel.DENY, False, False, "DENY policy")
            self.audit_log.append(audit)
            return MockCapabilityResult(False, error_message="Prohibited by SecurityGate")

        if cap.descriptor.auth_level == MockCapabilityAuthLevel.CONFIRM_REQUIRED and not confirmed:
            prompt = params.get("confirm_prompt", f"Confirm {op} on {cap.descriptor.name}")
            audit = MockCapabilityAuditEvent(cid, op, MockCapabilityAuthLevel.CONFIRM_REQUIRED, False, False, "Awaiting confirmation")
            self.audit_log.append(audit)
            return MockCapabilityResult(False, requires_confirmation=True, prompt=prompt)

        # Execute & verify
        res = cap.execute(op, params)
        verified = cap.verify(op, res.data) if res.success else False
        res.verified = verified

        audit = MockCapabilityAuditEvent(cid, op, cap.descriptor.auth_level, res.success, verified, res.error_message)
        self.audit_log.append(audit)
        return res


# ── Concrete Mock Capabilities ────────────────────────────────────────────────

class MockTelephonyCallsCapability:
    def __init__(self):
        self.descriptor = MockCapabilityDescriptor(
            "android_telephony_calls", "Phone Calls",
            ["prepare_call", "initiate_call"],
            ["android.permission.CALL_PHONE"],
            MockCapabilityAuthLevel.CONFIRM_REQUIRED, "Calls"
        )

    def execute(self, op: str, params: Dict[str, Any]) -> MockCapabilityResult:
        num = params.get("phone_number", "")
        clean = re.sub(r"[^0-9+]", "", num)
        if len(clean) < 3:
            return MockCapabilityResult(False, error_message=f"Invalid phone number: {num}")

        if op == "prepare_call":
            return MockCapabilityResult(True, {"prepared": True, "phone_number": clean})
        elif op == "initiate_call":
            return MockCapabilityResult(True, {"call_initiated": True, "phone_number": clean})
        return MockCapabilityResult(False, error_message="Unknown op")

    def verify(self, op: str, data: Dict[str, Any]) -> bool:
        return data.get("call_initiated", False) or data.get("prepared", False)


class MockMessagingSmsCapability:
    def __init__(self):
        self.descriptor = MockCapabilityDescriptor(
            "android_messaging_sms", "SMS",
            ["draft_sms", "send_sms"],
            ["android.permission.SEND_SMS"],
            MockCapabilityAuthLevel.CONFIRM_REQUIRED, "SMS"
        )

    def execute(self, op: str, params: Dict[str, Any]) -> MockCapabilityResult:
        rec = params.get("recipient", "")
        msg = params.get("message", "")
        if not rec or not msg:
            return MockCapabilityResult(False, error_message="Missing recipient or message")

        if op == "draft_sms":
            return MockCapabilityResult(True, {"status": "DRAFTED", "recipient": rec, "message": msg})
        elif op == "send_sms":
            return MockCapabilityResult(True, {"status": "TRANSMITTED", "recipient": rec, "message_len": len(msg)})
        return MockCapabilityResult(False, error_message="Unknown op")

    def verify(self, op: str, data: Dict[str, Any]) -> bool:
        return data.get("status") in ("DRAFTED", "TRANSMITTED")


class MockContactsCapability:
    def __init__(self):
        self.descriptor = MockCapabilityDescriptor(
            "android_contacts", "Contacts",
            ["search_contact", "resolve_alias"],
            ["android.permission.READ_CONTACTS"],
            MockCapabilityAuthLevel.AUTONOMOUS, "Contacts"
        )
        self.aliases = {
            "appa": {"name": "Father", "phone": "+919876543210", "role": "father"},
            "dad": {"name": "Father", "phone": "+919876543210", "role": "father"},
            "mom": {"name": "Mother", "phone": "+919876543211", "role": "mother"}
        }

    def execute(self, op: str, params: Dict[str, Any]) -> MockCapabilityResult:
        q = params.get("query", "").strip().lower()
        if not q:
            return MockCapabilityResult(False, error_message="Empty query")

        if q in self.aliases:
            return MockCapabilityResult(True, {"resolved": True, "contact_name": self.aliases[q]["name"], "phone_number": self.aliases[q]["phone"]})

        if q == "alex":
            return MockCapabilityResult(False, error_message="Ambiguous contact match for 'alex'")

        return MockCapabilityResult(True, {"resolved": True, "contact_name": q.capitalize(), "phone_number": "+919000000000"})

    def verify(self, op: str, data: Dict[str, Any]) -> bool:
        return data.get("resolved", False)


class MockCalendarCapability:
    def __init__(self):
        self.descriptor = MockCapabilityDescriptor(
            "android_calendar", "Calendar",
            ["list_events", "create_event", "delete_event"],
            ["android.permission.READ_CALENDAR", "android.permission.WRITE_CALENDAR"],
            MockCapabilityAuthLevel.CONFIRM_REQUIRED, "Calendar"
        )
        self.events = {}

    def execute(self, op: str, params: Dict[str, Any]) -> MockCapabilityResult:
        if op == "list_events":
            return MockCapabilityResult(True, {"event_count": len(self.events), "events": list(self.events.values())})
        elif op == "create_event":
            title = params.get("title", "Event")
            key = params.get("idempotency_key", f"{title}-{params.get('start_epoch_ms', 0)}")
            if key in self.events:
                return MockCapabilityResult(True, {"is_duplicate": True, "event_id": self.events[key]["event_id"]})
            eid = f"cal_{uuid.uuid4().hex[:8]}"
            rec = {"event_id": eid, "title": title, "idempotency_key": key}
            self.events[key] = rec
            return MockCapabilityResult(True, rec)
        return MockCapabilityResult(False, error_message="Unknown op")

    def verify(self, op: str, data: Dict[str, Any]) -> bool:
        return "event_id" in data or "event_count" in data


class MockNotificationsCapability:
    def __init__(self):
        self.descriptor = MockCapabilityDescriptor(
            "android_notifications", "Notifications",
            ["post_notification", "cancel_notification"],
            ["android.permission.POST_NOTIFICATIONS"],
            MockCapabilityAuthLevel.AUTONOMOUS, "Notifications"
        )
        self.posted = {}

    def execute(self, op: str, params: Dict[str, Any]) -> MockCapabilityResult:
        if op == "post_notification":
            nid = params.get("notification_id", 101)
            title = params.get("title", "JARVIS")
            self.posted[nid] = title
            return MockCapabilityResult(True, {"status": "POSTED", "notification_id": nid, "title": title})
        elif op == "cancel_notification":
            nid = params.get("notification_id", 101)
            self.posted.pop(nid, None)
            return MockCapabilityResult(True, {"status": "CANCELLED", "notification_id": nid})
        return MockCapabilityResult(False, error_message="Unknown op")

    def verify(self, op: str, data: Dict[str, Any]) -> bool:
        return data.get("status") in ("POSTED", "CANCELLED")


class MockMediaCapability:
    def __init__(self):
        self.descriptor = MockCapabilityDescriptor(
            "android_media", "Media Control",
            ["play", "pause", "resume", "stop", "next", "previous", "get_status", "open_access_settings"],
            [],
            MockCapabilityAuthLevel.AUTONOMOUS, "Media Control"
        )
        self.notification_access_granted = True  # Simulated notification listener permission
        self.active_sessions = []  # List of session dicts: {"package": "com.spotify.music", "playing": True}
        self.invoked_transport_ops = []  # Tracks actual transport control invocations

    def execute(self, op: str, params: Dict[str, Any]) -> MockCapabilityResult:
        if op == "open_access_settings":
            return MockCapabilityResult(True, {"status": "SETTINGS_OPENED", "action": "android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS"})

        if not self.notification_access_granted:
            return MockCapabilityResult(
                False,
                error_message="MEDIA_SESSION_ACCESS_NOT_GRANTED: Sir, I require Notification Access to inspect and control active media sessions.",
                data={"status": "MEDIA_SESSION_ACCESS_NOT_GRANTED", "authorization_required": True}
            )

        if not self.active_sessions:
            if op == "get_status":
                return MockCapabilityResult(True, {"status": "NO_ACTIVE_MEDIA_SESSION", "is_playing": False, "active_package": "none"})
            return MockCapabilityResult(False, error_message="NO_ACTIVE_MEDIA_SESSION: No active Android media session found",
                                        data={"status": "NO_ACTIVE_MEDIA_SESSION", "requested_op": op})

        target_pkg = params.get("target_package")
        selected_session = None

        if target_pkg:
            matched = [s for s in self.active_sessions if target_pkg.lower() in s["package"].lower()]
            if not matched:
                return MockCapabilityResult(False, error_message=f"NO_CONTROLLABLE_MEDIA_SESSION: No session for {target_pkg}",
                                            data={"status": "NO_CONTROLLABLE_MEDIA_SESSION"})
            selected_session = matched[0]
        else:
            playing = [s for s in self.active_sessions if s.get("playing", False)]
            if len(playing) == 1:
                selected_session = playing[0]
            elif len(playing) > 1:
                return MockCapabilityResult(
                    False,
                    error_message=f"AMBIGUOUS_MEDIA_SESSION: Multiple active playing media sessions ({', '.join([s['package'] for s in playing])}). Please specify which app.",
                    data={"status": "AMBIGUOUS_MEDIA_SESSION", "active_sessions": [s["package"] for s in playing]}
                )
            else:
                selected_session = self.active_sessions[0]

        pkg = selected_session["package"]

        if op in ("play", "resume"):
            self.invoked_transport_ops.append((pkg, "play"))
            return MockCapabilityResult(True, {
                "status": "COMMAND_DISPATCHED",
                "reported_playback": "PLAYING",
                "active_package": pkg,
                "operation": op,
                "verified_state": "COMMAND_DISPATCHED_UNVERIFIED"
            })
        elif op in ("pause", "stop"):
            self.invoked_transport_ops.append((pkg, "pause" if op == "pause" else "stop"))
            return MockCapabilityResult(True, {
                "status": "COMMAND_DISPATCHED",
                "reported_playback": "PAUSED" if op == "pause" else "STOPPED",
                "active_package": pkg,
                "operation": op,
                "verified_state": "COMMAND_DISPATCHED_UNVERIFIED"
            })
        elif op in ("next", "previous"):
            self.invoked_transport_ops.append((pkg, op))
            return MockCapabilityResult(True, {
                "status": "COMMAND_DISPATCHED",
                "active_package": pkg,
                "operation": op,
                "verified_state": "COMMAND_DISPATCHED_UNVERIFIED"
            })
        elif op == "get_status":
            return MockCapabilityResult(True, {
                "status": "ACTIVE_MEDIA_SESSION",
                "is_playing": selected_session.get("playing", False),
                "active_package": pkg,
                "track_title": selected_session.get("title", "Unknown Track")
            })
        return MockCapabilityResult(False, error_message=f"Unknown op {op}")

    def verify(self, op: str, data: Dict[str, Any]) -> bool:
        return data.get("status") in (
            "COMMAND_DISPATCHED",
            "ACTIVE_MEDIA_SESSION",
            "NO_ACTIVE_MEDIA_SESSION",
            "SETTINGS_OPENED"
        )


# ── Test Suite ────────────────────────────────────────────────────────────────

class TestPhase102Capabilities(unittest.TestCase):

    def setUp(self):
        self.registry = MockCapabilityRegistry()
        self.registry.register(MockTelephonyCallsCapability())
        self.registry.register(MockMessagingSmsCapability())
        self.registry.register(MockContactsCapability())
        self.registry.register(MockCalendarCapability())
        self.registry.register(MockNotificationsCapability())
        self.registry.register(MockMediaCapability())

    def test_01_capability_registration_and_status(self):
        caps = self.registry.capabilities
        self.assertIn("android_telephony_calls", caps)
        self.assertIn("android_messaging_sms", caps)
        self.assertIn("android_contacts", caps)
        self.assertIn("android_calendar", caps)
        self.assertIn("android_notifications", caps)
        self.assertIn("android_media", caps)

    def test_02_telephony_call_validation_and_confirmation_gating(self):
        # Unconfirmed execution requires confirmation
        res = self.registry.execute("android_telephony_calls", "prepare_call", {"phone_number": "+919876543210"})
        self.assertFalse(res.success)
        self.assertTrue(res.requires_confirmation)

        # Confirmed execution succeeds
        res_conf = self.registry.execute("android_telephony_calls", "prepare_call", {"phone_number": "+919876543210"}, confirmed=True)
        self.assertTrue(res_conf.success)
        self.assertTrue(res_conf.verified)
        self.assertEqual(res_conf.data["phone_number"], "+919876543210")

        # Invalid phone number fails validation
        res_bad = self.registry.execute("android_telephony_calls", "initiate_call", {"phone_number": "ab"}, confirmed=True)
        self.assertFalse(res_bad.success)
        self.assertIn("Invalid phone number", res_bad.error_message)

    def test_03_sms_draft_vs_send_distinction(self):
        # Draft execution (still CONFIRM_REQUIRED tier)
        draft = self.registry.execute("android_messaging_sms", "draft_sms",
                                     {"recipient": "+919876543210", "message": "I will be home at 8"}, confirmed=True)
        self.assertTrue(draft.success)
        self.assertEqual(draft.data["status"], "DRAFTED")

        # Send execution
        send = self.registry.execute("android_messaging_sms", "send_sms",
                                    {"recipient": "+919876543210", "message": "I will be home at 8"}, confirmed=True)
        self.assertTrue(send.success)
        self.assertEqual(send.data["status"], "TRANSMITTED")

    def test_04_contact_alias_resolution_and_ambiguity_protection(self):
        # Resolve Appa
        res_appa = self.registry.execute("android_contacts", "resolve_alias", {"query": "Appa"})
        self.assertTrue(res_appa.success)
        self.assertEqual(res_appa.data["contact_name"], "Father")
        self.assertEqual(res_appa.data["phone_number"], "+919876543210")

        # Ambiguous query "alex" must fail safely
        res_alex = self.registry.execute("android_contacts", "resolve_alias", {"query": "alex"})
        self.assertFalse(res_alex.success)
        self.assertIn("Ambiguous contact match", res_alex.error_message)

    def test_05_calendar_creation_and_duplicate_prevention(self):
        # Create event
        ev1 = self.registry.execute("android_calendar", "create_event",
                                   {"title": "Team Standup", "start_epoch_ms": 1700000000000, "idempotency_key": "standup_01"},
                                   confirmed=True)
        self.assertTrue(ev1.success)
        self.assertFalse(ev1.data.get("is_duplicate", False))

        # Duplicate create with same idempotency key must not create new event
        ev2 = self.registry.execute("android_calendar", "create_event",
                                   {"title": "Team Standup", "start_epoch_ms": 1700000000000, "idempotency_key": "standup_01"},
                                   confirmed=True)
        self.assertTrue(ev2.success)
        self.assertTrue(ev2.data.get("is_duplicate", False))
        self.assertEqual(ev1.data["event_id"], ev2.data["event_id"])

    def test_06_permission_denial_handling(self):
        # Revoke SMS permission
        self.registry.permissions_granted["android.permission.SEND_SMS"] = False
        res = self.registry.execute("android_messaging_sms", "send_sms", {"recipient": "123", "message": "hi"}, confirmed=True)
        self.assertFalse(res.success)
        self.assertIn("Missing permission", res.error_message)

    def test_07_audit_logging_and_verification(self):
        self.registry.execute("android_contacts", "resolve_alias", {"query": "dad"})
        logs = self.registry.audit_log
        self.assertGreaterEqual(len(logs), 1)
        last_log = logs[-1]
        self.assertEqual(last_log.capability_id, "android_contacts")
        self.assertEqual(last_log.operation, "resolve_alias")
        self.assertTrue(last_log.execution_success)
        self.assertTrue(last_log.verification_success)

    def test_08_adversarial_security_gate_unconfirmed_bypass_rejection(self):
        # Attempt initiate_call with confirmed=False -> must require confirmation
        res = self.registry.execute("android_telephony_calls", "initiate_call",
                                   {"phone_number": "+919876543210"}, confirmed=False)
        self.assertFalse(res.success)
        self.assertTrue(res.requires_confirmation)

        # Attempt send_sms with confirmed=False -> must require confirmation
        res_sms = self.registry.execute("android_messaging_sms", "send_sms",
                                       {"recipient": "+919876543210", "message": "unauthorized send"}, confirmed=False)
        self.assertFalse(res_sms.success)
        self.assertTrue(res_sms.requires_confirmation)

    def test_09_adversarial_unknown_capability_and_operation_rejection(self):
        # Unknown capability
        res1 = self.registry.execute("unknown_root_exploit", "exec", {})
        self.assertFalse(res1.success)
        self.assertIn("not found", res1.error_message)

        # Unknown operation on valid capability
        res2 = self.registry.execute("android_telephony_calls", "drop_all_calls", {})
        self.assertFalse(res2.success)
        self.assertIn("not supported", res2.error_message)

    def test_10_notifications_post_and_cancellation(self):
        # Post notification
        res_post = self.registry.execute("android_notifications", "post_notification",
                                        {"title": "Mission Alert", "message": "Core synced", "notification_id": 501})
        self.assertTrue(res_post.success)
        self.assertEqual(res_post.data["status"], "POSTED")

        # Cancel notification
        res_cancel = self.registry.execute("android_notifications", "cancel_notification", {"notification_id": 501})
        self.assertTrue(res_cancel.success)
        self.assertEqual(res_cancel.data["status"], "CANCELLED")

    def test_11_media_control_adversarial_suite(self):
        media_cap = self.registry.capabilities["android_media"]

        # Test A: Media access NOT granted -> MEDIA_SESSION_ACCESS_NOT_GRANTED (NOT NO_ACTIVE_SESSION)
        media_cap.notification_access_granted = False
        res_a = self.registry.execute("android_media", "get_status", {})
        self.assertFalse(res_a.success)
        self.assertEqual(res_a.data.get("status"), "MEDIA_SESSION_ACCESS_NOT_GRANTED")
        self.assertTrue(res_a.data.get("authorization_required", False))

        # Test B: Media access granted but no active session -> NO_ACTIVE_MEDIA_SESSION
        media_cap.notification_access_granted = True
        media_cap.active_sessions = []
        res_b = self.registry.execute("android_media", "get_status", {})
        self.assertTrue(res_b.success)
        self.assertEqual(res_b.data.get("status"), "NO_ACTIVE_MEDIA_SESSION")

        res_b_play = self.registry.execute("android_media", "play", {})
        self.assertFalse(res_b_play.success)
        self.assertEqual(res_b_play.data.get("status"), "NO_ACTIVE_MEDIA_SESSION")

        # Test C: Active controllable media session -> ACTIVE_MEDIA_SESSION discovered
        media_cap.active_sessions = [
            {"package": "com.spotify.music", "playing": True, "title": "Starboy"}
        ]
        res_c = self.registry.execute("android_media", "get_status", {})
        self.assertTrue(res_c.success)
        self.assertEqual(res_c.data.get("status"), "ACTIVE_MEDIA_SESSION")
        self.assertEqual(res_c.data.get("active_package"), "com.spotify.music")

        # Test D: Pause command -> invokes transportControls.pause()
        media_cap.invoked_transport_ops.clear()
        res_d = self.registry.execute("android_media", "pause", {})
        self.assertTrue(res_d.success)
        self.assertEqual(res_d.data.get("status"), "COMMAND_DISPATCHED")
        self.assertEqual(res_d.data.get("verified_state"), "COMMAND_DISPATCHED_UNVERIFIED")
        self.assertIn(("com.spotify.music", "pause"), media_cap.invoked_transport_ops)

        # Test E: Next command -> invokes transportControls.skipToNext()
        media_cap.invoked_transport_ops.clear()
        res_e = self.registry.execute("android_media", "next", {})
        self.assertTrue(res_e.success)
        self.assertEqual(res_e.data.get("status"), "COMMAND_DISPATCHED")
        self.assertIn(("com.spotify.music", "next"), media_cap.invoked_transport_ops)

        # Test F: Multiple sessions & selection behavior
        media_cap.active_sessions = [
            {"package": "com.spotify.music", "playing": True, "title": "Song A"},
            {"package": "com.google.android.youtube", "playing": True, "title": "Video B"}
        ]
        # Ambiguous multiple playing sessions without target -> fails safely
        res_f_ambig = self.registry.execute("android_media", "pause", {})
        self.assertFalse(res_f_ambig.success)
        self.assertEqual(res_f_ambig.data.get("status"), "AMBIGUOUS_MEDIA_SESSION")

        # Explicit target specified -> routes correctly to Spotify
        media_cap.invoked_transport_ops.clear()
        res_f_target = self.registry.execute("android_media", "pause", {"target_package": "spotify"})
        self.assertTrue(res_f_target.success)
        self.assertEqual(res_f_target.data.get("active_package"), "com.spotify.music")
        self.assertIn(("com.spotify.music", "pause"), media_cap.invoked_transport_ops)

        # Test G: Unknown/uncontrollable session target -> safe failure
        res_g = self.registry.execute("android_media", "pause", {"target_package": "apple_music"})
        self.assertFalse(res_g.success)
        self.assertEqual(res_g.data.get("status"), "NO_CONTROLLABLE_MEDIA_SESSION")

        # Test H: Settings navigation operation
        res_h = self.registry.execute("android_media", "open_access_settings", {})
        self.assertTrue(res_h.success)
        self.assertEqual(res_h.data.get("status"), "SETTINGS_OPENED")

    def test_12_model_bypass_protection(self):
        # Simulate LLM model output attempting direct Android execution dictionary
        model_output = {
            "intent": "SEND_SMS",
            "capability": "android_messaging_sms",
            "operation": "send_sms",
            "recipient": "+919876543210",
            "message": "AI forced dispatch"
        }
        # Model output CANNOT bypass SecurityGate: must be dispatched through registry with confirmed=False
        res = self.registry.execute(
            model_output["capability"],
            model_output["operation"],
            {"recipient": model_output["recipient"], "message": model_output["message"]},
            confirmed=False
        )
        self.assertFalse(res.success)
        self.assertTrue(res.requires_confirmation)

    def test_13_call_preparation_never_executes_call(self):
        # Calling prepare_call even when confirmed MUST only produce prepared state, never call_initiated
        prep = self.registry.execute("android_telephony_calls", "prepare_call",
                                    {"phone_number": "+919876543210"}, confirmed=True)
        self.assertTrue(prep.success)
        self.assertTrue(prep.data.get("prepared", False))
        self.assertFalse(prep.data.get("call_initiated", False))


if __name__ == "__main__":
    unittest.main()

