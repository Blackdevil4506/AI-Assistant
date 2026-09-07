package com.jarvis.companion.event

import org.json.JSONObject
import java.util.UUID

/**
 * Priority / Importance levels for mobile events.
 * Independent of security sensitivity.
 */
enum class EventImportance {
    LOW,
    NORMAL,
    IMPORTANT,
    CRITICAL
}

/**
 * Security and privacy classification levels.
 * Independent of event importance.
 */
enum class EventSensitivity {
    PUBLIC,
    INTERNAL,
    CONFIDENTIAL,
    RESTRICTED
}

/**
 * MobileEventEnvelope
 *
 * Canonical mobile event envelope conforming strictly to Phase 9's JARVISEventEnvelope.
 * Used for both local event processing/outbox and cross-device synchronization with Core.
 *
 * Invariants:
 * 1. eventId is globally unique identity.
 * 2. sequenceNum provides stream ordering (never UUID ordering).
 * 3. durable indicates whether event must survive process death and synchronize with Core.
 * 4. importance and sensitivity are orthogonal.
 */
data class MobileEventEnvelope(
    val eventId: String = "mob_evt_" + UUID.randomUUID().toString().replace("-", "").take(16),
    val eventVersion: String = "1.0",
    val eventType: String,
    val sourceDevice: String = "phone_android",
    val destinationDevice: String = "core_host",
    val timestampUtc: String,
    val sequenceNum: Int,
    val durable: Boolean = false,
    val importance: EventImportance = EventImportance.NORMAL,
    val sensitivity: EventSensitivity = EventSensitivity.INTERNAL,
    val correlationId: String? = null,
    val missionId: String? = null,
    val payload: Map<String, Any> = emptyMap()
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("event_id", eventId)
        put("event_version", eventVersion)
        put("event_type", eventType)
        put("source_device", sourceDevice)
        put("destination_device", destinationDevice)
        put("timestamp_utc", timestampUtc)
        put("sequence_num", sequenceNum)
        put("durable", durable)
        put("priority", importance.name)
        put("security_classification", sensitivity.name)
        put("correlation_id", correlationId ?: JSONObject.NULL)
        put("mission_id", missionId ?: JSONObject.NULL)
        put("payload", JSONObject(payload))
    }

    companion object {
        fun fromJson(obj: JSONObject): MobileEventEnvelope {
            val payloadMap = mutableMapOf<String, Any>()
            val pObj = obj.optJSONObject("payload")
            if (pObj != null) {
                pObj.keys().forEach { k ->
                    payloadMap[k] = pObj.get(k)
                }
            }

            val importance = try {
                EventImportance.valueOf(obj.optString("priority", EventImportance.NORMAL.name))
            } catch (_: Exception) {
                EventImportance.NORMAL
            }

            val sensitivity = try {
                EventSensitivity.valueOf(obj.optString("security_classification", EventSensitivity.INTERNAL.name))
            } catch (_: Exception) {
                EventSensitivity.INTERNAL
            }

            return MobileEventEnvelope(
                eventId = obj.getString("event_id"),
                eventVersion = obj.optString("event_version", "1.0"),
                eventType = obj.getString("event_type"),
                sourceDevice = obj.optString("source_device", "phone_android"),
                destinationDevice = obj.optString("destination_device", "core_host"),
                timestampUtc = obj.getString("timestamp_utc"),
                sequenceNum = obj.getInt("sequence_num"),
                durable = obj.optBoolean("durable", false),
                importance = importance,
                sensitivity = sensitivity,
                correlationId = if (obj.isNull("correlation_id")) null else obj.optString("correlation_id"),
                missionId = if (obj.isNull("mission_id")) null else obj.optString("mission_id"),
                payload = payloadMap
            )
        }
    }
}
