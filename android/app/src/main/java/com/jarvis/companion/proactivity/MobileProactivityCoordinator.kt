package com.jarvis.companion.proactivity

import android.content.Context
import android.util.Log
import com.jarvis.companion.context.MobileContextAggregator
import com.jarvis.companion.event.EventImportance
import com.jarvis.companion.event.EventSensitivity
import com.jarvis.companion.event.MobileEventEnvelope
import com.jarvis.companion.state.MobileStateStore
import com.jarvis.companion.voice.VoiceInteractionController
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.TimeZone

/**
 * MobileProactivityCoordinator
 *
 * Central coordinator for Android proactive intelligence:
 * 1. Receives normalized notification / system events (strictly UNTRUSTED DATA).
 * 2. Collects device context snapshot via MobileContextAggregator.
 * 3. Evaluates proactivity policy via MobileProactivityEvaluator.
 * 4. Routes delivery: silent log, status notification, HUD, or spoken alert via VoiceInteractionController.
 * 5. Persists durable events into MobileStateStore outbox for Core synchronization.
 *
 * Architectural Invariant:
 * Zero capability execution. A notification payload NEVER calls SemanticIntentParser or SecurityGate directly.
 */
class MobileProactivityCoordinator(
    private val context: Context,
    private val scope: CoroutineScope,
    private val contextAggregator: MobileContextAggregator,
    private val evaluator: MobileProactivityEvaluator,
    private val stateStore: MobileStateStore,
    private val voiceController: VoiceInteractionController?
) {
    companion object {
        private const val TAG = "MobileProactivityCoord"
        private val ISO_DATE_FORMAT = SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US).apply {
            timeZone = TimeZone.getTimeZone("UTC")
        }
    }

    private data class NotificationRecord(
        val contentDigest: String,
        val postTimeMs: Long,
        val announcedImportance: EventImportance
    )

    private val notificationRecords = mutableMapOf<String, NotificationRecord>()

    fun onNotificationRemoved(notificationKey: String) {
        notificationRecords.remove(notificationKey)
    }

    private fun computeSha256Digest(input: String): String {
        val digest = java.security.MessageDigest.getInstance("SHA-256")
        val bytes = digest.digest(input.toByteArray(Charsets.UTF_8))
        return bytes.joinToString("") { "%02x".format(it) }
    }

    /**
     * Entry point for incoming Android notifications from JarvisMediaNotificationListenerService.
     */
    fun onNotificationReceived(
        notificationKey: String,
        packageName: String,
        title: String,
        text: String,
        category: String?,
        isOngoing: Boolean
    ) {
        // Skip ongoing persistent notifications (e.g. download progress, active media session)
        if (isOngoing) return

        // Sanitize untrusted input strings
        val cleanTitle = sanitizeText(title)
        val cleanText = sanitizeText(text)

        // Classify importance and sensitivity based on package and metadata
        val (importance, sensitivity, isDurable) = classifyNotification(packageName, cleanTitle, cleanText, category)

        // Content-aware deduplication with deterministic collision-safe SHA-256 digest:
        // If the exact same title & text are posted again under the same key without escalation, suppress announcement
        val contentDigest = computeSha256Digest("$cleanTitle:$cleanText")
        val existing = notificationRecords[notificationKey]
        if (existing != null && existing.contentDigest == contentDigest && importance.ordinal <= existing.announcedImportance.ordinal) {
            Log.d(TAG, "Duplicate notification update ignored for key: $notificationKey")
            return
        }

        // Bound map size
        if (notificationRecords.size > 500) {
            notificationRecords.clear()
        }
        notificationRecords[notificationKey] = NotificationRecord(
            contentDigest = contentDigest,
            postTimeMs = System.currentTimeMillis(),
            announcedImportance = importance
        )

        scope.launch(Dispatchers.Default) {
            processEvent(
                eventType = "mobile.notification",
                title = cleanTitle,
                body = cleanText,
                importance = importance,
                sensitivity = sensitivity,
                durable = isDurable,
                payload = mapOf(
                    "package_name" to packageName,
                    "notification_key" to notificationKey,
                    "category" to (category ?: "unknown")
                )
            )
        }
    }

    /**
     * Process an arbitrary mobile event (battery, telephony, system).
     */
    suspend fun processEvent(
        eventType: String,
        title: String,
        body: String,
        importance: EventImportance,
        sensitivity: EventSensitivity,
        durable: Boolean,
        payload: Map<String, Any>
    ) {
        // 1. Snapshot current device state
        val contextSnapshot = contextAggregator.captureSnapshot()

        // 2. Evaluate policy
        val decision = evaluator.evaluate(
            importance = importance,
            sensitivity = sensitivity,
            rawTitle = title,
            rawBody = body,
            context = contextSnapshot
        )

        Log.i(TAG, "Event '$eventType' evaluated -> channel=${decision.channel}, reason='${decision.reason}'")

        // 3. Persist durable event into local outbox journal
        if (durable) {
            val envelope = MobileEventEnvelope(
                eventType = eventType,
                timestampUtc = ISO_DATE_FORMAT.format(Date()),
                sequenceNum = 0, // Assigned monotonically by MobileStateStore
                durable = true,
                importance = importance,
                sensitivity = sensitivity,
                payload = payload + mapOf("title" to title, "body" to body)
            )
            stateStore.enqueueOutboxEvent(envelope)
        }

        // 4. Dispatch intervention to channel
        when (decision.channel) {
            DeliveryChannel.SILENT_LOG -> {
                // Silently logged
            }

            DeliveryChannel.STATUS_BAR_NOTIFICATION -> {
                Log.d(TAG, "Status notification: [${decision.displayTitle}] ${decision.displayText}")
            }

            DeliveryChannel.HEADS_UP_NOTIFICATION -> {
                Log.d(TAG, "Heads-up notification: [${decision.displayTitle}] ${decision.displayText}")
            }

            DeliveryChannel.HEADPHONE_SPEECH, DeliveryChannel.SPEAKER_SPEECH -> {
                val speech = decision.spokenText
                if (!speech.isNullOrBlank() && voiceController != null) {
                    voiceController.handleProactiveIntervention(speech, sensitivity)
                }
            }
        }
    }

    private fun sanitizeText(input: String): String {
        return input.replace(Regex("[\\p{Cntrl}&&[^\r\n\t]]"), "").trim()
    }

    private fun classifyNotification(
        packageName: String,
        title: String,
        text: String,
        category: String?
    ): Triple<EventImportance, EventSensitivity, Boolean> {
        val lowerPkg = packageName.lowercase()
        val lowerText = text.lowercase()
        val lowerTitle = title.lowercase()

        // Telephony / Missed call
        if (lowerPkg.contains("dialer") || lowerPkg.contains("telecom") || category == "missed_call") {
            return Triple(EventImportance.IMPORTANT, EventSensitivity.CONFIDENTIAL, true)
        }

        // Emergency / Security alarms
        if (category == "alarm" || lowerTitle.contains("emergency") || lowerText.contains("emergency") || lowerText.contains("security alert")) {
            return Triple(EventImportance.CRITICAL, EventSensitivity.CONFIDENTIAL, true)
        }

        // Messaging apps (WhatsApp, Telegram, Signal, SMS)
        if (lowerPkg.contains("whatsapp") || lowerPkg.contains("mms") || lowerPkg.contains("messaging") || lowerPkg.contains("telegram")) {
            return Triple(EventImportance.IMPORTANT, EventSensitivity.CONFIDENTIAL, true)
        }

        // Calendar / Reminders
        if (lowerPkg.contains("calendar") || category == "reminder" || category == "event") {
            return Triple(EventImportance.IMPORTANT, EventSensitivity.INTERNAL, true)
        }

        // Default: normal/internal/ephemeral
        return Triple(EventImportance.NORMAL, EventSensitivity.INTERNAL, false)
    }
}
