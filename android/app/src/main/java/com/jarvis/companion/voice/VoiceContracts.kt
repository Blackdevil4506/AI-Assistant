package com.jarvis.companion.voice

/**
 * Lifecycle states of a mobile voice session.
 */
enum class VoiceSessionState {
    IDLE,
    LISTENING_WAKE_WORD,
    LISTENING_COMMAND,
    PROCESSING,
    SPEAKING,
    ERROR
}

/**
 * Events emitted by the voice input system.
 */
sealed class VoiceInputEvent {
    data class WakeWordDetected(val phrase: String, val timestampEpochMs: Long = System.currentTimeMillis()) : VoiceInputEvent()
    data class CommandSpeechRecognized(val text: String, val isFinal: Boolean, val utteranceId: String) : VoiceInputEvent()
    data class SpeechError(val code: Int, val message: String) : VoiceInputEvent()
    object SilenceTimeout : VoiceInputEvent()
}

/**
 * Events emitted by the voice output (TTS) system.
 */
sealed class VoiceOutputEvent {
    data class SpeakingStarted(val utteranceId: String) : VoiceOutputEvent()
    data class SpeakingCompleted(val utteranceId: String) : VoiceOutputEvent()
    data class SpeakingInterrupted(val utteranceId: String) : VoiceOutputEvent()
    data class OutputError(val utteranceId: String, val message: String) : VoiceOutputEvent()
}

/**
 * Abstraction for speech-to-text / microphone command capture.
 */
interface VoiceInputProvider {
    fun isAvailable(): Boolean
    fun startListeningCommand(utteranceId: String, onEvent: (VoiceInputEvent) -> Unit)
    fun stopListening()
    fun cancel()
}

/**
 * Abstraction for text-to-speech synthesis.
 */
interface VoiceOutputProvider {
    fun isAvailable(): Boolean
    fun speak(text: String, utteranceId: String, onEvent: ((VoiceOutputEvent) -> Unit)? = null)
    fun stop()
    fun isSpeaking(): Boolean
}

/**
 * Dedicated abstraction for wake-word phrase detection.
 * Separated from CommandSpeechRecognizer so it can be backed by
 * lightweight keyword spotting engines (Porcupine, TFLite, etc.) without altering the runtime.
 */
interface WakeWordDetector {
    fun isAvailable(): Boolean
    fun startDetecting(onWake: (phrase: String) -> Unit)
    fun stopDetecting()
    fun setSupportedPhrases(phrases: Set<String>)
    fun getSupportedPhrases(): Set<String>
}
