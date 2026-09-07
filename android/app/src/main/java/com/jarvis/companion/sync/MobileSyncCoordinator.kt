package com.jarvis.companion.sync

import com.jarvis.companion.state.MobileMission
import com.jarvis.companion.state.MobileMissionSyncState
import com.jarvis.companion.state.MobileStateStore
import com.jarvis.companion.transport.JarvisClient
import org.json.JSONArray
import org.json.JSONObject

/**
 * Coordinates bidirectional event and mission synchronization with Sovereign Windows Core.
 * Reuses Phase 9 event protocol:
 * - sync.hello (declaring protocol_version, capabilities, and lastAckSeq)
 * - sync.ack (monotonic contiguous sequence acknowledgment)
 * - reconciliation of provisional mobile missions with Core MissionStore
 */
class MobileSyncCoordinator(
    private val client: JarvisClient,
    private val stateStore: MobileStateStore
) {

    fun performInitialSync(lastAckSeq: Int = stateStore.lastCoreSyncSequence) {
        // Sends Phase 9 sync.hello with protocol version and client capabilities
        val msg = JSONObject().apply {
            put("type", "sync.hello")
            put("session_id", client.sessionId)
            put("protocol_version", 1)
            put("capabilities", JSONArray().apply {
                put("terminal")
                put("events")
                put("voice")
                put("mobile_provisional_missions")
            })
            put("last_ack_seq", lastAckSeq)
        }
        client.sendRawMessage(msg)
    }

    fun syncPendingMissions() {
        val pending = stateStore.getPendingSyncMissions()
        if (pending.isEmpty()) return

        for (mission in pending) {
            mission.syncState = MobileMissionSyncState.SYNCING
            stateStore.saveMission(mission)

            // Submit provisional mission for Core reconciliation
            val payload = JSONObject().apply {
                put("command_str", "sync_mission")
                put("provisional_id", mission.provisionalId)
                put("title", mission.title)
                put("objective", mission.objective)
                put("scheduled_epoch_ms", mission.scheduledEpochMs)
            }

            val cmdMsg = JSONObject().apply {
                put("type", "command.execute")
                put("session_id", client.sessionId)
                put("client_command_id", "sync_" + mission.provisionalId)
                put("command_type", "MISSION_RECONCILIATION")
                put("payload", payload)
            }
            client.sendRawMessage(cmdMsg)
        }
    }

    fun syncPendingEvents() {
        val pendingEvents = stateStore.getUnacknowledgedEvents()
        if (pendingEvents.isEmpty()) return

        for (event in pendingEvents) {
            val msg = JSONObject().apply {
                put("type", "event.publish")
                put("session_id", client.sessionId)
                put("sequence_num", event.sequenceNum)
                put("envelope", event.toJson())
            }
            client.sendRawMessage(msg)
        }
    }

    fun handleSyncAck(ackSeq: Int) {
        stateStore.updateSession(client.sessionId, ackSeq)
        stateStore.pruneAcknowledgedEvents(ackSeq)
    }

    fun handleReconciliationResponse(provisionalId: String, canonicalMissionId: String, accepted: Boolean) {
        stateStore.reconcileMissionWithCore(provisionalId, canonicalMissionId, accepted)
    }

    fun publishConversationTurn(userUtterance: String, jarvisResponse: String, classification: String = "INTERNAL") {
        val payload = JSONObject().apply {
            put("user_utterance", userUtterance)
            put("jarvis_response", jarvisResponse)
            put("classification", classification)
            put("timestamp_epoch_ms", System.currentTimeMillis())
        }
        val envelope = JSONObject().apply {
            put("event_id", "evt_turn_" + java.util.UUID.randomUUID().toString().take(8))
            put("event_version", "1.0")
            put("event_type", "mobile.conversation.turn")
            put("source_device", "android_phone")
            put("destination_device", "core_host")
            put("timestamp_utc", java.time.Instant.now().toString())
            put("priority", "NORMAL")
            put("security_classification", classification)
            put("durable", true)
            put("payload", payload)
        }
        val msg = JSONObject().apply {
            put("type", "event.publish")
            put("session_id", client.sessionId)
            put("envelope", envelope)
        }
        client.sendRawMessage(msg)
    }
}
