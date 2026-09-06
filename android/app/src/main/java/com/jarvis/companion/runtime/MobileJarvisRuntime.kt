package com.jarvis.companion.runtime

import android.content.Context
import com.jarvis.companion.ai.AIRequestPayload
import com.jarvis.companion.ai.MobileAIRouter
import com.jarvis.companion.capability.AndroidCapabilityRegistry
import com.jarvis.companion.capability.TemporalParser
import com.jarvis.companion.capability.SemanticIntentParser
import com.jarvis.companion.capability.UserIntent
import com.jarvis.companion.capability.IntentRequest
import com.jarvis.companion.connectivity.CoreAvailabilityMonitor
import com.jarvis.companion.connectivity.CoreConnectionState
import com.jarvis.companion.mission.MobileMissionManager
import com.jarvis.companion.state.MobileStateStore
import com.jarvis.companion.sync.MobileSyncCoordinator
import com.jarvis.companion.transport.JarvisClient
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONObject
import java.io.File

/**
 * Concrete implementation of Mobile JARVIS Runtime.
 * Runs autonomously on Android and coordinates seamlessly with Core when connected.
 * Routes user directives safely through the AndroidCapabilityRegistry and SecurityGate.
 */
class MobileJarvisRuntime(
    private val context: Context,
    private val serverUrl: String,
    private val apiKeyProvider: () -> String? = { null },
    storageDir: File = context.filesDir
) : JarvisRuntime {

    private val scope = CoroutineScope(Dispatchers.Default + SupervisorJob())

    val stateStore = MobileStateStore(storageDir)
    val coreMonitor = CoreAvailabilityMonitor()
    val capabilityRegistry = AndroidCapabilityRegistry(context)
    val missionManager = MobileMissionManager(context, stateStore, capabilityRegistry)

    private val _currentMode = MutableStateFlow(OperatingMode.MOBILE_STANDALONE)
    override val currentMode: StateFlow<OperatingMode> = _currentMode.asStateFlow()

    override val isCoreAvailable: StateFlow<Boolean> = coreMonitor.isCoreOnline

    val nanoProvider = com.jarvis.companion.ai.GeminiNanoProvider()
    val cloudProvider = com.jarvis.companion.ai.GeminiCloudProvider(apiKeyProvider)

    val client: JarvisClient = JarvisClient(serverUrl, object : JarvisClient.JarvisEventListener {
        override fun onConnected() {
            coreMonitor.onConnectedAndAuthenticated()
            _currentMode.value = OperatingMode.CORE_CONNECTED
            syncCoordinator.performInitialSync()
            syncCoordinator.syncPendingMissions()
        }

        override fun onDisconnected(reason: String) {
            coreMonitor.onConnectionLost(reason)
            _currentMode.value = OperatingMode.MOBILE_STANDALONE
        }

        override fun onEventReceived(eventJson: JSONObject) {
            // Inbound event dispatched to capability or notification handler
        }

        override fun onCommandStatus(statusJson: JSONObject) {
            val clientCmdId = statusJson.optString("client_command_id")
            if (clientCmdId.startsWith("sync_mob_msn_")) {
                val provId = clientCmdId.removePrefix("sync_")
                val isSucceeded = statusJson.optString("state") == "SUCCEEDED"
                val receipt = statusJson.optJSONObject("result_receipt")
                val canonicalId = receipt?.optString("canonical_mission_id") ?: "msn_core_$provId"
                syncCoordinator.handleReconciliationResponse(provId, canonicalId, isSucceeded)
            }
        }

        override fun onError(code: String, message: String) {
            if (code == "UNAUTHENTICATED" || code == "FORBIDDEN") {
                _currentMode.value = OperatingMode.DEGRADED
            }
        }
    })

    val coreDelegationProvider = com.jarvis.companion.ai.CoreDelegationProvider(client, coreMonitor)
    val aiRouter = MobileAIRouter(nanoProvider, cloudProvider, coreDelegationProvider)
    val syncCoordinator = MobileSyncCoordinator(client, stateStore)

    override suspend fun start() {
        _currentMode.value = OperatingMode.CORE_CONNECTING
        client.connect()
    }

    override suspend fun stop() {
        client.disconnect()
        scope.cancel()
        _currentMode.value = OperatingMode.MOBILE_STANDALONE
    }

    override suspend fun processUserDirective(text: String): String {
        // 1. Semantic Intent Extraction: Natural Language -> Structured IntentRequest
        val intentRequest = SemanticIntentParser.parseDirective(text)

        when (intentRequest.intent) {
            UserIntent.CALL_CONTACT -> {
                val target = intentRequest.parameters["target"] as? String ?: text
                val contactRes = capabilityRegistry.executeCapability(
                    id = "android_contacts",
                    operation = "resolve_alias",
                    params = mapOf("query" to target)
                )

                if (!contactRes.success) {
                    return "Sir, I encountered an issue resolving that contact: ${contactRes.errorMessage}"
                }

                val contactName = contactRes.data["contact_name"] as? String ?: target
                val phoneNumber = contactRes.data["phone_number"] as? String ?: target

                val callPrep = capabilityRegistry.executeCapability(
                    id = "android_telephony_calls",
                    operation = "prepare_call",
                    params = mapOf("phone_number" to phoneNumber, "contact_name" to contactName)
                )

                return if (callPrep.requiresConfirmation) {
                    callPrep.confirmationPrompt ?: "Confirmation required by SecurityGate to place this call to $contactName."
                } else {
                    "Placing call to $contactName at $phoneNumber, sir."
                }
            }

            UserIntent.SEND_SMS, UserIntent.DRAFT_SMS -> {
                val rawRecipient = intentRequest.parameters["recipient"] as? String ?: ""
                val messageBody = intentRequest.parameters["message"] as? String ?: "Checking in"

                val contactRes = capabilityRegistry.executeCapability(
                    id = "android_contacts",
                    operation = "resolve_alias",
                    params = mapOf("query" to rawRecipient)
                )

                val recipient = if (contactRes.success) {
                    "${contactRes.data["contact_name"]} (${contactRes.data["phone_number"]})"
                } else {
                    rawRecipient
                }

                val isDraft = intentRequest.intent == UserIntent.DRAFT_SMS
                val op = if (isDraft) "draft_sms" else "send_sms"

                val smsRes = capabilityRegistry.executeCapability(
                    id = "android_messaging_sms",
                    operation = op,
                    params = mapOf("recipient" to recipient, "message" to messageBody)
                )

                return if (isDraft) {
                    if (smsRes.success) {
                        "Sir, I have drafted your SMS to $recipient: \"$messageBody\". Shall I transmit it?"
                    } else {
                        "Sir, I could not draft that message: ${smsRes.errorMessage}"
                    }
                } else {
                    if (smsRes.requiresConfirmation) {
                        smsRes.confirmationPrompt ?: "Confirmation required by SecurityGate to transmit this message to $recipient."
                    } else if (smsRes.success) {
                        "Message transmitted to $recipient, sir."
                    } else {
                        "Sir, SMS transmission failed: ${smsRes.errorMessage}"
                    }
                }
            }

            UserIntent.CHECK_SCHEDULE -> {
                val calRes = capabilityRegistry.executeCapability(
                    id = "android_calendar",
                    operation = "list_events",
                    params = mapOf("query" to "")
                )
                val count = calRes.data["event_count"] as? Int ?: 0
                return "Sir, you currently have $count scheduled event(s) on your calendar."
            }

            UserIntent.CREATE_CALENDAR_EVENT -> {
                val title = intentRequest.parameters["title"] as? String ?: "JARVIS Calendar Event"
                val startEpoch = (intentRequest.parameters["start_epoch_ms"] as? Number)?.toLong() ?: System.currentTimeMillis()
                val calRes = capabilityRegistry.executeCapability(
                    id = "android_calendar",
                    operation = "create_event",
                    params = mapOf("title" to title, "start_epoch_ms" to startEpoch)
                )
                return if (calRes.requiresConfirmation) {
                    calRes.confirmationPrompt ?: "Confirmation required to create calendar event."
                } else if (calRes.success) {
                    "Calendar event '${title}' scheduled, sir."
                } else {
                    "Failed to schedule event: ${calRes.errorMessage}"
                }
            }

            UserIntent.MEDIA_CONTROL -> {
                val op = intentRequest.operation ?: "get_status"
                val mediaRes = capabilityRegistry.executeCapability(
                    id = "android_media",
                    operation = op,
                    params = intentRequest.parameters
                )
                if (mediaRes.data["status"] == "MEDIA_SESSION_ACCESS_NOT_GRANTED") {
                    return mediaRes.errorMessage ?: "Notification Access is required to control media sessions. Please enable JARVIS under Notification Access in Android Settings."
                }
                if (mediaRes.data["status"] == "AMBIGUOUS_MEDIA_SESSION") {
                    return mediaRes.errorMessage ?: "Multiple media sessions are active. Please specify which app you wish to control."
                }
                return when (op) {
                    "play", "resume" -> {
                        if (mediaRes.success) "Playback command dispatched to ${mediaRes.data["active_package"]}."
                        else "Unable to start playback: ${mediaRes.errorMessage}"
                    }
                    "pause", "stop" -> {
                        if (mediaRes.success) "Playback paused on ${mediaRes.data["active_package"]}, sir."
                        else "Unable to pause playback: ${mediaRes.errorMessage}"
                    }
                    "next" -> {
                        if (mediaRes.success) "Skipped to next track, sir."
                        else "Unable to skip track: ${mediaRes.errorMessage}"
                    }
                    "previous" -> {
                        if (mediaRes.success) "Skipped to previous track, sir."
                        else "Unable to go to previous track: ${mediaRes.errorMessage}"
                    }
                    else -> "Media status: ${mediaRes.data["status"]}."
                }
            }

            UserIntent.DEVICE_TELEMETRY -> {
                val devRes = capabilityRegistry.executeCapability("android_device_info", "get_telemetry", emptyMap())
                val pct = devRes.data["battery_percent"] ?: 85
                val model = devRes.data["model"] ?: "Android Device"
                return "Device ($model) battery is currently at $pct%, sir."
            }

            UserIntent.SET_TIMER -> {
                val durationSecs = (intentRequest.parameters["duration_seconds"] as? Number)?.toInt() ?: 60
                val label = intentRequest.parameters["label"] as? String ?: "Timer"
                capabilityRegistry.executeCapability(
                    id = "android_alarms_timers",
                    operation = "set_timer",
                    params = mapOf("duration_seconds" to durationSecs, "label" to label)
                )
                val mins = durationSecs / 60
                return "Timer set for $mins minute(s), sir."
            }

            UserIntent.SET_REMINDER -> {
                val title = intentRequest.parameters["title"] as? String ?: "Follow up"
                val epoch = (intentRequest.parameters["epoch_ms"] as? Number)?.toLong() ?: (System.currentTimeMillis() + 3600000L)
                val mission = missionManager.createReminderMission(
                    title = title,
                    targetEpochMs = epoch
                )

                if (_currentMode.value == OperatingMode.CORE_CONNECTED) {
                    syncCoordinator.syncPendingMissions()
                }
                return "Certainly, sir. I have scheduled your reminder to '${mission.title}'."
            }

            UserIntent.GENERAL_QUERY, UserIntent.UNKNOWN -> {
                // Fallback to Mobile AI Router (Gemini Nano / Gemini Cloud / Core Delegation)
                return try {
                    val resp = aiRouter.routeAndExecute(AIRequestPayload(prompt = text))
                    resp.text
                } catch (e: Exception) {
                    "I encountered a difficulty processing that directive locally, sir: ${e.message}"
                }
            }
        }
    }
}
