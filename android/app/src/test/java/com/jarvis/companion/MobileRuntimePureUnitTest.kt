package com.jarvis.companion

import com.jarvis.companion.capability.CapabilityAuthLevel
import com.jarvis.companion.capability.CapabilityAvailability
import com.jarvis.companion.capability.TemporalParser
import com.jarvis.companion.state.MobileMission
import com.jarvis.companion.state.MobileMissionSyncState
import org.junit.Assert.*
import org.junit.Test
import java.util.TimeZone

/**
 * Pure Kotlin Unit Tests for Mobile JARVIS Runtime components:
 * - MobileMission state transitions and JSON serialization
 * - MobileMissionSyncState lifecycle
 * - Protocol sequence invariants
 * - TemporalParser relative and absolute date arithmetic
 * - CapabilityAuthLevel and CapabilityAvailability taxonomy
 */
class MobileRuntimePureUnitTest {

    @Test
    fun testMobileMissionSerializationAndDeserialization() {
        val mission = MobileMission(
            provisionalId = "mob_msn_unit_test_01",
            title = "Test Mission",
            objective = "Validate serialization",
            scheduledEpochMs = 1700000000000L,
            syncState = MobileMissionSyncState.LOCAL_SCHEDULED
        )
        mission.metadata["test_key"] = "test_value"

        val json = mission.toJson()
        assertEquals("mob_msn_unit_test_01", json.getString("provisional_id"))
        assertEquals("LOCAL_SCHEDULED", json.getString("sync_state"))
        assertTrue(json.isNull("canonical_mission_id"))

        val restored = MobileMission.fromJson(json)
        assertEquals(mission.provisionalId, restored.provisionalId)
        assertEquals(mission.title, restored.title)
        assertEquals(mission.objective, restored.objective)
        assertEquals(mission.scheduledEpochMs, restored.scheduledEpochMs)
        assertEquals(mission.syncState, restored.syncState)
        assertEquals("test_value", restored.metadata["test_key"])
    }

    @Test
    fun testReconciliationStateTransition() {
        val mission = MobileMission(
            provisionalId = "mob_msn_reconcile_02",
            title = "Sync Test",
            objective = "Validate Core acceptance",
            scheduledEpochMs = 1700000000000L,
            syncState = MobileMissionSyncState.SYNCING
        )

        // Accept scenario
        mission.canonicalMissionId = "msn_canon_reconcile_02"
        mission.syncState = MobileMissionSyncState.CORE_ACCEPTED

        assertEquals(MobileMissionSyncState.CORE_ACCEPTED, mission.syncState)
        assertEquals("msn_canon_reconcile_02", mission.canonicalMissionId)

        // Reject scenario
        val rejectedMission = MobileMission(
            provisionalId = "mob_msn_reject_03",
            title = "Policy Reject Test",
            objective = "Validate Core rejection",
            scheduledEpochMs = 1700000000000L,
            syncState = MobileMissionSyncState.SYNCING
        )
        rejectedMission.syncState = MobileMissionSyncState.CORE_REJECTED
        assertEquals(MobileMissionSyncState.CORE_REJECTED, rejectedMission.syncState)
        assertNull(rejectedMission.canonicalMissionId)
    }

    @Test
    fun testOperatingModeValues() {
        val modes = com.jarvis.companion.runtime.OperatingMode.values()
        assertTrue(modes.contains(com.jarvis.companion.runtime.OperatingMode.MOBILE_STANDALONE))
        assertTrue(modes.contains(com.jarvis.companion.runtime.OperatingMode.CORE_CONNECTING))
        assertTrue(modes.contains(com.jarvis.companion.runtime.OperatingMode.CORE_CONNECTED))
        assertTrue(modes.contains(com.jarvis.companion.runtime.OperatingMode.DEGRADED))
    }

    @Test
    fun testTemporalParserMinutesOffset() {
        val baseMs = 1700000000000L
        val parsed = TemporalParser.parseTargetEpochMs("remind me in 20 minutes", baseTimeMs = baseMs)
        assertEquals(baseMs + 20 * 60 * 1000L, parsed)
    }

    @Test
    fun testTemporalParserTomorrowAt8() {
        val baseMs = 1700000000000L
        val tz = TimeZone.getTimeZone("UTC")
        val parsed = TemporalParser.parseTargetEpochMs("remind me tomorrow at 8 pm", baseTimeMs = baseMs, timeZone = tz)
        assertTrue(parsed > baseMs)
        // Ensure difference is at least 12 hours away
        assertTrue((parsed - baseMs) >= 12 * 3600 * 1000L)
    }

    @Test
    fun testCapabilityTaxonomyEnums() {
        assertEquals(3, CapabilityAuthLevel.values().size)
        assertTrue(CapabilityAuthLevel.values().contains(CapabilityAuthLevel.AUTONOMOUS))
        assertTrue(CapabilityAuthLevel.values().contains(CapabilityAuthLevel.CONFIRM_REQUIRED))
        assertTrue(CapabilityAuthLevel.values().contains(CapabilityAuthLevel.DENY))

        assertEquals(6, CapabilityAvailability.values().size)
        assertTrue(CapabilityAvailability.values().contains(CapabilityAvailability.AVAILABLE))
        assertTrue(CapabilityAvailability.values().contains(CapabilityAvailability.PERMISSION_REQUIRED))
        assertTrue(CapabilityAvailability.values().contains(CapabilityAvailability.AUTHORIZATION_REQUIRED))
    }

    @Test
    fun testSemanticIntentParserTelephonyVariations() {
        val i1 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("Call Appa.")
        assertEquals(com.jarvis.companion.capability.UserIntent.CALL_CONTACT, i1.intent)
        assertEquals("Appa", i1.parameters["target"])

        val i2 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("Can you give Appa a ring?")
        assertEquals(com.jarvis.companion.capability.UserIntent.CALL_CONTACT, i2.intent)
        assertEquals("Appa", i2.parameters["target"])

        val i3 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("Please call my father")
        assertEquals(com.jarvis.companion.capability.UserIntent.CALL_CONTACT, i3.intent)
        assertEquals("my father", i3.parameters["target"])

        val i4 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("JARVIS, connect me to Appa")
        assertEquals(com.jarvis.companion.capability.UserIntent.CALL_CONTACT, i4.intent)
        assertEquals("Appa", i4.parameters["target"])
    }

    @Test
    fun testSemanticIntentParserSmsVariations() {
        val s1 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("Send Appa a text saying I'll be home late")
        assertEquals(com.jarvis.companion.capability.UserIntent.SEND_SMS, s1.intent)
        assertEquals("Appa", s1.parameters["recipient"])
        assertEquals("I'll be home late", s1.parameters["message"])

        val s2 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("Tell Appa that I'll be home late")
        assertEquals(com.jarvis.companion.capability.UserIntent.SEND_SMS, s2.intent)
        assertEquals("Appa", s2.parameters["recipient"])
        assertEquals("I'll be home late", s2.parameters["message"])

        val s3 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("Draft a text to Mom saying I am on my way")
        assertEquals(com.jarvis.companion.capability.UserIntent.DRAFT_SMS, s3.intent)
        assertEquals("draft_sms", s3.operation)
        assertEquals("Mom", s3.parameters["recipient"])
    }

    @Test
    fun testSemanticIntentParserMediaAndSchedule() {
        val m1 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("Play music")
        assertEquals(com.jarvis.companion.capability.UserIntent.MEDIA_CONTROL, m1.intent)
        assertEquals("play", m1.operation)

        val m2 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("Pause audio")
        assertEquals(com.jarvis.companion.capability.UserIntent.MEDIA_CONTROL, m2.intent)
        assertEquals("pause", m2.operation)

        val c1 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("What's on my calendar tomorrow?")
        assertEquals(com.jarvis.companion.capability.UserIntent.CHECK_SCHEDULE, c1.intent)
        assertEquals("list_events", c1.operation)
    }

    @Test
    fun testConversationalContextManagerConfirmAndCancel() {
        val ctxMgr = com.jarvis.companion.conversation.ConversationalContextManager()
        val dummyIntent = com.jarvis.companion.capability.IntentRequest(
            intent = com.jarvis.companion.capability.UserIntent.CALL_CONTACT,
            capabilityId = "android_telephony_calls",
            operation = "initiate_call",
            parameters = mapOf("target" to "Appa")
        )

        // 1. Set pending confirmation
        val pending = ctxMgr.setPendingConfirmation(dummyIntent, "Call Appa?")
        assertNotNull(pending)
        assertFalse(pending.isExpired())

        // 2. Negative test: "Don't call Appa" must NOT confirm
        val negRes = ctxMgr.evaluateUtterance("Don't call Appa")
        assertTrue(negRes is com.jarvis.companion.conversation.ConversationalContextManager.ConfirmationResolution.Cancelled)
        assertNull(ctxMgr.getPendingConfirmation())

        // 3. Set another pending confirmation
        ctxMgr.setPendingConfirmation(dummyIntent, "Call Appa?")
        // 4. Affirmative test: "Yes" confirms
        val affRes = ctxMgr.evaluateUtterance("Yes")
        assertTrue(affRes is com.jarvis.companion.conversation.ConversationalContextManager.ConfirmationResolution.Confirmed)
        assertEquals(dummyIntent, (affRes as com.jarvis.companion.conversation.ConversationalContextManager.ConfirmationResolution.Confirmed).intentRequest)

        // 5. Duplicate confirmation: second "Yes" should not execute anything
        val dupRes = ctxMgr.evaluateUtterance("Yes")
        assertTrue(dupRes is com.jarvis.companion.conversation.ConversationalContextManager.ConfirmationResolution.NoPendingAction)
    }

    @Test
    fun testModelOutputValidatorRejectsArbitraryCapability() {
        val maliciousIntent = com.jarvis.companion.capability.IntentRequest(
            intent = com.jarvis.companion.capability.UserIntent.GENERAL_QUERY,
            capabilityId = "execute_shell",
            operation = "wipe_disk",
            parameters = mapOf("cmd" to "rm -rf /")
        )
        val res = com.jarvis.companion.ai.ModelOutputValidator.validateIntent(maliciousIntent)
        assertTrue(res is com.jarvis.companion.ai.ModelOutputValidator.ValidationResult.Rejected)
        assertTrue((res as com.jarvis.companion.ai.ModelOutputValidator.ValidationResult.Rejected).reason.contains("Unauthorized"))
    }

    @Test
    fun testSemanticIntentParserVoiceExtensions() {
        val t1 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("start a 10 minute timer")
        assertEquals(com.jarvis.companion.capability.UserIntent.SET_TIMER, t1.intent)
        assertEquals(600, t1.parameters["duration_seconds"])

        val b1 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("what's my battery?")
        assertEquals(com.jarvis.companion.capability.UserIntent.DEVICE_TELEMETRY, b1.intent)

        val w1 = com.jarvis.companion.capability.SemanticIntentParser.parseDirective("find that PDF I downloaded last week")
        assertEquals(com.jarvis.companion.capability.UserIntent.WORKSPACE_QUERY, w1.intent)
    }

    @Test
    fun testDevicePowerModeTaxonomy() {
        val modes = com.jarvis.companion.health.DevicePowerMode.values()
        assertEquals(5, modes.size)
        assertTrue(modes.contains(com.jarvis.companion.health.DevicePowerMode.NORMAL))
        assertTrue(modes.contains(com.jarvis.companion.health.DevicePowerMode.LOW_POWER))
        assertTrue(modes.contains(com.jarvis.companion.health.DevicePowerMode.CRITICAL_POWER))
        assertTrue(modes.contains(com.jarvis.companion.health.DevicePowerMode.CHARGING))
        assertTrue(modes.contains(com.jarvis.companion.health.DevicePowerMode.THERMAL_LIMITED))
    }
}

