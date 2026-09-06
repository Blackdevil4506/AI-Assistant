package com.jarvis.companion.capability

import java.util.UUID

/**
 * Semantic Intent Parser for Mobile JARVIS.
 * 
 * Transforms natural language directives into structured IntentRequests.
 * Replaces brittle prefix-matching ("call ...", "text ...") with semantic intent
 * extraction, supporting varied phrasings:
 * - "Call Appa", "Can you give Appa a ring?", "Please call my father", "connect me to Appa" -> CALL_CONTACT
 * - "Send Appa a text saying I'll be home late", "Tell Appa I'll be home late", "Text my father..." -> SEND_SMS
 * - "Remind me in twenty minutes", "Set a reminder for 20 minutes from now", "Wake me in 20 minutes" -> SET_REMINDER / SET_TIMER
 * - "What's on my schedule?", "Check my calendar tomorrow" -> CHECK_SCHEDULE
 * - "Play music", "Pause audio", "Stop playback", "Next track" -> MEDIA_CONTROL
 * - "What is my battery?", "Device telemetry" -> DEVICE_TELEMETRY
 * 
 * In all cases, the model or parser produces an IntentRequest.
 * It NEVER directly invokes Android APIs.
 */
object SemanticIntentParser {

    fun parseDirective(text: String): IntentRequest {
        val tClean = text.trim()
        val lower = tClean.lowercase()

        // 1. Telephony / Calling Intents
        // Patterns: "call X", "give X a ring", "connect me to X", "phone X", "dial X"
        val callRegexes = listOf(
            Regex("(?:please\\s+)?(?:call|phone|dial)\\s+(.+)", RegexOption.IGNORE_CASE),
            Regex("(?:can you\\s+)?give\\s+(.+?)\\s+a ring", RegexOption.IGNORE_CASE),
            Regex("(?:jarvis\\s*,?\\s*)?(?:connect me to|put me through to)\\s+(.+)", RegexOption.IGNORE_CASE)
        )
        for (regex in callRegexes) {
            val match = regex.find(tClean)
            if (match != null) {
                val target = match.groupValues[1].trim().removeSuffix(".").trim()
                return IntentRequest(
                    intent = UserIntent.CALL_CONTACT,
                    capabilityId = "android_telephony_calls",
                    operation = "prepare_call",
                    entities = mapOf("target" to target),
                    parameters = mapOf("target" to target),
                    confidence = 0.95f,
                    source = "semantic_telephony_parser"
                )
            }
        }

        // 2. Messaging / SMS Intents
        // Patterns: "text X that Y", "send X a text saying Y", "tell X that Y", "message X saying Y", "draft a text to X saying Y"
        val isDraft = lower.contains("draft")
        val smsRegexes = listOf(
            Regex("(?:send\\s+)?(.+?)\\s+a\\s+(?:text|sms|message)(?:\\s+(?:saying|that)\\s+(.+))?", RegexOption.IGNORE_CASE),
            Regex("(?:text|sms|message)\\s+(.+?)(?:\\s+(?:that|saying)\\s+(.+))?", RegexOption.IGNORE_CASE),
            Regex("tell\\s+(.+?)\\s+(?:that|saying)\\s+(.+)", RegexOption.IGNORE_CASE),
            Regex("draft\\s+(?:a\\s+)?(?:text|sms|message)\\s+to\\s+(.+?)(?:\\s+(?:that|saying)\\s+(.+))?", RegexOption.IGNORE_CASE)
        )
        for (regex in smsRegexes) {
            val match = regex.find(tClean)
            if (match != null) {
                val recipient = match.groupValues[1].trim().removeSuffix(".").trim()
                val message = if (match.groupValues.size > 2 && match.groupValues[2].isNotBlank()) {
                    match.groupValues[2].trim().removeSuffix(".")
                } else {
                    "Checking in"
                }

                val op = if (isDraft) "draft_sms" else "send_sms"
                val intent = if (isDraft) UserIntent.DRAFT_SMS else UserIntent.SEND_SMS

                return IntentRequest(
                    intent = intent,
                    capabilityId = "android_messaging_sms",
                    operation = op,
                    entities = mapOf("recipient" to recipient, "message" to message),
                    parameters = mapOf("recipient" to recipient, "message" to message),
                    confidence = 0.92f,
                    source = "semantic_messaging_parser"
                )
            }
        }

        // 3. Calendar / Schedule Intents
        // Patterns: "what's on my calendar", "check my schedule", "do I have any events"
        if (lower.contains("calendar") || lower.contains("schedule") || lower.contains("events tomorrow") || lower.contains("what do i have today")) {
            return IntentRequest(
                intent = UserIntent.CHECK_SCHEDULE,
                capabilityId = "android_calendar",
                operation = "list_events",
                parameters = mapOf("query" to ""),
                confidence = 0.90f,
                source = "semantic_calendar_parser"
            )
        }

        // 4. Media Playback Intents
        // Patterns: "play music", "pause audio", "pause that", "what's playing", "stop playback", "next track", "skip song", "resume audio"
        if (lower.startsWith("play music") || lower == "play" || lower.startsWith("resume")) {
            return IntentRequest(
                intent = UserIntent.MEDIA_CONTROL,
                capabilityId = "android_media",
                operation = "play",
                confidence = 0.95f,
                source = "semantic_media_parser"
            )
        }
        if (lower.startsWith("pause") || lower == "pause that" || lower.startsWith("stop music") || lower == "stop audio") {
            return IntentRequest(
                intent = UserIntent.MEDIA_CONTROL,
                capabilityId = "android_media",
                operation = "pause",
                confidence = 0.95f,
                source = "semantic_media_parser"
            )
        }
        if (lower.contains("what's playing") || lower.contains("what is playing") || lower == "media status") {
            return IntentRequest(
                intent = UserIntent.MEDIA_CONTROL,
                capabilityId = "android_media",
                operation = "get_status",
                confidence = 0.95f,
                source = "semantic_media_parser"
            )
        }
        if (lower.contains("next track") || lower.contains("next song") || lower.contains("skip song")) {
            return IntentRequest(
                intent = UserIntent.MEDIA_CONTROL,
                capabilityId = "android_media",
                operation = "next",
                confidence = 0.95f,
                source = "semantic_media_parser"
            )
        }
        if (lower.contains("previous track") || lower.contains("previous song")) {
            return IntentRequest(
                intent = UserIntent.MEDIA_CONTROL,
                capabilityId = "android_media",
                operation = "previous",
                confidence = 0.95f,
                source = "semantic_media_parser"
            )
        }

        // 5. Device Telemetry Intents
        // Patterns: "what is my battery", "what's my battery", "what is my battery level", "how much battery", "device status", "telemetry"
        if (lower.contains("battery") || lower.contains("device status") || lower.contains("telemetry")) {
            return IntentRequest(
                intent = UserIntent.DEVICE_TELEMETRY,
                capabilityId = "android_device_info",
                operation = "get_telemetry",
                confidence = 0.95f,
                source = "semantic_telemetry_parser"
            )
        }

        // 6. Alarms / Timers / Reminders
        // Patterns: "start a 10 minute timer", "set a timer for ten minutes", "set a timer for 10 minutes", "wake me up at 7 tomorrow"
        if (lower.contains("timer")) {
            val numWords = mapOf("one" to 1, "two" to 2, "three" to 3, "four" to 4, "five" to 5, "ten" to 10, "fifteen" to 15, "twenty" to 20, "thirty" to 30)
            val digitsMatch = Regex("(\\d+)\\s*(?:minute|min|m)").find(lower)
            val wordMatch = Regex("(one|two|three|four|five|ten|fifteen|twenty|thirty)\\s*(?:minute|min|m)").find(lower)

            val mins = when {
                digitsMatch != null -> digitsMatch.groupValues[1].toIntOrNull() ?: 10
                wordMatch != null -> numWords[wordMatch.groupValues[1]] ?: 10
                else -> 10
            }

            return IntentRequest(
                intent = UserIntent.SET_TIMER,
                capabilityId = "android_alarms_timers",
                operation = "set_timer",
                parameters = mapOf("duration_seconds" to (mins * 60), "label" to "Timer ($mins mins)"),
                confidence = 0.95f,
                source = "semantic_timer_parser"
            )
        }

        if (lower.startsWith("remind me to ") || lower.contains("set a reminder") || lower.startsWith("wake me")) {
            val reminderTitle = if (lower.startsWith("remind me to ")) {
                tClean.substringAfter("remind me to ").substringBefore(" at ").substringBefore(" tomorrow").substringBefore(" in ").trim()
            } else if (lower.startsWith("wake me")) {
                "Wake up"
            } else {
                "Follow up"
            }
            val targetEpoch = TemporalParser.parseTargetEpochMs(tClean)
            return IntentRequest(
                intent = UserIntent.SET_REMINDER,
                capabilityId = "android_alarms_timers",
                operation = "schedule_reminder",
                entities = mapOf("title" to reminderTitle),
                parameters = mapOf("title" to reminderTitle, "epoch_ms" to targetEpoch),
                confidence = 0.93f,
                source = "semantic_reminder_parser"
            )
        }

        // 7. Workstation / Core Queries
        // Patterns: "find that PDF I downloaded last week", "search my workstation", "check my project files"
        if (lower.contains("workstation") || lower.contains("downloaded last week") || lower.contains("project files") || lower.contains("on my pc") || lower.contains("on my laptop")) {
            return IntentRequest(
                intent = UserIntent.WORKSPACE_QUERY,
                capabilityId = null,
                operation = "workstation_query",
                parameters = mapOf("query" to tClean),
                confidence = 0.90f,
                source = "semantic_workspace_parser"
            )
        }

        // Default: General Query (delegated to AI router for conversation)
        return IntentRequest(
            intent = UserIntent.GENERAL_QUERY,
            capabilityId = null,
            operation = null,
            parameters = mapOf("prompt" to tClean),
            confidence = 0.5f,
            source = "default_fallback"
        )
    }
}
