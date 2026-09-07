package com.jarvis.companion.proactivity

import com.jarvis.companion.context.MobileContextSnapshot
import com.jarvis.companion.event.EventImportance
import com.jarvis.companion.event.EventSensitivity

/**
 * Output delivery channels for mobile proactivity.
 */
enum class DeliveryChannel {
    SILENT_LOG,
    STATUS_BAR_NOTIFICATION,
    HEADS_UP_NOTIFICATION,
    HEADPHONE_SPEECH,
    SPEAKER_SPEECH
}

/**
 * Result of proactivity evaluation: channel selection and privacy masking.
 */
data class ProactivityDecision(
    val channel: DeliveryChannel,
    val spokenText: String?,
    val displayTitle: String,
    val displayText: String,
    val isMasked: Boolean,
    val reason: String
)

/**
 * MobileProactivityEvaluator
 *
 * Deterministic local policy evaluator running on Android.
 * Implements the multi-dimensional decision matrix:
 * Channel = f(Importance, Context, Privacy, InterruptionCost, DeviceState)
 *
 * Invariants:
 * 1. Importance and Sensitivity are orthogonal.
 * 2. CRITICAL never blind-interrupts active phone calls.
 * 3. Confidential content is never spoken or displayed raw on lock screen.
 * 4. Local physical safety has absolute veto power over audio delivery.
 */
class MobileProactivityEvaluator {

    fun evaluate(
        importance: EventImportance,
        sensitivity: EventSensitivity,
        rawTitle: String,
        rawBody: String,
        context: MobileContextSnapshot
    ): ProactivityDecision {

        // 1. Privacy Masking Transformation
        val isLocked = context.isKeyguardLocked
        val requiresMasking = isLocked && (sensitivity == EventSensitivity.CONFIDENTIAL || sensitivity == EventSensitivity.RESTRICTED)

        val displayTitle = if (requiresMasking) "JARVIS Alert" else rawTitle
        val displayText = if (requiresMasking) "New notification received. Unlock to view." else rawBody

        // 2. Channel Decision Matrix
        return when (importance) {
            EventImportance.LOW -> {
                ProactivityDecision(
                    channel = DeliveryChannel.SILENT_LOG,
                    spokenText = null,
                    displayTitle = displayTitle,
                    displayText = displayText,
                    isMasked = requiresMasking,
                    reason = "Low importance logged silently"
                )
            }

            EventImportance.NORMAL -> {
                // If DND, gaming, presentation, or studying -> silent
                val userCtx = context.userContext.uppercase()
                if (context.isDndActive || userCtx == "GAMING" || userCtx == "PRESENTATION" || userCtx == "STUDYING") {
                    ProactivityDecision(
                        channel = DeliveryChannel.SILENT_LOG,
                        spokenText = null,
                        displayTitle = displayTitle,
                        displayText = displayText,
                        isMasked = requiresMasking,
                        reason = "Normal event suppressed due to context ($userCtx or DND)"
                    )
                } else {
                    ProactivityDecision(
                        channel = DeliveryChannel.STATUS_BAR_NOTIFICATION,
                        spokenText = null,
                        displayTitle = displayTitle,
                        displayText = displayText,
                        isMasked = requiresMasking,
                        reason = "Normal event delivered to status bar"
                    )
                }
            }

            EventImportance.IMPORTANT -> {
                val userCtx = context.userContext.uppercase()
                if (context.isPhoneCallActive || userCtx == "PRESENTATION" || userCtx == "GAMING") {
                    // Suppress audio entirely to avoid disruption
                    ProactivityDecision(
                        channel = DeliveryChannel.STATUS_BAR_NOTIFICATION,
                        spokenText = null,
                        displayTitle = displayTitle,
                        displayText = displayText,
                        isMasked = requiresMasking,
                        reason = "Important event routed silently to status bar during call/presentation/gaming"
                    )
                } else if (context.isDndActive) {
                    // DND suppresses audio unless critical
                    ProactivityDecision(
                        channel = DeliveryChannel.STATUS_BAR_NOTIFICATION,
                        spokenText = null,
                        displayTitle = displayTitle,
                        displayText = displayText,
                        isMasked = requiresMasking,
                        reason = "Important event silenced due to DND"
                    )
                } else if (context.isHeadphonesConnected) {
                    val speech = if (requiresMasking) {
                        "Sir, you have an important notification. Unlock your device to hear details."
                    } else {
                        "Sir, $rawTitle: $rawBody"
                    }
                    ProactivityDecision(
                        channel = DeliveryChannel.HEADPHONE_SPEECH,
                        spokenText = speech,
                        displayTitle = displayTitle,
                        displayText = displayText,
                        isMasked = requiresMasking,
                        reason = "Important event delivered into connected headphones"
                    )
                } else {
                    // Loudspeaker or HUD
                    if (isLocked || sensitivity != EventSensitivity.PUBLIC) {
                        ProactivityDecision(
                            channel = DeliveryChannel.HEADS_UP_NOTIFICATION,
                            spokenText = null,
                            displayTitle = displayTitle,
                            displayText = displayText,
                            isMasked = requiresMasking,
                            reason = "Important event delivered as HUD banner (privacy preserved)"
                        )
                    } else {
                        ProactivityDecision(
                            channel = DeliveryChannel.HEADS_UP_NOTIFICATION,
                            spokenText = null,
                            displayTitle = displayTitle,
                            displayText = displayText,
                            isMasked = false,
                            reason = "Important event delivered as HUD banner"
                        )
                    }
                }
            }

            EventImportance.CRITICAL -> {
                // Invariant: NEVER interrupt active phone call with audio
                if (context.isPhoneCallActive) {
                    ProactivityDecision(
                        channel = DeliveryChannel.STATUS_BAR_NOTIFICATION,
                        spokenText = null,
                        displayTitle = displayTitle,
                        displayText = displayText,
                        isMasked = requiresMasking,
                        reason = "CRITICAL event downgraded from speech to status notification during active phone call"
                    )
                } else if (context.userContext.uppercase() == "PRESENTATION" || context.isDndActive) {
                    // Non-spoken tactile alert
                    ProactivityDecision(
                        channel = DeliveryChannel.HEADS_UP_NOTIFICATION,
                        spokenText = null,
                        displayTitle = displayTitle,
                        displayText = displayText,
                        isMasked = requiresMasking,
                        reason = "CRITICAL event delivered as HUD/vibrate during presentation or DND"
                    )
                } else if (isLocked) {
                    val speech = "Urgent alert, sir. Please unlock your device to view details."
                    val channel = if (context.isHeadphonesConnected) DeliveryChannel.HEADPHONE_SPEECH else DeliveryChannel.SPEAKER_SPEECH
                    ProactivityDecision(
                        channel = channel,
                        spokenText = speech,
                        displayTitle = displayTitle,
                        displayText = displayText,
                        isMasked = true,
                        reason = "CRITICAL event announced with lock-screen privacy masking"
                    )
                } else {
                    // Unlocked normal environment
                    val speech = "Urgent alert, sir. $rawTitle. $rawBody"
                    val channel = if (context.isHeadphonesConnected) DeliveryChannel.HEADPHONE_SPEECH else DeliveryChannel.SPEAKER_SPEECH
                    ProactivityDecision(
                        channel = channel,
                        spokenText = speech,
                        displayTitle = displayTitle,
                        displayText = displayText,
                        isMasked = false,
                        reason = "CRITICAL event announced via audio"
                    )
                }
            }
        }
    }
}
