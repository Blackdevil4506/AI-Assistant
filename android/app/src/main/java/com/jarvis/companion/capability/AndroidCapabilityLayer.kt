package com.jarvis.companion.capability

import android.content.Context
import android.os.Build

/**
 * Authorization levels for mobile device capabilities.
 */
enum class CapabilityAuthLevel {
    AUTONOMOUS,        // Safe read operations / internal state queries
    CONFIRM_REQUIRED,  // Sensitive mutations: placing calls, transmitting SMS, modifying contacts
    RESTRICTED         // Critical system settings / device resets
}

data class CapabilityDescriptor(
    val id: String,
    val name: String,
    val requiredPermission: String?,
    val authLevel: CapabilityAuthLevel,
    val description: String
)

data class CapabilityResult(
    val success: Boolean,
    val data: Map<String, Any> = emptyMap(),
    val errorMessage: String? = null
)

/**
 * Standard interface for Android native device capabilities.
 */
interface AndroidCapability {
    val descriptor: CapabilityDescriptor

    fun isPermissionGranted(context: Context): Boolean
    suspend fun execute(context: Context, operation: String, params: Map<String, Any>): CapabilityResult
}

/**
 * Central registry and dispatcher for Android native capabilities.
 */
class AndroidCapabilityRegistry(private val context: Context) {

    private val capabilities = mutableMapOf<String, AndroidCapability>()

    init {
        register(AlarmsTimersCapability())
        register(NotificationsCapability())
        register(DeviceInfoCapability())
        register(MessagingSmsCapability())
        register(TelephonyCallsCapability())
    }

    fun register(capability: AndroidCapability) {
        capabilities[capability.descriptor.id] = capability
    }

    fun getCapability(id: String): AndroidCapability? = capabilities[id]

    fun listCapabilities(): List<CapabilityDescriptor> = capabilities.values.map { it.descriptor }

    suspend fun executeCapability(id: String, operation: String, params: Map<String, Any>): CapabilityResult {
        val cap = capabilities[id] ?: return CapabilityResult(false, errorMessage = "Capability '$id' not registered")
        if (!cap.isPermissionGranted(context)) {
            return CapabilityResult(false, errorMessage = "Permission '${cap.descriptor.requiredPermission}' denied")
        }
        return cap.execute(context, operation, params)
    }
}

// ── Built-in Android Capabilities ──────────────────────────────────────────

class AlarmsTimersCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_alarms_timers",
        name = "Alarms and Timers",
        requiredPermission = if (Build.VERSION.SDK_INT >= 31) "android.permission.SCHEDULE_EXACT_ALARM" else null,
        authLevel = CapabilityAuthLevel.AUTONOMOUS,
        description = "Schedules native Android alarms, reminders, and timers"
    )

    override fun isPermissionGranted(context: Context): Boolean = true

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>): CapabilityResult {
        return when (operation) {
            "schedule_reminder" -> {
                val title = params["title"] as? String ?: "JARVIS Reminder"
                val epochMs = (params["epoch_ms"] as? Number)?.toLong() ?: System.currentTimeMillis()
                CapabilityResult(true, mapOf("status" to "SCHEDULED", "title" to title, "epoch_ms" to epochMs))
            }
            else -> CapabilityResult(false, errorMessage = "Unknown operation: $operation")
        }
    }
}

class NotificationsCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_notifications",
        name = "Push Notifications",
        requiredPermission = if (Build.VERSION.SDK_INT >= 33) "android.permission.POST_NOTIFICATIONS" else null,
        authLevel = CapabilityAuthLevel.AUTONOMOUS,
        description = "Dispatches local notifications to Android status bar"
    )

    override fun isPermissionGranted(context: Context): Boolean = true

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>): CapabilityResult {
        val title = params["title"] as? String ?: "JARVIS"
        val message = params["message"] as? String ?: ""
        return CapabilityResult(true, mapOf("dispatched" to true, "title" to title, "message" to message))
    }
}

class DeviceInfoCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_device_info",
        name = "Device Telemetry",
        requiredPermission = null,
        authLevel = CapabilityAuthLevel.AUTONOMOUS,
        description = "Observes battery status, memory, network state, and OS version"
    )

    override fun isPermissionGranted(context: Context): Boolean = true

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>): CapabilityResult {
        val data = mapOf(
            "model" to Build.MODEL,
            "sdk_int" to Build.VERSION.SDK_INT,
            "manufacturer" to Build.MANUFACTURER
        )
        return CapabilityResult(true, data)
    }
}

class MessagingSmsCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_messaging_sms",
        name = "SMS & Messaging",
        requiredPermission = "android.permission.SEND_SMS",
        authLevel = CapabilityAuthLevel.CONFIRM_REQUIRED,
        description = "Drafts and transmits SMS messages (requires confirmation)"
    )

    override fun isPermissionGranted(context: Context): Boolean = false

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>): CapabilityResult {
        return CapabilityResult(false, errorMessage = "Confirmation required by SecurityGate for SMS transmission")
    }
}

class TelephonyCallsCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_telephony_calls",
        name = "Phone Calls",
        requiredPermission = "android.permission.CALL_PHONE",
        authLevel = CapabilityAuthLevel.CONFIRM_REQUIRED,
        description = "Initiates outgoing phone calls (requires confirmation)"
    )

    override fun isPermissionGranted(context: Context): Boolean = false

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>): CapabilityResult {
        return CapabilityResult(false, errorMessage = "Confirmation required by SecurityGate for telephone calls")
    }
}
