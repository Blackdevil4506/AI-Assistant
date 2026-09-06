package com.jarvis.companion.state

import org.json.JSONArray
import org.json.JSONObject

/**
 * Lifecycle states for provisional mobile missions created on Android.
 * Enforces architectural distinction between Core-canonical missions and Mobile-provisional missions.
 */
enum class MobileMissionSyncState {
    LOCAL_PENDING,     // Created locally, waiting for execution
    LOCAL_SCHEDULED,   // Scheduled with Android AlarmManager / WorkManager
    SYNC_PENDING,      // Queued for synchronization when Core connects
    SYNCING,           // In-flight synchronization payload transmitted to Core
    CORE_ACCEPTED,     // Reconciled and acknowledged by Core with canonical mission ID
    CORE_REJECTED      // Rejected by Core policy / SecurityGate
}

/**
 * Data model for an autonomous mission created on the mobile device.
 */
data class MobileMission(
    val provisionalId: String,
    val title: String,
    val objective: String,
    val scheduledEpochMs: Long,
    var canonicalMissionId: String? = null,
    var syncState: MobileMissionSyncState = MobileMissionSyncState.LOCAL_PENDING,
    val createdAtEpochMs: Long = System.currentTimeMillis(),
    val metadata: MutableMap<String, String> = mutableMapOf()
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("provisional_id", provisionalId)
        put("title", title)
        put("objective", objective)
        put("scheduled_epoch_ms", scheduledEpochMs)
        put("canonical_mission_id", canonicalMissionId ?: JSONObject.NULL)
        put("sync_state", syncState.name)
        put("created_at_epoch_ms", createdAtEpochMs)
        val metaObj = JSONObject()
        metadata.forEach { (k, v) -> metaObj.put(k, v) }
        put("metadata", metaObj)
    }

    companion object {
        fun fromJson(obj: JSONObject): MobileMission {
            val provisionalId = obj.getString("provisional_id")
            val title = obj.getString("title")
            val objective = obj.getString("objective")
            val scheduled = obj.getLong("scheduled_epoch_ms")
            val canonical = if (obj.isNull("canonical_mission_id")) null else obj.optString("canonical_mission_id")
            val syncState = MobileMissionSyncState.valueOf(obj.optString("sync_state", MobileMissionSyncState.LOCAL_PENDING.name))
            val createdAt = obj.optLong("created_at_epoch_ms", System.currentTimeMillis())
            val mission = MobileMission(provisionalId, title, objective, scheduled, canonical, syncState, createdAt)
            val metaObj = obj.optJSONObject("metadata")
            if (metaObj != null) {
                metaObj.keys().forEach { k ->
                    mission.metadata[k] = metaObj.getString(k)
                }
            }
            return mission
        }
    }
}

/**
 * Thread-safe persistent local storage for Mobile JARVIS state.
 * Survives process restarts and UI closures.
 */
class MobileStateStore(private val storageDir: java.io.File) {

    private val stateFile = java.io.File(storageDir, "mobile_jarvis_state.json")
    private val missionsFile = java.io.File(storageDir, "mobile_missions.json")

    private val missionsMap = mutableMapOf<String, MobileMission>()
    var lastCoreSyncSequence: Int = 0
        private set
    var activeSessionId: String? = null
        private set

    init {
        storageDir.mkdirs()
        loadState()
        loadMissions()
    }

    @Synchronized
    private fun loadState() {
        if (!stateFile.exists()) return
        try {
            val raw = stateFile.readText()
            val obj = JSONObject(raw)
            lastCoreSyncSequence = obj.optInt("last_core_sync_sequence", 0)
            activeSessionId = if (obj.isNull("active_session_id")) null else obj.optString("active_session_id")
        } catch (e: Exception) {
            // Log and preserve clean fallback
        }
    }

    @Synchronized
    fun updateSession(sessionId: String?, syncSeq: Int) {
        activeSessionId = sessionId
        lastCoreSyncSequence = syncSeq
        val obj = JSONObject().apply {
            put("last_core_sync_sequence", lastCoreSyncSequence)
            put("active_session_id", activeSessionId ?: JSONObject.NULL)
            put("updated_at", System.currentTimeMillis())
        }
        val temp = java.io.File(storageDir, "mobile_jarvis_state.json.tmp")
        temp.writeText(obj.toString())
        temp.renameTo(stateFile)
    }

    @Synchronized
    private fun loadMissions() {
        if (!missionsFile.exists()) return
        try {
            val raw = missionsFile.readText()
            val array = JSONArray(raw)
            for (i in 0 until array.length()) {
                val m = MobileMission.fromJson(array.getJSONObject(i))
                missionsMap[m.provisionalId] = m
            }
        } catch (e: Exception) {
            // Fallback
        }
    }

    @Synchronized
    fun saveMission(mission: MobileMission) {
        missionsMap[mission.provisionalId] = mission
        persistMissions()
    }

    @Synchronized
    fun getMission(provisionalId: String): MobileMission? = missionsMap[provisionalId]

    @Synchronized
    fun listMissions(): List<MobileMission> = missionsMap.values.toList()

    @Synchronized
    fun getPendingSyncMissions(): List<MobileMission> {
        return missionsMap.values.filter {
            it.syncState == MobileMissionSyncState.LOCAL_PENDING ||
            it.syncState == MobileMissionSyncState.LOCAL_SCHEDULED ||
            it.syncState == MobileMissionSyncState.SYNC_PENDING
        }
    }

    @Synchronized
    fun reconcileMissionWithCore(provisionalId: String, canonicalMissionId: String, accepted: Boolean) {
        val mission = missionsMap[provisionalId] ?: return
        if (accepted) {
            mission.canonicalMissionId = canonicalMissionId
            mission.syncState = MobileMissionSyncState.CORE_ACCEPTED
        } else {
            mission.syncState = MobileMissionSyncState.CORE_REJECTED
        }
        persistMissions()
    }

    @Synchronized
    private fun persistMissions() {
        val array = JSONArray()
        missionsMap.values.forEach { array.put(it.toJson()) }
        val temp = java.io.File(storageDir, "mobile_missions.json.tmp")
        temp.writeText(array.toString())
        temp.renameTo(missionsFile)
    }
}
