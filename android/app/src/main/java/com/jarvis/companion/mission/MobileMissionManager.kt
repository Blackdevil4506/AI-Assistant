package com.jarvis.companion.mission

import android.content.Context
import com.jarvis.companion.capability.AndroidCapabilityRegistry
import com.jarvis.companion.state.MobileMission
import com.jarvis.companion.state.MobileMissionSyncState
import com.jarvis.companion.state.MobileStateStore
import java.util.UUID

/**
 * Manages autonomous local mission creation, execution, and lifecycle on Android.
 * Executes offline tasks (e.g. reminders, alarms, notifications) locally,
 * and stages them for synchronization with the Windows Core when connected.
 */
class MobileMissionManager(
    private val context: Context,
    private val stateStore: MobileStateStore,
    private val capabilityRegistry: AndroidCapabilityRegistry
) {

    /**
     * Creates an autonomous local mission from natural language intent.
     * Example: "remind me to submit my assignment at 8 tomorrow"
     */
    suspend fun createReminderMission(title: String, targetEpochMs: Long): MobileMission {
        val provId = "mob_msn_" + UUID.randomUUID().toString().replace("-", "").take(12)
        val mission = MobileMission(
            provisionalId = provId,
            title = title,
            objective = "Autonomous mobile reminder: $title",
            scheduledEpochMs = targetEpochMs,
            syncState = MobileMissionSyncState.LOCAL_PENDING
        )

        // 1. Persist locally to survive UI closures and process restarts
        stateStore.saveMission(mission)

        // 2. Schedule via Android native capability
        val result = capabilityRegistry.executeCapability(
            id = "android_alarms_timers",
            operation = "schedule_reminder",
            params = mapOf(
                "title" to title,
                "epoch_ms" to targetEpochMs,
                "mission_id" to provId
            )
        )

        if (result.success) {
            mission.syncState = MobileMissionSyncState.LOCAL_SCHEDULED
            mission.metadata["schedule_status"] = "CONFIRMED"
        } else {
            mission.metadata["schedule_error"] = result.errorMessage ?: "Failed to schedule native alarm"
        }
        stateStore.saveMission(mission)

        return mission
    }

    fun listActiveMissions(): List<MobileMission> {
        return stateStore.listMissions()
    }
}
