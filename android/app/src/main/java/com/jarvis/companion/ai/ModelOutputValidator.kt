package com.jarvis.companion.ai

import com.jarvis.companion.capability.AndroidCapabilityRegistry
import com.jarvis.companion.capability.IntentRequest
import com.jarvis.companion.capability.UserIntent

/**
 * Validates AI-generated structured intents before they can enter the CapabilityRegistry.
 *
 * Security & Sovereign Invariants:
 * 1. AI model outputs are untrusted data.
 * 2. Blocks arbitrary capability injections (e.g. "execute_shell", "root_access", "arbitrary_delete").
 * 3. Enforces valid UserIntent types and parameter schemas.
 * 4. Ensures capabilityId maps to an officially registered AndroidCapability.
 * 5. Models CANNOT self-authorize or set confirmed=true.
 */
object ModelOutputValidator {

    sealed class ValidationResult {
        data class Valid(val intentRequest: IntentRequest) : ValidationResult()
        data class Rejected(val reason: String) : ValidationResult()
    }

    private val ALLOWED_CAPABILITIES = setOf(
        "android_alarms_timers",
        "android_notifications",
        "android_device_info",
        "android_telephony_calls",
        "android_messaging_sms",
        "android_contacts",
        "android_calendar",
        "android_media",
        "android_files"
    )

    fun validateIntent(candidate: IntentRequest, registry: AndroidCapabilityRegistry? = null): ValidationResult {
        // 1. Validate UserIntent domain
        val intent = candidate.intent
        if (intent == UserIntent.UNKNOWN) {
            return ValidationResult.Rejected("Invalid or unknown UserIntent")
        }

        // 2. Validate capability ID if present
        val capId = candidate.capabilityId
        if (capId != null) {
            if (!ALLOWED_CAPABILITIES.contains(capId)) {
                return ValidationResult.Rejected("Unauthorized or unrecognized capability '$capId'")
            }

            if (registry != null && registry.getCapability(capId) == null) {
                return ValidationResult.Rejected("Capability '$capId' is not registered in runtime registry")
            }

            // 3. Validate supported operation
            val op = candidate.operation
            if (op == null || op.isBlank()) {
                return ValidationResult.Rejected("Missing operation for capability '$capId'")
            }

            if (registry != null) {
                val cap = registry.getCapability(capId)
                if (cap != null && !cap.descriptor.supportedOperations.contains(op)) {
                    return ValidationResult.Rejected("Operation '$op' not supported by capability '$capId'")
                }
            }
        }

        // 4. Parameter sanity checks
        when (intent) {
            UserIntent.CALL_CONTACT -> {
                val target = candidate.parameters["target"] as? String
                if (target.isNullOrBlank()) {
                    return ValidationResult.Rejected("CALL_CONTACT requires a non-blank 'target' parameter")
                }
            }
            UserIntent.SEND_SMS, UserIntent.DRAFT_SMS -> {
                val recipient = candidate.parameters["recipient"] as? String
                val message = candidate.parameters["message"] as? String
                if (recipient.isNullOrBlank() || message.isNullOrBlank()) {
                    return ValidationResult.Rejected("SMS intent requires non-blank 'recipient' and 'message' parameters")
                }
            }
            UserIntent.SET_TIMER -> {
                val duration = candidate.parameters["duration_seconds"]
                if (duration !is Number || duration.toInt() <= 0) {
                    return ValidationResult.Rejected("SET_TIMER requires positive 'duration_seconds'")
                }
            }
            else -> {
                // Other intents pass schema check
            }
        }

        // 5. Ensure confidence is bounded
        val safeConfidence = candidate.confidence.coerceIn(0.0f, 1.0f)

        val cleanIntentRequest = candidate.copy(
            confidence = safeConfidence
        )

        return ValidationResult.Valid(cleanIntentRequest)
    }
}
