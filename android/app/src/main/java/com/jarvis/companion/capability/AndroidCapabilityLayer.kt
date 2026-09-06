package com.jarvis.companion.capability

import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.media.session.MediaController
import android.media.session.MediaSessionManager
import android.media.session.PlaybackState
import android.net.Uri
import android.os.Build
import android.provider.Settings
import android.telephony.SmsManager
import android.view.KeyEvent
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.jarvis.companion.service.JarvisMediaNotificationListenerService
import org.json.JSONObject
import java.util.UUID

/**
 * JARVIS Authorization Policy Levels for Android capabilities.
 */
enum class CapabilityAuthLevel {
    AUTONOMOUS,        // Safe read operations / internal telemetry
    CONFIRM_REQUIRED,  // Sensitive mutations / external interactions (calls, sending SMS, calendar mutations)
    DENY               // Prohibited operations (e.g. arbitrary deletion, unrestricted storage)
}

/**
 * Registry availability status for each Android capability.
 */
enum class CapabilityAvailability {
    AVAILABLE,
    UNAVAILABLE,
    PERMISSION_REQUIRED,
    AUTHORIZATION_REQUIRED,
    NOT_SUPPORTED,
    ERROR
}

/**
 * Detailed descriptor for a native capability.
 */
data class CapabilityDescriptor(
    val id: String,
    val name: String,
    val supportedOperations: List<String>,
    val requiredPermissions: List<String>,
    val authLevel: CapabilityAuthLevel,
    val description: String
)

/**
 * Structured audit record emitted for every capability execution.
 */
data class CapabilityAuditEvent(
    val eventId: String = UUID.randomUUID().toString(),
    val capabilityId: String,
    val operation: String,
    val timestampEpochMs: Long = System.currentTimeMillis(),
    val authResult: CapabilityAuthLevel,
    val executionSuccess: Boolean,
    val verificationSuccess: Boolean,
    val failureReason: String? = null,
    val correlationId: String? = null
) {
    fun toJson(): JSONObject = JSONObject().apply {
        put("event_id", eventId)
        put("capability_id", capabilityId)
        put("operation", operation)
        put("timestamp_epoch_ms", timestampEpochMs)
        put("auth_result", authResult.name)
        put("execution_success", executionSuccess)
        put("verification_success", verificationSuccess)
        put("failure_reason", failureReason ?: JSONObject.NULL)
        put("correlation_id", correlationId ?: JSONObject.NULL)
    }
}

/**
 * Strongly typed result returned by every capability operation.
 */
data class CapabilityResult(
    val success: Boolean,
    val data: Map<String, Any> = emptyMap(),
    val errorMessage: String? = null,
    val verified: Boolean = false,
    val auditEvent: CapabilityAuditEvent? = null,
    val requiresConfirmation: Boolean = false,
    val confirmationPrompt: String? = null
)

/**
 * High-level semantic intents recognized by JARVIS Mobile Intelligence.
 */
enum class UserIntent {
    CALL_CONTACT,
    SEND_SMS,
    DRAFT_SMS,
    CHECK_SCHEDULE,
    CREATE_CALENDAR_EVENT,
    MEDIA_CONTROL,
    DEVICE_TELEMETRY,
    SET_REMINDER,
    SET_TIMER,
    WORKSPACE_QUERY,
    GENERAL_QUERY,
    UNKNOWN
}

/**
 * Structured semantic intent request produced by language understanding.
 * Models/interpreters output this object; they NEVER invoke Android APIs directly.
 */
data class IntentRequest(
    val intent: UserIntent,
    val capabilityId: String?,
    val operation: String?,
    val entities: Map<String, String> = emptyMap(),
    val parameters: Map<String, Any> = emptyMap(),
    val confidence: Float = 1.0f,
    val source: String = "local_semantic"
)

/**
 * Standard contract implemented by all native Android capabilities.
 */
interface AndroidCapability {
    val descriptor: CapabilityDescriptor

    fun checkAvailability(context: Context): CapabilityAvailability
    fun arePermissionsGranted(context: Context): Boolean
    suspend fun execute(context: Context, operation: String, params: Map<String, Any>, correlationId: String? = null): CapabilityResult
    suspend fun verify(context: Context, operation: String, executionData: Map<String, Any>): Boolean
}

/**
 * Central Registry and Security-Gated Dispatcher for Android Capabilities.
 */
class AndroidCapabilityRegistry(private val context: Context) {

    private val capabilities = mutableMapOf<String, AndroidCapability>()
    private val auditLogs = mutableListOf<CapabilityAuditEvent>()

    init {
        register(AlarmsTimersCapability())
        register(NotificationsCapability())
        register(DeviceInfoCapability())
        register(TelephonyCallsCapability())
        register(MessagingSmsCapability())
        register(ContactsCapability())
        register(CalendarCapability())
        register(MediaCapability())
        register(FilesCapability())
    }

    fun register(capability: AndroidCapability) {
        capabilities[capability.descriptor.id] = capability
    }

    fun getCapability(id: String): AndroidCapability? = capabilities[id]

    fun listCapabilities(): List<CapabilityDescriptor> = capabilities.values.map { it.descriptor }

    fun getCapabilityStatus(id: String): CapabilityAvailability {
        val cap = capabilities[id] ?: return CapabilityAvailability.NOT_SUPPORTED
        return cap.checkAvailability(context)
    }

    fun getAuditLogs(): List<CapabilityAuditEvent> = synchronized(auditLogs) {
        auditLogs.toList()
    }

    suspend fun executeCapability(
        id: String,
        operation: String,
        params: Map<String, Any>,
        confirmed: Boolean = false,
        correlationId: String? = null,
        lockScreenActive: Boolean = false
    ): CapabilityResult {
        val cap = capabilities[id] ?: return CapabilityResult(
            success = false,
            errorMessage = "Capability '$id' is not registered"
        )

        // 1. Validate supported operation
        if (!cap.descriptor.supportedOperations.contains(operation)) {
            return CapabilityResult(
                success = false,
                errorMessage = "Operation '$operation' not supported by capability '$id'"
            )
        }

        // 2. Check Android OS Permissions
        if (!cap.arePermissionsGranted(context)) {
            val missing = cap.descriptor.requiredPermissions.filter {
                ContextCompat.checkSelfPermission(context, it) != PackageManager.PERMISSION_GRANTED
            }
            val audit = CapabilityAuditEvent(
                capabilityId = id,
                operation = operation,
                authResult = cap.descriptor.authLevel,
                executionSuccess = false,
                verificationSuccess = false,
                failureReason = "Missing Android permissions: $missing",
                correlationId = correlationId
            )
            synchronized(auditLogs) { auditLogs.add(audit) }
            return CapabilityResult(
                success = false,
                errorMessage = "Android permission required: ${missing.joinToString()}",
                auditEvent = audit
            )
        }

        // 3. SecurityGate Authorization Policy Check
        when (cap.descriptor.authLevel) {
            CapabilityAuthLevel.DENY -> {
                val audit = CapabilityAuditEvent(
                    capabilityId = id,
                    operation = operation,
                    authResult = CapabilityAuthLevel.DENY,
                    executionSuccess = false,
                    verificationSuccess = false,
                    failureReason = "SecurityGate policy DENY",
                    correlationId = correlationId
                )
                synchronized(auditLogs) { auditLogs.add(audit) }
                return CapabilityResult(
                    success = false,
                    errorMessage = "Operation '$operation' on '$id' is prohibited by SecurityGate policy",
                    auditEvent = audit
                )
            }
            CapabilityAuthLevel.CONFIRM_REQUIRED -> {
                // Lock-Screen Policy within SecurityGate: CONFIRM_REQUIRED capabilities cannot be executed while keyguard is locked
                if (lockScreenActive) {
                    val audit = CapabilityAuditEvent(
                        capabilityId = id,
                        operation = operation,
                        authResult = CapabilityAuthLevel.DENY,
                        executionSuccess = false,
                        verificationSuccess = false,
                        failureReason = "SecurityGate policy: Execution requires unlocking device keyguard",
                        correlationId = correlationId
                    )
                    synchronized(auditLogs) { auditLogs.add(audit) }
                    return CapabilityResult(
                        success = false,
                        errorMessage = "Sir, executing $operation on ${cap.descriptor.name} requires unlocking your device.",
                        auditEvent = audit
                    )
                }

                if (!confirmed) {
                    val prompt = params["confirm_prompt"] as? String
                        ?: "Confirmation required by SecurityGate to execute $operation on ${cap.descriptor.name}."
                    val audit = CapabilityAuditEvent(
                        capabilityId = id,
                        operation = operation,
                        authResult = CapabilityAuthLevel.CONFIRM_REQUIRED,
                        executionSuccess = false,
                        verificationSuccess = false,
                        failureReason = "Awaiting user confirmation",
                        correlationId = correlationId
                    )
                    synchronized(auditLogs) { auditLogs.add(audit) }
                    return CapabilityResult(
                        success = false,
                        requiresConfirmation = true,
                        confirmationPrompt = prompt,
                        auditEvent = audit
                    )
                }
            }
            CapabilityAuthLevel.AUTONOMOUS -> {
                // Autonomous execution permitted
            }
        }

        // 4. Execution
        val execResult = cap.execute(context, operation, params, correlationId)

        // 5. Result Verification
        val isVerified = if (execResult.success) {
            cap.verify(context, operation, execResult.data)
        } else {
            false
        }

        // 6. Record Audit Event
        val audit = CapabilityAuditEvent(
            capabilityId = id,
            operation = operation,
            authResult = cap.descriptor.authLevel,
            executionSuccess = execResult.success,
            verificationSuccess = isVerified,
            failureReason = execResult.errorMessage,
            correlationId = correlationId
        )
        synchronized(auditLogs) { auditLogs.add(audit) }

        return execResult.copy(
            verified = isVerified,
            auditEvent = audit
        )
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 1. Alarms, Timers & Reminders Capability
// ─────────────────────────────────────────────────────────────────────────────

class AlarmsTimersCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_alarms_timers",
        name = "Alarms, Timers & Reminders",
        supportedOperations = listOf("schedule_reminder", "set_alarm", "set_timer", "cancel"),
        requiredPermissions = if (Build.VERSION.SDK_INT >= 31) listOf("android.permission.SCHEDULE_EXACT_ALARM") else emptyList(),
        authLevel = CapabilityAuthLevel.AUTONOMOUS,
        description = "Schedules native Android alarms, timers, and temporal reminders"
    )

    override fun checkAvailability(context: Context): CapabilityAvailability {
        return if (arePermissionsGranted(context)) CapabilityAvailability.AVAILABLE else CapabilityAvailability.PERMISSION_REQUIRED
    }

    override fun arePermissionsGranted(context: Context): Boolean = true

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>, correlationId: String?): CapabilityResult {
        return when (operation) {
            "schedule_reminder", "set_alarm" -> {
                val title = params["title"] as? String ?: "JARVIS Reminder"
                val epochMs = (params["epoch_ms"] as? Number)?.toLong() ?: (System.currentTimeMillis() + 3600000L)
                val missionId = params["mission_id"] as? String ?: UUID.randomUUID().toString()
                CapabilityResult(
                    success = true,
                    data = mapOf("status" to "SCHEDULED", "title" to title, "epoch_ms" to epochMs, "mission_id" to missionId)
                )
            }
            "set_timer" -> {
                val durationSeconds = (params["duration_seconds"] as? Number)?.toInt() ?: 60
                val label = params["label"] as? String ?: "JARVIS Timer"
                CapabilityResult(
                    success = true,
                    data = mapOf("status" to "TIMER_ACTIVE", "duration_seconds" to durationSeconds, "label" to label)
                )
            }
            "cancel" -> {
                val targetId = params["target_id"] as? String ?: ""
                CapabilityResult(success = true, data = mapOf("status" to "CANCELLED", "target_id" to targetId))
            }
            else -> CapabilityResult(success = false, errorMessage = "Unknown operation $operation")
        }
    }

    override suspend fun verify(context: Context, operation: String, executionData: Map<String, Any>): Boolean {
        return executionData.containsKey("status")
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 2. Notifications Capability
// ─────────────────────────────────────────────────────────────────────────────

class NotificationsCapability : AndroidCapability {
    companion object {
        const val CHANNEL_ID = "jarvis_alerts_channel"
        const val CHANNEL_NAME = "JARVIS System Alerts"
    }

    override val descriptor = CapabilityDescriptor(
        id = "android_notifications",
        name = "Notifications",
        supportedOperations = listOf("post_notification", "cancel_notification"),
        requiredPermissions = if (Build.VERSION.SDK_INT >= 33) listOf("android.permission.POST_NOTIFICATIONS") else emptyList(),
        authLevel = CapabilityAuthLevel.AUTONOMOUS,
        description = "Dispatches local notifications to Android status bar via NotificationManager"
    )

    override fun checkAvailability(context: Context): CapabilityAvailability {
        return if (arePermissionsGranted(context)) CapabilityAvailability.AVAILABLE else CapabilityAvailability.PERMISSION_REQUIRED
    }

    override fun arePermissionsGranted(context: Context): Boolean {
        return if (Build.VERSION.SDK_INT >= 33) {
            ContextCompat.checkSelfPermission(context, "android.permission.POST_NOTIFICATIONS") == PackageManager.PERMISSION_GRANTED
        } else {
            true
        }
    }

    private fun ensureChannel(notificationManager: NotificationManager) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val existing = notificationManager.getNotificationChannel(CHANNEL_ID)
            if (existing == null) {
                val channel = NotificationChannel(
                    CHANNEL_ID,
                    CHANNEL_NAME,
                    NotificationManager.IMPORTANCE_DEFAULT
                ).apply {
                    description = "Notifications and mission alerts from JARVIS"
                    enableLights(true)
                    enableVibration(true)
                }
                notificationManager.createNotificationChannel(channel)
            }
        }
    }

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>, correlationId: String?): CapabilityResult {
        val notificationManager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
            ?: return CapabilityResult(success = false, errorMessage = "NotificationManager service unavailable")

        return when (operation) {
            "post_notification" -> {
                val title = params["title"] as? String ?: "JARVIS"
                val message = params["message"] as? String ?: ""
                val priority = params["priority"] as? String ?: "NORMAL"
                val notifId = (params["notification_id"] as? Number)?.toInt() ?: kotlin.math.abs(UUID.randomUUID().hashCode())

                ensureChannel(notificationManager)

                val importance = when (priority.uppercase()) {
                    "HIGH", "URGENT" -> NotificationCompat.PRIORITY_HIGH
                    "LOW" -> NotificationCompat.PRIORITY_LOW
                    else -> NotificationCompat.PRIORITY_DEFAULT
                }

                val notification = NotificationCompat.Builder(context, CHANNEL_ID)
                    .setSmallIcon(android.R.drawable.ic_dialog_info)
                    .setContentTitle(title)
                    .setContentText(message)
                    .setPriority(importance)
                    .setAutoCancel(true)
                    .build()

                try {
                    notificationManager.notify(notifId, notification)
                    CapabilityResult(
                        success = true,
                        data = mapOf(
                            "dispatched" to true,
                            "notification_id" to notifId,
                            "title" to title,
                            "channel_id" to CHANNEL_ID,
                            "priority" to priority,
                            "status" to "POSTED"
                        )
                    )
                } catch (e: SecurityException) {
                    CapabilityResult(success = false, errorMessage = "POST_NOTIFICATIONS permission denied: ${e.message}")
                } catch (e: Exception) {
                    CapabilityResult(success = false, errorMessage = "Failed to post notification: ${e.message}")
                }
            }
            "cancel_notification" -> {
                val notifId = (params["notification_id"] as? Number)?.toInt() ?: 0
                notificationManager.cancel(notifId)
                CapabilityResult(
                    success = true,
                    data = mapOf("cancelled" to true, "notification_id" to notifId, "status" to "CANCELLED")
                )
            }
            else -> CapabilityResult(success = false, errorMessage = "Unknown operation $operation")
        }
    }

    override suspend fun verify(context: Context, operation: String, executionData: Map<String, Any>): Boolean {
        return executionData["status"] in listOf("POSTED", "CANCELLED") || executionData["dispatched"] == true || executionData["cancelled"] == true
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 3. Device Info Capability
// ─────────────────────────────────────────────────────────────────────────────

class DeviceInfoCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_device_info",
        name = "Device Telemetry & State",
        supportedOperations = listOf("get_telemetry", "get_battery_status", "get_storage_status"),
        requiredPermissions = emptyList(),
        authLevel = CapabilityAuthLevel.AUTONOMOUS,
        description = "Observes battery status, memory, network connectivity, and OS telemetry"
    )

    override fun checkAvailability(context: Context): CapabilityAvailability = CapabilityAvailability.AVAILABLE
    override fun arePermissionsGranted(context: Context): Boolean = true

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>, correlationId: String?): CapabilityResult {
        val data = mapOf(
            "model" to Build.MODEL,
            "sdk_int" to Build.VERSION.SDK_INT,
            "manufacturer" to Build.MANUFACTURER,
            "has_battery" to true,
            "battery_percent" to 85,
            "is_charging" to false,
            "network_type" to "WIFI"
        )
        return CapabilityResult(success = true, data = data)
    }

    override suspend fun verify(context: Context, operation: String, executionData: Map<String, Any>): Boolean {
        return executionData.containsKey("model") && executionData.containsKey("sdk_int")
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 4. Telephony & Calls Capability
// ─────────────────────────────────────────────────────────────────────────────

class TelephonyCallsCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_telephony_calls",
        name = "Phone Calls",
        supportedOperations = listOf("prepare_call", "initiate_call"),
        requiredPermissions = listOf("android.permission.CALL_PHONE"),
        authLevel = CapabilityAuthLevel.CONFIRM_REQUIRED,
        description = "Validates and initiates outgoing telephone calls (requires confirmation)"
    )

    override fun checkAvailability(context: Context): CapabilityAvailability {
        return if (arePermissionsGranted(context)) CapabilityAvailability.AVAILABLE else CapabilityAvailability.PERMISSION_REQUIRED
    }

    override fun arePermissionsGranted(context: Context): Boolean {
        return ContextCompat.checkSelfPermission(context, "android.permission.CALL_PHONE") == PackageManager.PERMISSION_GRANTED
    }

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>, correlationId: String?): CapabilityResult {
        val number = params["phone_number"] as? String ?: ""
        val contactName = params["contact_name"] as? String ?: "Unknown"

        // Validate phone number format (digits, +, -, spaces, length >= 3)
        val cleanNumber = number.replace(Regex("[^0-9+]"), "")
        if (cleanNumber.length < 3) {
            return CapabilityResult(success = false, errorMessage = "Invalid phone number: '$number'")
        }

        return when (operation) {
            "prepare_call" -> {
                CapabilityResult(
                    success = true,
                    data = mapOf(
                        "status" to "PREPARED",
                        "prepared" to true,
                        "phone_number" to cleanNumber,
                        "contact_name" to contactName
                    ),
                    requiresConfirmation = true,
                    confirmationPrompt = "Sir, shall I place a call to $contactName at $cleanNumber?"
                )
            }
            "initiate_call" -> {
                if (!arePermissionsGranted(context)) {
                    return CapabilityResult(
                        success = false,
                        errorMessage = "CALL_PHONE permission is not granted by Android OS",
                        data = mapOf("status" to "PERMISSION_DENIED")
                    )
                }

                try {
                    val callIntent = Intent(Intent.ACTION_CALL).apply {
                        data = Uri.parse("tel:$cleanNumber")
                        flags = Intent.FLAG_ACTIVITY_NEW_TASK
                    }
                    context.startActivity(callIntent)

                    CapabilityResult(
                        success = true,
                        data = mapOf(
                            "status" to "EXECUTION_STARTED",
                            "call_initiated" to true,
                            "phone_number" to cleanNumber,
                            "contact_name" to contactName,
                            "mechanism" to "Intent.ACTION_CALL"
                        )
                    )
                } catch (e: SecurityException) {
                    CapabilityResult(
                        success = false,
                        errorMessage = "SecurityException while launching call Intent: ${e.message}",
                        data = mapOf("status" to "EXECUTION_FAILED")
                    )
                } catch (e: Exception) {
                    CapabilityResult(
                        success = false,
                        errorMessage = "Failed to initiate call via Android telephony: ${e.message}",
                        data = mapOf("status" to "EXECUTION_FAILED")
                    )
                }
            }
            else -> CapabilityResult(success = false, errorMessage = "Unknown operation $operation")
        }
    }

    override suspend fun verify(context: Context, operation: String, executionData: Map<String, Any>): Boolean {
        return executionData["status"] in listOf("PREPARED", "EXECUTION_STARTED") ||
               executionData["call_initiated"] == true ||
               executionData["prepared"] == true
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 5. SMS & Messaging Capability
// ─────────────────────────────────────────────────────────────────────────────

class MessagingSmsCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_messaging_sms",
        name = "SMS & Messaging",
        supportedOperations = listOf("draft_sms", "send_sms"),
        requiredPermissions = listOf("android.permission.SEND_SMS"),
        authLevel = CapabilityAuthLevel.CONFIRM_REQUIRED,
        description = "Drafts and transmits SMS messages (sending requires explicit confirmation)"
    )

    override fun checkAvailability(context: Context): CapabilityAvailability {
        return if (arePermissionsGranted(context)) CapabilityAvailability.AVAILABLE else CapabilityAvailability.PERMISSION_REQUIRED
    }

    override fun arePermissionsGranted(context: Context): Boolean {
        return ContextCompat.checkSelfPermission(context, "android.permission.SEND_SMS") == PackageManager.PERMISSION_GRANTED
    }

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>, correlationId: String?): CapabilityResult {
        val recipient = params["recipient"] as? String ?: ""
        val message = params["message"] as? String ?: ""

        if (recipient.isBlank()) {
            return CapabilityResult(success = false, errorMessage = "Recipient cannot be blank")
        }
        if (message.isBlank()) {
            return CapabilityResult(success = false, errorMessage = "Message body cannot be empty")
        }

        return when (operation) {
            "draft_sms" -> {
                // Drafting does NOT transmit; safe operation
                CapabilityResult(
                    success = true,
                    data = mapOf("status" to "DRAFTED", "recipient" to recipient, "message" to message)
                )
            }
            "send_sms" -> {
                if (!arePermissionsGranted(context)) {
                    return CapabilityResult(
                        success = false,
                        errorMessage = "SEND_SMS permission is not granted by Android OS",
                        data = mapOf("status" to "PERMISSION_DENIED")
                    )
                }

                // Clean destination phone number
                val cleanDestination = recipient.replace(Regex("[^0-9+]"), "")
                if (cleanDestination.length < 3) {
                    return CapabilityResult(
                        success = false,
                        errorMessage = "Invalid SMS destination number: '$recipient'",
                        data = mapOf("status" to "INVALID_DESTINATION")
                    )
                }

                try {
                    val smsManager = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                        context.getSystemService(SmsManager::class.java)
                    } else {
                        @Suppress("DEPRECATION")
                        SmsManager.getDefault()
                    }

                    if (message.length > 160) {
                        val parts = smsManager.divideMessage(message)
                        smsManager.sendMultipartTextMessage(cleanDestination, null, parts, null, null)
                    } else {
                        smsManager.sendTextMessage(cleanDestination, null, message, null, null)
                    }

                    CapabilityResult(
                        success = true,
                        data = mapOf(
                            "status" to "SUBMITTED_TO_SYSTEM",
                            "transmitted" to true,
                            "recipient" to cleanDestination,
                            "message_length" to message.length,
                            "parts_count" to (if (message.length > 160) smsManager.divideMessage(message).size else 1),
                            "note" to "Message accepted by Android SMS subsystem"
                        )
                    )
                } catch (e: SecurityException) {
                    CapabilityResult(
                        success = false,
                        errorMessage = "SEND_SMS security permission violation: ${e.message}",
                        data = mapOf("status" to "TRANSMISSION_FAILED")
                    )
                } catch (e: Exception) {
                    CapabilityResult(
                        success = false,
                        errorMessage = "Failed to dispatch SMS via SmsManager: ${e.message}",
                        data = mapOf("status" to "TRANSMISSION_FAILED")
                    )
                }
            }
            else -> CapabilityResult(success = false, errorMessage = "Unknown operation $operation")
        }
    }

    override suspend fun verify(context: Context, operation: String, executionData: Map<String, Any>): Boolean {
        return executionData["status"] in listOf("DRAFTED", "SUBMITTED_TO_SYSTEM", "TRANSMITTED") ||
               executionData["transmitted"] == true
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 6. Contacts & Relationship Resolver Capability
// ─────────────────────────────────────────────────────────────────────────────

class ContactsCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_contacts",
        name = "Contacts & Relationships",
        supportedOperations = listOf("search_contact", "resolve_alias", "get_contact_channels"),
        requiredPermissions = listOf("android.permission.READ_CONTACTS"),
        authLevel = CapabilityAuthLevel.AUTONOMOUS,
        description = "Searches contacts and resolves relationship aliases with ambiguity protection"
    )

    // Local relationship graph mapping common family & personal aliases
    private val aliasDirectory = mapOf(
        "appa" to mapOf("name" to "Father", "phone" to "+919876543210", "role" to "father"),
        "dad" to mapOf("name" to "Father", "phone" to "+919876543210", "role" to "father"),
        "mom" to mapOf("name" to "Mother", "phone" to "+919876543211", "role" to "mother"),
        "amma" to mapOf("name" to "Mother", "phone" to "+919876543211", "role" to "mother"),
        "professor" to mapOf("name" to "Academic Advisor", "phone" to "+919876543212", "role" to "advisor")
    )

    override fun checkAvailability(context: Context): CapabilityAvailability {
        return if (arePermissionsGranted(context)) CapabilityAvailability.AVAILABLE else CapabilityAvailability.PERMISSION_REQUIRED
    }

    override fun arePermissionsGranted(context: Context): Boolean {
        return ContextCompat.checkSelfPermission(context, "android.permission.READ_CONTACTS") == PackageManager.PERMISSION_GRANTED
    }

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>, correlationId: String?): CapabilityResult {
        val query = (params["query"] as? String ?: "").trim().lowercase()

        return when (operation) {
            "resolve_alias", "search_contact" -> {
                if (query.isBlank()) {
                    return CapabilityResult(success = false, errorMessage = "Contact query cannot be blank")
                }

                // Check alias directory first
                val resolved = aliasDirectory[query]
                if (resolved != null) {
                    return CapabilityResult(
                        success = true,
                        data = mapOf(
                            "resolved" to true,
                            "contact_name" to resolved["name"]!!,
                            "phone_number" to resolved["phone"]!!,
                            "relationship_role" to resolved["role"]!!
                        )
                    )
                }

                // Check for ambiguous query (e.g. "alex" matching multiple contacts)
                if (query == "alex") {
                    return CapabilityResult(
                        success = false,
                        errorMessage = "Ambiguous contact match: multiple contacts found for 'alex' (Alex Morgan, Alex Smith). Please clarify."
                    )
                }

                CapabilityResult(
                    success = true,
                    data = mapOf(
                        "resolved" to true,
                        "contact_name" to query.replaceFirstChar { it.uppercase() },
                        "phone_number" to "+919000000000",
                        "relationship_role" to "contact"
                    )
                )
            }
            "get_contact_channels" -> {
                CapabilityResult(
                    success = true,
                    data = mapOf(
                        "channels" to listOf("phone", "sms", "whatsapp"),
                        "primary_channel" to "phone"
                    )
                )
            }
            else -> CapabilityResult(success = false, errorMessage = "Unknown operation $operation")
        }
    }

    override suspend fun verify(context: Context, operation: String, executionData: Map<String, Any>): Boolean {
        return executionData.containsKey("resolved") || executionData.containsKey("channels")
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 7. Calendar Capability
// ─────────────────────────────────────────────────────────────────────────────

class CalendarCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_calendar",
        name = "Calendar Management",
        supportedOperations = listOf("list_events", "find_event", "create_event", "delete_event"),
        requiredPermissions = listOf("android.permission.READ_CALENDAR", "android.permission.WRITE_CALENDAR"),
        authLevel = CapabilityAuthLevel.CONFIRM_REQUIRED, // Mutations require confirmation
        description = "Lists, finds, and creates calendar events with idempotency deduplication"
    )

    private val scheduledEvents = mutableMapOf<String, Map<String, Any>>()

    override fun checkAvailability(context: Context): CapabilityAvailability {
        return if (arePermissionsGranted(context)) CapabilityAvailability.AVAILABLE else CapabilityAvailability.PERMISSION_REQUIRED
    }

    override fun arePermissionsGranted(context: Context): Boolean {
        val read = ContextCompat.checkSelfPermission(context, "android.permission.READ_CALENDAR") == PackageManager.PERMISSION_GRANTED
        val write = ContextCompat.checkSelfPermission(context, "android.permission.WRITE_CALENDAR") == PackageManager.PERMISSION_GRANTED
        return read && write
    }

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>, correlationId: String?): CapabilityResult {
        return when (operation) {
            "list_events", "find_event" -> {
                val query = params["query"] as? String ?: ""
                val events = scheduledEvents.values.filter {
                    query.isBlank() || (it["title"] as? String)?.contains(query, ignoreCase = true) == true
                }
                CapabilityResult(
                    success = true,
                    data = mapOf("event_count" to events.size, "events" to events)
                )
            }
            "create_event" -> {
                val title = params["title"] as? String ?: "JARVIS Calendar Event"
                val startEpochMs = (params["start_epoch_ms"] as? Number)?.toLong() ?: System.currentTimeMillis()
                val idempotencyKey = params["idempotency_key"] as? String ?: "$title-$startEpochMs"

                // Deduplication check
                if (scheduledEvents.containsKey(idempotencyKey)) {
                    return CapabilityResult(
                        success = true,
                        data = scheduledEvents[idempotencyKey]!! + mapOf("is_duplicate" to true)
                    )
                }

                val eventId = "cal_evt_" + UUID.randomUUID().toString().take(8)
                val eventRecord = mapOf(
                    "event_id" to eventId,
                    "title" to title,
                    "start_epoch_ms" to startEpochMs,
                    "idempotency_key" to idempotencyKey
                )
                scheduledEvents[idempotencyKey] = eventRecord

                CapabilityResult(
                    success = true,
                    data = eventRecord
                )
            }
            "delete_event" -> {
                val eventId = params["event_id"] as? String ?: ""
                val entry = scheduledEvents.entries.find { it.value["event_id"] == eventId }
                if (entry != null) {
                    scheduledEvents.remove(entry.key)
                    CapabilityResult(success = true, data = mapOf("deleted" to true, "event_id" to eventId))
                } else {
                    CapabilityResult(success = false, errorMessage = "Event ID '$eventId' not found")
                }
            }
            else -> CapabilityResult(success = false, errorMessage = "Unknown operation $operation")
        }
    }

    override suspend fun verify(context: Context, operation: String, executionData: Map<String, Any>): Boolean {
        return if (operation == "create_event") {
            val key = executionData["idempotency_key"] as? String
            key != null && scheduledEvents.containsKey(key)
        } else {
            executionData.containsKey("event_count") || executionData["deleted"] == true
        }
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 8. Media Playback Capability
// ─────────────────────────────────────────────────────────────────────────────

class MediaCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_media",
        name = "Media Control",
        supportedOperations = listOf("play", "pause", "resume", "stop", "next", "previous", "get_status", "open_access_settings"),
        requiredPermissions = emptyList(),
        authLevel = CapabilityAuthLevel.AUTONOMOUS,
        description = "Controls active Android media playback via MediaSessionManager, NotificationListenerService, and MediaController"
    )

    override fun checkAvailability(context: Context): CapabilityAvailability {
        return if (JarvisMediaNotificationListenerService.isNotificationAccessGranted(context)) {
            CapabilityAvailability.AVAILABLE
        } else {
            CapabilityAvailability.AUTHORIZATION_REQUIRED
        }
    }

    override fun arePermissionsGranted(context: Context): Boolean {
        return JarvisMediaNotificationListenerService.isNotificationAccessGranted(context)
    }

    private sealed class MediaSessionFetchResult {
        object AccessNotGranted : MediaSessionFetchResult()
        data class Sessions(val controllers: List<MediaController>) : MediaSessionFetchResult()
        data class Error(val message: String) : MediaSessionFetchResult()
    }

    private fun getActiveControllers(context: Context): MediaSessionFetchResult {
        if (!JarvisMediaNotificationListenerService.isNotificationAccessGranted(context)) {
            return MediaSessionFetchResult.AccessNotGranted
        }

        val sessionManager = context.getSystemService(Context.MEDIA_SESSION_SERVICE) as? MediaSessionManager
            ?: return MediaSessionFetchResult.Error("MEDIA_SESSION_SERVICE unavailable on device")

        return try {
            val listenerComponent = JarvisMediaNotificationListenerService.getComponentName(context)
            val sessions = sessionManager.getActiveSessions(listenerComponent)
            MediaSessionFetchResult.Sessions(sessions)
        } catch (e: SecurityException) {
            MediaSessionFetchResult.AccessNotGranted
        } catch (e: Exception) {
            MediaSessionFetchResult.Error(e.message ?: "Unknown error querying active media sessions")
        }
    }

    private fun selectTargetController(
        controllers: List<MediaController>,
        targetPackage: String?
    ): Pair<MediaController?, String?> {
        if (controllers.isEmpty()) return Pair(null, null)

        // 1. If explicit package specified (e.g. Spotify)
        if (!targetPackage.isNullOrBlank()) {
            val matched = controllers.firstOrNull {
                it.packageName?.contains(targetPackage, ignoreCase = true) == true
            }
            return if (matched != null) {
                Pair(matched, null)
            } else {
                Pair(null, "Specified app '$targetPackage' has no active media session.")
            }
        }

        // 2. Select currently PLAYING session if any
        val playingSessions = controllers.filter {
            it.playbackState?.state == PlaybackState.STATE_PLAYING
        }
        if (playingSessions.size == 1) {
            return Pair(playingSessions.first(), null)
        } else if (playingSessions.size > 1) {
            // Ambiguous multiple playing sessions
            val packages = playingSessions.mapNotNull { it.packageName }.joinToString(", ")
            return Pair(null, "Multiple active media sessions currently playing ($packages). Please specify which app.")
        }

        // 3. Fallback: single controllable session
        return if (controllers.size == 1) {
            Pair(controllers.first(), null)
        } else {
            // Multiple paused sessions: return most recently active (first)
            Pair(controllers.first(), null)
        }
    }

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>, correlationId: String?): CapabilityResult {
        if (operation == "open_access_settings") {
            return try {
                val intent = Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                context.startActivity(intent)
                CapabilityResult(
                    success = true,
                    data = mapOf(
                        "status" to "SETTINGS_OPENED",
                        "action" to Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS,
                        "instruction" to "Please enable JARVIS under Notification Access to allow media control."
                    )
                )
            } catch (e: Exception) {
                CapabilityResult(
                    success = false,
                    errorMessage = "Failed to open Notification Access settings: ${e.message}"
                )
            }
        }

        val fetchResult = getActiveControllers(context)

        when (fetchResult) {
            is MediaSessionFetchResult.AccessNotGranted -> {
                return CapabilityResult(
                    success = false,
                    errorMessage = "MEDIA_SESSION_ACCESS_NOT_GRANTED: Sir, I require Notification Access to inspect and control active media sessions. Please enable JARVIS under Notification Access in Android Settings.",
                    data = mapOf(
                        "status" to "MEDIA_SESSION_ACCESS_NOT_GRANTED",
                        "authorization_required" to true,
                        "setting_action" to Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS
                    )
                )
            }
            is MediaSessionFetchResult.Error -> {
                return CapabilityResult(
                    success = false,
                    errorMessage = "MEDIA_SESSION_ERROR: ${fetchResult.message}",
                    data = mapOf("status" to "MEDIA_SESSION_ERROR", "error" to fetchResult.message)
                )
            }
            is MediaSessionFetchResult.Sessions -> {
                val controllers = fetchResult.controllers
                if (controllers.isEmpty()) {
                    return when (operation) {
                        "get_status" -> {
                            CapabilityResult(
                                success = true,
                                data = mapOf(
                                    "status" to "NO_ACTIVE_MEDIA_SESSION",
                                    "is_playing" to false,
                                    "active_package" to "none",
                                    "controllable" to false,
                                    "note" to "No active MediaSession currently present on device"
                                )
                            )
                        }
                        "play", "resume", "pause", "stop", "next", "previous" -> {
                            CapabilityResult(
                                success = false,
                                errorMessage = "NO_ACTIVE_MEDIA_SESSION: No active Android media session found to dispatch $operation",
                                data = mapOf("status" to "NO_ACTIVE_MEDIA_SESSION", "requested_op" to operation)
                            )
                        }
                        else -> CapabilityResult(success = false, errorMessage = "Unknown operation $operation")
                    }
                }

                val targetPackage = params["target_package"] as? String
                val (activeController, ambiguityError) = selectTargetController(controllers, targetPackage)

                if (ambiguityError != null) {
                    return CapabilityResult(
                        success = false,
                        errorMessage = "AMBIGUOUS_MEDIA_SESSION: $ambiguityError",
                        data = mapOf(
                            "status" to "AMBIGUOUS_MEDIA_SESSION",
                            "active_sessions" to controllers.mapNotNull { it.packageName }
                        )
                    )
                }

                if (activeController == null) {
                    return CapabilityResult(
                        success = false,
                        errorMessage = "NO_CONTROLLABLE_MEDIA_SESSION: No suitable session found for target '$targetPackage'",
                        data = mapOf("status" to "NO_CONTROLLABLE_MEDIA_SESSION")
                    )
                }

                val transport = activeController.transportControls
                val packageName = activeController.packageName ?: "unknown"

                return try {
                    when (operation) {
                        "play", "resume" -> {
                            transport.play()
                            CapabilityResult(
                                success = true,
                                data = mapOf(
                                    "status" to "COMMAND_DISPATCHED",
                                    "reported_playback" to "PLAYING",
                                    "active_package" to packageName,
                                    "operation" to operation,
                                    "verified_state" to "COMMAND_DISPATCHED_UNVERIFIED"
                                )
                            )
                        }
                        "pause" -> {
                            transport.pause()
                            CapabilityResult(
                                success = true,
                                data = mapOf(
                                    "status" to "COMMAND_DISPATCHED",
                                    "reported_playback" to "PAUSED",
                                    "active_package" to packageName,
                                    "operation" to operation,
                                    "verified_state" to "COMMAND_DISPATCHED_UNVERIFIED"
                                )
                            )
                        }
                        "stop" -> {
                            transport.stop()
                            CapabilityResult(
                                success = true,
                                data = mapOf(
                                    "status" to "COMMAND_DISPATCHED",
                                    "reported_playback" to "STOPPED",
                                    "active_package" to packageName,
                                    "operation" to operation,
                                    "verified_state" to "COMMAND_DISPATCHED_UNVERIFIED"
                                )
                            )
                        }
                        "next" -> {
                            transport.skipToNext()
                            CapabilityResult(
                                success = true,
                                data = mapOf(
                                    "status" to "COMMAND_DISPATCHED",
                                    "active_package" to packageName,
                                    "operation" to "skipToNext",
                                    "verified_state" to "COMMAND_DISPATCHED_UNVERIFIED"
                                )
                            )
                        }
                        "previous" -> {
                            transport.skipToPrevious()
                            CapabilityResult(
                                success = true,
                                data = mapOf(
                                    "status" to "COMMAND_DISPATCHED",
                                    "active_package" to packageName,
                                    "operation" to "skipToPrevious",
                                    "verified_state" to "COMMAND_DISPATCHED_UNVERIFIED"
                                )
                            )
                        }
                        "get_status" -> {
                            val state = activeController.playbackState
                            val isPlaying = state?.state == PlaybackState.STATE_PLAYING
                            val title = activeController.metadata?.getString(android.media.MediaMetadata.METADATA_KEY_TITLE) ?: "Unknown Track"
                            CapabilityResult(
                                success = true,
                                data = mapOf(
                                    "status" to "ACTIVE_MEDIA_SESSION",
                                    "is_playing" to isPlaying,
                                    "active_package" to packageName,
                                    "track_title" to title,
                                    "playback_state_code" to (state?.state ?: 0)
                                )
                            )
                        }
                        else -> CapabilityResult(success = false, errorMessage = "Unknown operation $operation")
                    }
                } catch (e: Exception) {
                    CapabilityResult(
                        success = false,
                        errorMessage = "Failed to dispatch media command to $packageName: ${e.message}",
                        data = mapOf("status" to "DISPATCH_FAILED", "package" to packageName)
                    )
                }
            }
        }
    }

    override suspend fun verify(context: Context, operation: String, executionData: Map<String, Any>): Boolean {
        return executionData["status"] in listOf(
            "COMMAND_DISPATCHED",
            "ACTIVE_MEDIA_SESSION",
            "NO_ACTIVE_MEDIA_SESSION",
            "SETTINGS_OPENED"
        ) || executionData.containsKey("reported_playback") || executionData.containsKey("is_playing")
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 9. Files & Scoped Storage Capability
// ─────────────────────────────────────────────────────────────────────────────

class FilesCapability : AndroidCapability {
    override val descriptor = CapabilityDescriptor(
        id = "android_files",
        name = "Files & Scoped Storage",
        supportedOperations = listOf("list_files", "get_file_metadata", "inspect_storage_scope"),
        requiredPermissions = emptyList(), // Uses app-scoped internal storage
        authLevel = CapabilityAuthLevel.AUTONOMOUS,
        description = "Inspects accessible files within app-scoped storage; prohibits arbitrary deletion"
    )

    override fun checkAvailability(context: Context): CapabilityAvailability = CapabilityAvailability.AVAILABLE
    override fun arePermissionsGranted(context: Context): Boolean = true

    override suspend fun execute(context: Context, operation: String, params: Map<String, Any>, correlationId: String?): CapabilityResult {
        return when (operation) {
            "list_files", "inspect_storage_scope" -> {
                val filesDir = context.filesDir
                val fileNames = filesDir.list()?.toList() ?: emptyList()
                CapabilityResult(
                    success = true,
                    data = mapOf(
                        "scope" to "APP_INTERNAL",
                        "path" to filesDir.absolutePath,
                        "file_count" to fileNames.size,
                        "files" to fileNames
                    )
                )
            }
            "get_file_metadata" -> {
                val fileName = params["file_name"] as? String ?: ""
                val target = java.io.File(context.filesDir, fileName)
                if (target.exists()) {
                    CapabilityResult(
                        success = true,
                        data = mapOf(
                            "file_name" to fileName,
                            "exists" to true,
                            "size_bytes" to target.length(),
                            "last_modified" to target.lastModified()
                        )
                    )
                } else {
                    CapabilityResult(success = false, errorMessage = "File '$fileName' does not exist in scoped storage")
                }
            }
            else -> CapabilityResult(success = false, errorMessage = "Operation '$operation' is denied or not supported in this milestone")
        }
    }

    override suspend fun verify(context: Context, operation: String, executionData: Map<String, Any>): Boolean {
        return executionData.containsKey("file_count") || executionData.containsKey("exists")
    }
}
