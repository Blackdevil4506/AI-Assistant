package com.jarvis.companion

import com.jarvis.companion.state.MobileMission
import com.jarvis.companion.state.MobileMissionSyncState
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

/**
 * Pure Kotlin Unit Tests for Mobile JARVIS Runtime components:
 * - MobileMission state transitions and JSON serialization
 * - MobileMissionSyncState lifecycle
 * - Protocol sequence invariants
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
}
