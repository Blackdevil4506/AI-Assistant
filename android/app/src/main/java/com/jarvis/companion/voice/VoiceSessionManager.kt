package com.jarvis.companion.voice

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Build
import android.util.Log
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.util.UUID

/**
 * VoiceSessionManager coordinates:
 * 1. State machine transitions (IDLE, LISTENING_WAKE_WORD, LISTENING_COMMAND, PROCESSING, SPEAKING, ERROR).
 * 2. Audio focus acquisition and abandonment.
 * 3. Barge-In / Interruption Engine: Detects speech during TTS playback, immediately stops TTS, and acquires microphone input for the new command.
 */
class VoiceSessionManager(
    private val context: Context,
    val inputProvider: VoiceInputProvider,
    val outputProvider: VoiceOutputProvider,
    val wakeWordDetector: WakeWordDetector
) {

    companion object {
        private const val TAG = "VoiceSessionManager"
    }

    private val _sessionState = MutableStateFlow(VoiceSessionState.IDLE)
    val sessionState: StateFlow<VoiceSessionState> = _sessionState.asStateFlow()

    private val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
    private var audioFocusRequest: AudioFocusRequest? = null

    private var onCommandReadyCallback: ((utteranceText: String, utteranceId: String) -> Unit)? = null
    private var onErrorCallback: ((errorMsg: String) -> Unit)? = null

    fun setCommandListener(listener: (utteranceText: String, utteranceId: String) -> Unit) {
        onCommandReadyCallback = listener
    }

    fun setErrorListener(listener: (errorMsg: String) -> Unit) {
        onErrorCallback = listener
    }

    /**
     * Start background listening for wake phrases.
     */
    fun startWakeWordListening() {
        if (_sessionState.value == VoiceSessionState.LISTENING_WAKE_WORD) return

        outputProvider.stop()
        inputProvider.cancel()

        _sessionState.value = VoiceSessionState.LISTENING_WAKE_WORD
        wakeWordDetector.startDetecting { phrase ->
            Log.i(TAG, "Wake word detected: $phrase")
            // Immediate transition to command listening
            startListeningCommand()
        }
    }

    /**
     * Start capturing user voice directive with audio focus.
     */
    fun startListeningCommand() {
        // If speaking, immediately interrupt (barge-in)
        if (_sessionState.value == VoiceSessionState.SPEAKING) {
            handleBargeIn()
        }

        requestAudioFocus()
        _sessionState.value = VoiceSessionState.LISTENING_COMMAND
        val utteranceId = "utt_" + UUID.randomUUID().toString().take(8)

        inputProvider.startListeningCommand(utteranceId) { event ->
            when (event) {
                is VoiceInputEvent.CommandSpeechRecognized -> {
                    if (event.isFinal) {
                        _sessionState.value = VoiceSessionState.PROCESSING
                        onCommandReadyCallback?.invoke(event.text, event.utteranceId)
                    }
                }
                is VoiceInputEvent.SilenceTimeout -> {
                    Log.i(TAG, "Command silence timeout. Returning to wake listening.")
                    startWakeWordListening()
                }
                is VoiceInputEvent.SpeechError -> {
                    Log.w(TAG, "Speech error: ${event.message}")
                    _sessionState.value = VoiceSessionState.ERROR
                    onErrorCallback?.invoke(event.message)
                    startWakeWordListening()
                }
                is VoiceInputEvent.WakeWordDetected -> {
                    // Handled internally by WakeWordDetector
                }
            }
        }
    }

    /**
     * Synthesizes spoken output to user.
     * Activates barge-in listening if speech interruption occurs.
     */
    fun speakResponse(text: String, onCompleted: (() -> Unit)? = null) {
        speak(text, onCompleted)
    }

    /**
     * Generic speak invocation supporting proactive announcements and responses.
     * Guarantees that any in-flight utterance is cleanly terminated before new speech starts.
     */
    @Synchronized
    fun speak(text: String, onCompleted: (() -> Unit)? = null) {
        // Prevent overlapping speech: cleanly abort active utterance
        if (_sessionState.value == VoiceSessionState.SPEAKING) {
            outputProvider.stop()
            abandonAudioFocus()
        }

        val uid = "tts_" + UUID.randomUUID().toString().take(8)
        _sessionState.value = VoiceSessionState.SPEAKING
        if (!requestAudioFocus()) {
            Log.w(TAG, "Audio focus denied; cancelling speech")
            _sessionState.value = VoiceSessionState.IDLE
            return
        }

        outputProvider.speak(text, uid) { event ->
            when (event) {
                is VoiceOutputEvent.SpeakingStarted -> {
                    _sessionState.value = VoiceSessionState.SPEAKING
                }
                is VoiceOutputEvent.SpeakingCompleted -> {
                    abandonAudioFocus()
                    _sessionState.value = VoiceSessionState.IDLE
                    onCompleted?.invoke()
                    // Return to wake listening
                    startWakeWordListening()
                }
                is VoiceOutputEvent.SpeakingInterrupted -> {
                    Log.i(TAG, "TTS output interrupted (barge-in confirmed)")
                    abandonAudioFocus()
                    _sessionState.value = VoiceSessionState.IDLE
                }
                is VoiceOutputEvent.OutputError -> {
                    Log.w(TAG, "TTS output error: ${event.message}")
                    abandonAudioFocus()
                    _sessionState.value = VoiceSessionState.IDLE
                    startWakeWordListening()
                }
            }
        }
    }

    /**
     * Barge-in Engine: Immediately terminates TTS output and transitions to command capture.
     */
    fun handleBargeIn() {
        Log.i(TAG, "Barge-in triggered: stopping TTS and capturing command")
        outputProvider.stop()
        _sessionState.value = VoiceSessionState.IDLE
        abandonAudioFocus()
    }

    fun stopSession() {
        outputProvider.stop()
        inputProvider.cancel()
        wakeWordDetector.stopDetecting()
        abandonAudioFocus()
        _sessionState.value = VoiceSessionState.IDLE
    }

    private fun requestAudioFocus(): Boolean {
        if (audioManager == null) return false
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val req = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_ASSISTANT)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build()
                )
                .setOnAudioFocusChangeListener { focusChange ->
                    if (focusChange == AudioManager.AUDIOFOCUS_LOSS || focusChange == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT) {
                        outputProvider.stop()
                    }
                }
                .build()
            audioFocusRequest = req
            audioManager.requestAudioFocus(req) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
        } else {
            @Suppress("DEPRECATION")
            audioManager.requestAudioFocus(
                { focusChange ->
                    if (focusChange == AudioManager.AUDIOFOCUS_LOSS || focusChange == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT) {
                        outputProvider.stop()
                    }
                },
                AudioManager.STREAM_VOICE_CALL,
                AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE
            ) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED
        }
    }

    private fun abandonAudioFocus() {
        if (audioManager == null) return
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            audioFocusRequest?.let { audioManager.abandonAudioFocusRequest(it) }
        } else {
            @Suppress("DEPRECATION")
            audioManager.abandonAudioFocus(null)
        }
    }
}
