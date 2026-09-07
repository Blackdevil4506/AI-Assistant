package com.jarvis.companion.voice

import android.content.Context
import android.util.Log
import com.jarvis.companion.ai.CoreDelegationProvider
import com.jarvis.companion.ai.MobileAIRouter
import com.jarvis.companion.ai.ModelOutputValidator
import com.jarvis.companion.capability.AndroidCapabilityRegistry
import com.jarvis.companion.capability.IntentRequest
import com.jarvis.companion.capability.SemanticIntentParser
import com.jarvis.companion.capability.UserIntent
import com.jarvis.companion.connectivity.CoreAvailabilityMonitor
import com.jarvis.companion.conversation.ConversationalContextManager
import com.jarvis.companion.mission.MobileMissionManager
import com.jarvis.companion.sync.MobileSyncCoordinator
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

/**
 * Dedicated orchestration controller for Mobile JARVIS voice interactions.
 *
 * Responsibilities:
 * 1. Coordinates voice pipeline (VoiceSessionManager) and ConversationalContextManager.
 * 2. Processes voice directives:
 *    - Context resolution (pending confirmations, cancellations)
 *    - Intelligence routing (SemanticIntentParser / MobileAIRouter)
 *    - Model output validation (ModelOutputValidator)
 *    - Capability resolution (local Android capability vs Core capability)
 *    - SecurityGate enforcement and idempotency checks
 *    - Core delegation handoff (via CoreDelegationProvider / canonical MissionStore)
 *    - Response routing (TTS spoken output with barge-in, notification, prompt)
 */
class VoiceInteractionController(
    private val context: Context,
    private val scope: CoroutineScope,
    val sessionManager: VoiceSessionManager,
    val contextManager: ConversationalContextManager,
    val capabilityRegistry: AndroidCapabilityRegistry,
    val coreMonitor: CoreAvailabilityMonitor,
    val coreDelegationProvider: CoreDelegationProvider,
    val aiRouter: MobileAIRouter,
    val missionManager: MobileMissionManager,
    val syncCoordinator: MobileSyncCoordinator
) {

    companion object {
        private const val TAG = "VoiceController"
    }

    private val processedUtteranceIds = mutableSetOf<String>()
    @Volatile
    private var isLockScreenActive: Boolean = false
    @Volatile
    private var isActiveCallOngoing: Boolean = false

    fun setLockScreenContext(isLocked: Boolean) {
        isLockScreenActive = isLocked
    }

    fun setActiveCallContext(isActiveCall: Boolean) {
        isActiveCallOngoing = isActiveCall
    }

    fun isLockScreen(): Boolean = isLockScreenActive
    fun isActiveCall(): Boolean = isActiveCallOngoing

    /**
     * Endpoint-Authoritative Final Privacy Filter:
     * Real-time lock-screen and telephony state dictates local presentation safety.
     */
    fun filterResponseForPresentation(rawResponse: String, classification: String = "INTERNAL"): String {
        if (isActiveCallOngoing) {
            Log.i(TAG, "Suppressed spoken response due to active phone call.")
            return ""
        }
        if (isLockScreenActive && (classification == "CONFIDENTIAL" || classification == "RESTRICTED")) {
            return "Sir, you have received confidential information on your workstation. Please unlock your device to review."
        }
        return rawResponse
    }

    init {
        // Wire incoming recognized voice commands
        sessionManager.setCommandListener { utteranceText, utteranceId ->
            scope.launch(Dispatchers.Default) {
                handleVoiceDirective(utteranceText, utteranceId)
            }
        }

        sessionManager.setErrorListener { errorMsg ->
            Log.w(TAG, "Voice session error: $errorMsg")
        }
    }

    /**
     * Start the voice interaction controller in wake-word listening mode.
     */
    fun start() {
        sessionManager.startWakeWordListening()
    }

    /**
     * Stop the voice interaction controller.
     */
    fun stop() {
        sessionManager.stopSession()
        contextManager.clearPendingConfirmation()
    }

    /**
     * Core voice processing pipeline for a user directive.
     */
    suspend fun handleVoiceDirective(text: String, utteranceId: String = "manual"): String {
        val trimmed = text.trim()
        if (trimmed.isBlank()) return ""

        // 1. Voice Command Idempotency
        if (utteranceId != "manual" && processedUtteranceIds.contains(utteranceId)) {
            Log.w(TAG, "Duplicate voice utterance ignored: $utteranceId")
            return "Command already processed, sir."
        }
        if (utteranceId != "manual") {
            processedUtteranceIds.add(utteranceId)
        }

        // 2. Conversational Context Resolution (Confirmations / Cancellations)
        val contextResolution = contextManager.evaluateUtterance(trimmed)
        when (contextResolution) {
            is ConversationalContextManager.ConfirmationResolution.Confirmed -> {
                val confirmedRequest = contextResolution.intentRequest
                val response = executeConfirmedAction(confirmedRequest)
                sessionManager.speakResponse(response)
                return response
            }
            is ConversationalContextManager.ConfirmationResolution.Cancelled -> {
                val response = "Operation cancelled, sir."
                sessionManager.speakResponse(response)
                return response
            }
            is ConversationalContextManager.ConfirmationResolution.Expired -> {
                val response = "The previous confirmation window has expired, sir. Please repeat the request."
                sessionManager.speakResponse(response)
                return response
            }
            is ConversationalContextManager.ConfirmationResolution.NoPendingAction -> {
                // If user said an affirmative like "yes" or "proceed" with no pending action, do NOT execute arbitrary actions
                if (contextManager.classifyConfirmation(trimmed) == com.jarvis.companion.conversation.ConfirmationIntent.CONFIRM) {
                    val response = "There is currently no action awaiting your confirmation, sir."
                    sessionManager.speakResponse(response)
                    return response
                }
                // Otherwise proceed to general intent understanding
            }
            is ConversationalContextManager.ConfirmationResolution.UnrelatedDirective -> {
                // User spoke an entirely new directive while confirmation was active; dropped old context and continue
            }
        }

        // 3. Intelligence Tier: Natural Language Intent Extraction
        val candidateIntent = SemanticIntentParser.parseDirective(trimmed)

        // 4. Model Output Validation: Verify intent schema before registry or capability execution
        val validation = ModelOutputValidator.validateIntent(candidateIntent, capabilityRegistry)
        val validatedIntent = when (validation) {
            is ModelOutputValidator.ValidationResult.Valid -> validation.intentRequest
            is ModelOutputValidator.ValidationResult.Rejected -> {
                val errorMsg = "Sir, that request could not be validated: ${validation.reason}"
                sessionManager.speakResponse(errorMsg)
                return errorMsg
            }
        }

        // 5. Capability Resolution & Location Decider
        val response = resolveAndExecute(validatedIntent, trimmed, utteranceId)
        val presentedResponse = filterResponseForPresentation(response)
        if (presentedResponse.isNotBlank()) {
            sessionManager.speakResponse(presentedResponse)
        }

        // 6. Conversational Continuity: Publish completed turn to Core EventBus
        if (coreMonitor.isCoreOnline.value && response.isNotBlank()) {
            try {
                syncCoordinator.publishConversationTurn(
                    userUtterance = trimmed,
                    jarvisResponse = response,
                    classification = "INTERNAL"
                )
            } catch (e: Exception) {
                Log.w(TAG, "Failed to publish conversation turn to Core: ${e.message}")
            }
        }

        return response
    }

    private suspend fun resolveAndExecute(intentRequest: IntentRequest, rawText: String, utteranceId: String): String {
        return when (intentRequest.intent) {
            UserIntent.WORKSPACE_QUERY -> {
                // Requires Sovereign Windows Core capability
                if (coreMonitor.isCoreOnline.value) {
                    try {
                        val corePayload = com.jarvis.companion.ai.AIRequestPayload(prompt = rawText)
                        val resp = coreDelegationProvider.generateResponse(corePayload)
                        resp.text
                    } catch (e: Exception) {
                        "Sir, communication with Core failed during the query: ${e.message}"
                    }
                } else {
                    // Truthful failure without fabricating success
                    "Sir, searching workstation files and workspace resources requires Windows Core, which is currently offline."
                }
            }

            UserIntent.CALL_CONTACT -> {
                val target = intentRequest.parameters["target"] as? String ?: rawText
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

                if (callPrep.requiresConfirmation) {
                    val prompt = callPrep.confirmationPrompt ?: "Shall I place the call to $contactName at $phoneNumber, sir?"
                    val initiateRequest = IntentRequest(
                        intent = UserIntent.CALL_CONTACT,
                        capabilityId = "android_telephony_calls",
                        operation = "initiate_call",
                        parameters = mapOf("phone_number" to phoneNumber, "contact_name" to contactName),
                        source = "voice_telephony"
                    )
                    contextManager.setPendingConfirmation(initiateRequest, prompt)
                    prompt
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
                val recipientName = if (contactRes.success) contactRes.data["contact_name"] as? String ?: rawRecipient else rawRecipient
                val recipientPhone = if (contactRes.success) contactRes.data["phone_number"] as? String ?: rawRecipient else rawRecipient

                val isDraft = intentRequest.intent == UserIntent.DRAFT_SMS
                if (isDraft) {
                    val smsRes = capabilityRegistry.executeCapability(
                        id = "android_messaging_sms",
                        operation = "draft_sms",
                        params = mapOf("recipient" to recipientPhone, "message" to messageBody)
                    )
                    if (smsRes.success) "Sir, I have drafted your message to $recipientName: \"$messageBody\"."
                    else "Unable to draft message: ${smsRes.errorMessage}"
                } else {
                    // Send requires explicit confirmation
                    val prompt = "Confirm transmitting SMS to $recipientName ($recipientPhone): \"$messageBody\", sir?"
                    val sendRequest = IntentRequest(
                        intent = UserIntent.SEND_SMS,
                        capabilityId = "android_messaging_sms",
                        operation = "send_sms",
                        parameters = mapOf("recipient" to recipientPhone, "message" to messageBody),
                        source = "voice_messaging"
                    )
                    contextManager.setPendingConfirmation(sendRequest, prompt)
                    prompt
                }
            }

            UserIntent.CHECK_SCHEDULE -> {
                val calRes = capabilityRegistry.executeCapability("android_calendar", "list_events", emptyMap())
                if (calRes.success) {
                    val count = calRes.data["event_count"] ?: 0
                    "You have $count calendar event(s) scheduled, sir."
                } else {
                    "Unable to access calendar: ${calRes.errorMessage}"
                }
            }

            UserIntent.MEDIA_CONTROL -> {
                val op = intentRequest.operation ?: "get_status"
                val mediaRes = capabilityRegistry.executeCapability("android_media", op, intentRequest.parameters)
                if (mediaRes.data["status"] == "MEDIA_SESSION_ACCESS_NOT_GRANTED") {
                    return mediaRes.errorMessage ?: "Notification Access is required to control media sessions. Please enable JARVIS under Notification Access in Android Settings."
                }
                if (mediaRes.data["status"] == "AMBIGUOUS_MEDIA_SESSION") {
                    return mediaRes.errorMessage ?: "Multiple media sessions are active. Please specify which app you wish to control."
                }
                when (op) {
                    "play", "resume" -> if (mediaRes.success) "Playback started, sir." else "Unable to start playback: ${mediaRes.errorMessage}"
                    "pause", "stop" -> if (mediaRes.success) "Playback paused, sir." else "Unable to pause playback: ${mediaRes.errorMessage}"
                    "next" -> if (mediaRes.success) "Skipped to next track, sir." else "Unable to skip track: ${mediaRes.errorMessage}"
                    "previous" -> if (mediaRes.success) "Skipped to previous track, sir." else "Unable to go to previous track: ${mediaRes.errorMessage}"
                    "get_status" -> {
                        val isPlaying = mediaRes.data["is_playing"] as? Boolean ?: false
                        val title = mediaRes.data["track_title"] as? String ?: "Unknown Track"
                        val pkg = mediaRes.data["active_package"] as? String ?: "none"
                        if (mediaRes.data["status"] == "NO_ACTIVE_MEDIA_SESSION") "No active media session on device, sir."
                        else "Playing '$title' on $pkg, sir."
                    }
                    else -> "Media status: ${mediaRes.data["status"]}."
                }
            }

            UserIntent.DEVICE_TELEMETRY -> {
                val devRes = capabilityRegistry.executeCapability("android_device_info", "get_telemetry", emptyMap())
                val pct = devRes.data["battery_percent"] ?: 85
                val model = devRes.data["model"] ?: "Android Device"
                "Device ($model) battery is currently at $pct%, sir."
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
                "Timer set for $mins minute(s), sir."
            }

            UserIntent.SET_REMINDER -> {
                val title = intentRequest.parameters["title"] as? String ?: "Follow up"
                val epoch = (intentRequest.parameters["epoch_ms"] as? Number)?.toLong() ?: (System.currentTimeMillis() + 3600000L)
                val mission = missionManager.createReminderMission(title, epoch)
                if (coreMonitor.isCoreOnline.value) {
                    syncCoordinator.syncPendingMissions()
                }
                "Certainly, sir. I have scheduled your reminder to '$title'."
            }

            UserIntent.GENERAL_QUERY, UserIntent.UNKNOWN -> {
                // Delegate conversational queries to MobileAIRouter (Gemini Nano / Gemini Cloud)
                try {
                    val resp = aiRouter.routeAndExecute(com.jarvis.companion.ai.AIRequestPayload(prompt = rawText))
                    resp.text
                } catch (e: Exception) {
                    "I encountered a difficulty processing that directive locally, sir: ${e.message}"
                }
            }

            else -> "Directive acknowledged, sir."
        }
    }

    private suspend fun executeConfirmedAction(intentRequest: IntentRequest): String {
        val capId = intentRequest.capabilityId ?: return "Action execution failed: missing capability."
        val op = intentRequest.operation ?: return "Action execution failed: missing operation."

        // Lock Screen Security Policy: Sensitive communications (calls and SMS) require device unlock
        if (isLockScreenActive && (intentRequest.intent == UserIntent.CALL_CONTACT || intentRequest.intent == UserIntent.SEND_SMS)) {
            Log.w(TAG, "Sensitive action blocked by Lock Screen Keyguard policy: ${intentRequest.intent}")
            return "Sir, placing calls or transmitting messages requires unlocking your device."
        }

        val res = capabilityRegistry.executeCapability(
            id = capId,
            operation = op,
            params = intentRequest.parameters,
            confirmed = true,
            lockScreenActive = isLockScreenActive
        )

        return if (res.success) {
            when (intentRequest.intent) {
                UserIntent.CALL_CONTACT -> "Calling ${intentRequest.parameters["contact_name"] ?: "contact"}, sir."
                UserIntent.SEND_SMS -> "Message transmitted, sir."
                else -> "Action executed successfully, sir."
            }
        } else {
            "Action execution failed: ${res.errorMessage}"
        }
    }

    /**
     * Speaks a proactive announcement respecting lock screen privacy and barge-in.
     */
    fun handleProactiveIntervention(text: String, sensitivity: com.jarvis.companion.event.EventSensitivity) {
        val announcement = if (isLockScreenActive && (sensitivity == com.jarvis.companion.event.EventSensitivity.CONFIDENTIAL || sensitivity == com.jarvis.companion.event.EventSensitivity.RESTRICTED)) {
            "Urgent alert, sir. Please unlock your device to view details."
        } else {
            text
        }

        sessionManager.speak(announcement)
    }
}
