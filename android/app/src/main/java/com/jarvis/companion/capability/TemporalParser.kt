package com.jarvis.companion.capability

import java.util.Calendar
import java.util.TimeZone

/**
 * Robust temporal parser for natural language date and time expressions.
 * Replaces naive "currentTime + 24 hours" with calendar arithmetic.
 *
 * Supports:
 * - "at 8 pm" / "at 8 am"
 * - "tomorrow at 8" / "tomorrow at 8 pm"
 * - "in 20 minutes" / "in 2 hours"
 * - "monday at 9"
 * - default relative offsets
 */
object TemporalParser {

    fun parseTargetEpochMs(text: String, baseTimeMs: Long = System.currentTimeMillis(), timeZone: TimeZone = TimeZone.getDefault()): Long {
        val tClean = text.trim().lowercase()
        val cal = Calendar.getInstance(timeZone).apply { timeInMillis = baseTimeMs }

        // 1. "in X minutes" / "in X hours" / "in X seconds"
        val inMinutesMatch = Regex("in\\s+(\\d+)\\s*(?:min|minute|minutes)").find(tClean)
        if (inMinutesMatch != null) {
            val mins = inMinutesMatch.groupValues[1].toInt()
            return baseTimeMs + (mins * 60 * 1000L)
        }

        val inHoursMatch = Regex("in\\s+(\\d+)\\s*(?:hr|hour|hours)").find(tClean)
        if (inHoursMatch != null) {
            val hrs = inHoursMatch.groupValues[1].toInt()
            return baseTimeMs + (hrs * 3600 * 1000L)
        }

        // 2. Day calculation (today, tomorrow, or weekday)
        val isTomorrow = tClean.contains("tomorrow")
        if (isTomorrow) {
            cal.add(Calendar.DAY_OF_YEAR, 1)
        }

        // Check weekday (e.g. "monday", "tuesday")
        val weekdays = mapOf(
            "sunday" to Calendar.SUNDAY,
            "monday" to Calendar.MONDAY,
            "tuesday" to Calendar.TUESDAY,
            "wednesday" to Calendar.WEDNESDAY,
            "thursday" to Calendar.THURSDAY,
            "friday" to Calendar.FRIDAY,
            "saturday" to Calendar.SATURDAY
        )
        for ((dayName, dayConstant) in weekdays) {
            if (tClean.contains(dayName)) {
                var daysAhead = dayConstant - cal.get(Calendar.DAY_OF_WEEK)
                if (daysAhead <= 0) daysAhead += 7
                cal.add(Calendar.DAY_OF_YEAR, daysAhead)
                break
            }
        }

        // 3. Time extraction: "at 8", "at 8:30", "at 8 pm", "at 8:30 am"
        val timeMatch = Regex("(?:at\\s+)?(\\d{1,2})(?::(\\d{2}))?\\s*(am|pm)?").find(tClean)
        if (timeMatch != null) {
            var hour = timeMatch.groupValues[1].toInt()
            val minute = if (timeMatch.groupValues[2].isNotEmpty()) timeMatch.groupValues[2].toInt() else 0
            val amPm = timeMatch.groupValues[3]

            if (amPm == "pm" && hour < 12) {
                hour += 12
            } else if (amPm == "am" && hour == 12) {
                hour = 0
            } else if (amPm.isEmpty() && hour in 1..7) {
                // Heuristic: "at 8" usually means 8 PM if currently morning/afternoon
                hour += 12
            }

            cal.set(Calendar.HOUR_OF_DAY, hour)
            cal.set(Calendar.MINUTE, minute)
            cal.set(Calendar.SECOND, 0)
            cal.set(Calendar.MILLISECOND, 0)

            // If time has already passed today and no specific day was given, push to tomorrow
            if (!isTomorrow && cal.timeInMillis <= baseTimeMs) {
                cal.add(Calendar.DAY_OF_YEAR, 1)
            }
            return cal.timeInMillis
        }

        // Fallback: 1 hour from now if time unspecified
        return baseTimeMs + 3600000L
    }
}
