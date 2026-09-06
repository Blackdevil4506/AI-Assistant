package com.jarvis.companion.conversation

import com.jarvis.companion.capability.IntentRequest
import java.util.UUID

/**
 * Encapsulates an active action awaiting user confirmation.
 * Bound to a strict TTL (default 30 seconds) to prevent stale replays.
 */
data class PendingConfirmation(
    val actionId: String = "act_" + UUID.randomUUID().toString().take(8),
    val intentRequest: IntentRequest,
    val confirmationPrompt: String,
    val createdAtEpochMs: Long = System.currentTimeMillis(),
    val expiresAtEpochMs: Long = System.currentTimeMillis() + 30000L
) {
    fun isExpired(nowMs: Long = System.currentTimeMillis()): Boolean = nowMs > expiresAtEpochMs
}

/**
 * Explicit semantic classification of user confirmation responses.
 */
enum class ConfirmationIntent {
    CONFIRM,   // Explicit approval: "yes", "confirm", "proceed", "go ahead", "do it"
    CANCEL,    // Explicit cancellation: "no", "cancel", "abort", "stop", "don't", "never mind"
    AMBIGUOUS  // Any phrase that is not a strict confirmation or cancellation (e.g. "don't call Appa", "call mom")
}

/**
 * Manages multi-turn conversation context and pending confirmations.
 *
 * Sovereign Invariants:
 * 1. Immune to naive substring matching: "Don't call Appa" matches CANCEL or AMBIGUOUS, never CONFIRM.
 * 2. An isolated "Yes" with no pending action executes nothing.
 * 3. Expired confirmations are safely discarded.
 * 4. Duplicate confirmations for the same action cannot execute twice.
 */
class ConversationalContextManager {

    private var activePendingConfirmation: PendingConfirmation? = null
    private val resolvedActionIds = mutableSetOf<String>()

    companion object {
        private val CONFIRM_REGEX = Regex("^(?:yes|confirm|proceed|go ahead|do it|please do|yeah|yep|sure)\\b", RegexOption.IGNORE_CASE)
        private val CANCEL_REGEX = Regex("^(?:no|cancel|abort|stop|don't|dont|never mind|nope|negative)\\b", RegexOption.IGNORE_CASE)
    }

    @Synchronized
    fun setPendingConfirmation(intentRequest: IntentRequest, prompt: String): PendingConfirmation {
        val pending = PendingConfirmation(
            intentRequest = intentRequest,
            confirmationPrompt = prompt
        )
        activePendingConfirmation = pending
        return pending
    }

    @Synchronized
    fun getPendingConfirmation(): PendingConfirmation? {
        val current = activePendingConfirmation ?: return null
        if (current.isExpired()) {
            activePendingConfirmation = null
            return null
        }
        return current
    }

    @Synchronized
    fun clearPendingConfirmation() {
        activePendingConfirmation = null
    }

    /**
     * Classifies whether an utterance represents a confirmation, cancellation, or ambiguous directive.
     */
    fun classifyConfirmation(utterance: String): ConfirmationIntent {
        val clean = utterance.trim().lowercase()

        // Negative check first: phrases like "don't call Appa" or "no" must never confirm
        if (CANCEL_REGEX.containsMatchIn(clean) || clean.startsWith("don't") || clean.startsWith("dont")) {
            return ConfirmationIntent.CANCEL
        }

        if (CONFIRM_REGEX.containsMatchIn(clean)) {
            // Ensure it's not a compound negative (e.g. "yes, wait no")
            if (clean.contains("no") || clean.contains("stop") || clean.contains("cancel")) {
                return ConfirmationIntent.AMBIGUOUS
            }
            return ConfirmationIntent.CONFIRM
        }

        return ConfirmationIntent.AMBIGUOUS
    }

    sealed class ConfirmationResolution {
        data class Confirmed(val intentRequest: IntentRequest, val actionId: String) : ConfirmationResolution()
        data class Cancelled(val actionId: String) : ConfirmationResolution()
        object Expired : ConfirmationResolution()
        object NoPendingAction : ConfirmationResolution()
        data class UnrelatedDirective(val text: String) : ConfirmationResolution()
    }

    /**
     * Attempts to resolve user input against the currently active pending confirmation.
     */
    @Synchronized
    fun evaluateUtterance(utterance: String): ConfirmationResolution {
        val pending = activePendingConfirmation ?: return ConfirmationResolution.NoPendingAction

        if (pending.isExpired()) {
            activePendingConfirmation = null
            return ConfirmationResolution.Expired
        }

        val classification = classifyConfirmation(utterance)

        return when (classification) {
            ConfirmationIntent.CONFIRM -> {
                if (resolvedActionIds.contains(pending.actionId)) {
                    // Prevent duplicate execution
                    activePendingConfirmation = null
                    ConfirmationResolution.NoPendingAction
                } else {
                    resolvedActionIds.add(pending.actionId)
                    activePendingConfirmation = null
                    ConfirmationResolution.Confirmed(pending.intentRequest, pending.actionId)
                }
            }
            ConfirmationIntent.CANCEL -> {
                val actId = pending.actionId
                activePendingConfirmation = null
                ConfirmationResolution.Cancelled(actId)
            }
            ConfirmationIntent.AMBIGUOUS -> {
                // If user said an entirely new command (e.g. "What time is it?"), clear old pending confirmation
                activePendingConfirmation = null
                ConfirmationResolution.UnrelatedDirective(utterance)
            }
        }
    }
}
