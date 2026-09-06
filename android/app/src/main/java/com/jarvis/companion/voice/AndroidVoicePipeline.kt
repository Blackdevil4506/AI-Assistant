package com.jarvis.companion.voice

import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.util.Log
import androidx.core.content.ContextCompat
import java.util.Locale

/**
 * Concrete Android SpeechRecognizer implementation of VoiceInputProvider.
 */
class AndroidSpeechRecognizerProvider(private val context: Context) : VoiceInputProvider {

    companion object {
        private const val TAG = "AndroidSTTProvider"
    }

    private var speechRecognizer: SpeechRecognizer? = null
    private var activeUtteranceId: String? = null
    private var eventCallback: ((VoiceInputEvent) -> Unit)? = null

    override fun isAvailable(): Boolean {
        val hasPermission = ContextCompat.checkSelfPermission(
            context,
            android.Manifest.permission.RECORD_AUDIO
        ) == PackageManager.PERMISSION_GRANTED
        return hasPermission && SpeechRecognizer.isRecognitionAvailable(context)
    }

    override fun startListeningCommand(utteranceId: String, onEvent: (VoiceInputEvent) -> Unit) {
        if (!isAvailable()) {
            onEvent(VoiceInputEvent.SpeechError(-1, "Microphone permission not granted or SpeechRecognizer unavailable"))
            return
        }

        activeUtteranceId = utteranceId
        eventCallback = onEvent

        try {
            if (speechRecognizer == null) {
                speechRecognizer = SpeechRecognizer.createSpeechRecognizer(context).apply {
                    setRecognitionListener(InternalRecognitionListener())
                }
            }

            val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.getDefault())
                putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
                putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 3)
            }

            speechRecognizer?.startListening(intent)
        } catch (e: Exception) {
            Log.e(TAG, "Failed to start listening: ${e.message}", e)
            onEvent(VoiceInputEvent.SpeechError(-2, e.message ?: "Failed to start listening"))
        }
    }

    override fun stopListening() {
        try {
            speechRecognizer?.stopListening()
        } catch (e: Exception) {
            Log.w(TAG, "stopListening error: ${e.message}")
        }
    }

    override fun cancel() {
        try {
            speechRecognizer?.cancel()
            activeUtteranceId = null
            eventCallback = null
        } catch (e: Exception) {
            Log.w(TAG, "cancel error: ${e.message}")
        }
    }

    private inner class InternalRecognitionListener : RecognitionListener {
        override fun onReadyForSpeech(params: Bundle?) {}
        override fun onBeginningOfSpeech() {}
        override fun onRmsChanged(rmsdB: Float) {}
        override fun onBufferReceived(buffer: ByteArray?) {}
        override fun onEndOfSpeech() {}

        override fun onError(error: Int) {
            Log.w(TAG, "SpeechRecognizer error: $error")
            val uid = activeUtteranceId ?: "unknown"
            val msg = when (error) {
                SpeechRecognizer.ERROR_NO_MATCH -> "No speech match recognized"
                SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> "Speech timeout detected"
                SpeechRecognizer.ERROR_AUDIO -> "Audio recording error"
                SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "Insufficient audio permissions"
                else -> "Speech recognition error code: $error"
            }
            if (error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) {
                eventCallback?.invoke(VoiceInputEvent.SilenceTimeout)
            } else {
                eventCallback?.invoke(VoiceInputEvent.SpeechError(error, msg))
            }
        }

        override fun onResults(results: Bundle?) {
            val uid = activeUtteranceId ?: "unknown"
            val matches = results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
            val primaryText = matches?.firstOrNull() ?: ""
            eventCallback?.invoke(VoiceInputEvent.CommandSpeechRecognized(primaryText, isFinal = true, utteranceId = uid))
        }

        override fun onPartialResults(partialResults: Bundle?) {
            val uid = activeUtteranceId ?: "unknown"
            val matches = partialResults?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
            val partialText = matches?.firstOrNull() ?: ""
            if (partialText.isNotBlank()) {
                eventCallback?.invoke(VoiceInputEvent.CommandSpeechRecognized(partialText, isFinal = false, utteranceId = uid))
            }
        }

        override fun onEvent(eventType: Int, params: Bundle?) {}
    }
}

/**
 * Concrete Android TextToSpeech implementation of VoiceOutputProvider.
 */
class AndroidTtsOutputProvider(private val context: Context) : VoiceOutputProvider {

    companion object {
        private const val TAG = "AndroidTTSProvider"
    }

    private var tts: TextToSpeech? = null
    private var isInitialized = false
    private var isCurrentlySpeaking = false
    private var currentEventCallback: ((VoiceOutputEvent) -> Unit)? = null
    private var currentUtteranceId: String? = null

    init {
        tts = TextToSpeech(context) { status ->
            if (status == TextToSpeech.SUCCESS) {
                tts?.language = Locale.getDefault()
                isInitialized = true
                setupProgressListener()
                Log.i(TAG, "TTS initialized successfully")
            } else {
                Log.e(TAG, "TTS initialization failed with status $status")
            }
        }
    }

    private fun setupProgressListener() {
        tts?.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(utteranceId: String?) {
                isCurrentlySpeaking = true
                val uid = utteranceId ?: currentUtteranceId ?: ""
                currentEventCallback?.invoke(VoiceOutputEvent.SpeakingStarted(uid))
            }

            override fun onDone(utteranceId: String?) {
                isCurrentlySpeaking = false
                val uid = utteranceId ?: currentUtteranceId ?: ""
                currentEventCallback?.invoke(VoiceOutputEvent.SpeakingCompleted(uid))
            }

            @Deprecated("Deprecated in Java")
            override fun onError(utteranceId: String?) {
                isCurrentlySpeaking = false
                val uid = utteranceId ?: currentUtteranceId ?: ""
                currentEventCallback?.invoke(VoiceOutputEvent.OutputError(uid, "TTS synthesis failed"))
            }

            override fun onError(utteranceId: String?, errorCode: Int) {
                isCurrentlySpeaking = false
                val uid = utteranceId ?: currentUtteranceId ?: ""
                currentEventCallback?.invoke(VoiceOutputEvent.OutputError(uid, "TTS error code $errorCode"))
            }

            override fun onStop(utteranceId: String?, interrupted: Boolean) {
                isCurrentlySpeaking = false
                val uid = utteranceId ?: currentUtteranceId ?: ""
                if (interrupted) {
                    currentEventCallback?.invoke(VoiceOutputEvent.SpeakingInterrupted(uid))
                }
            }
        })
    }

    override fun isAvailable(): Boolean = isInitialized

    override fun speak(text: String, utteranceId: String, onEvent: ((VoiceOutputEvent) -> Unit)?) {
        if (!isAvailable()) {
            onEvent?.invoke(VoiceOutputEvent.OutputError(utteranceId, "TTS engine not ready"))
            return
        }

        currentUtteranceId = utteranceId
        currentEventCallback = onEvent
        isCurrentlySpeaking = true

        val params = Bundle().apply {
            putString(TextToSpeech.Engine.KEY_PARAM_UTTERANCE_ID, utteranceId)
        }

        tts?.speak(text, TextToSpeech.QUEUE_FLUSH, params, utteranceId)
    }

    override fun stop() {
        try {
            if (isCurrentlySpeaking) {
                tts?.stop()
                isCurrentlySpeaking = false
                val uid = currentUtteranceId ?: ""
                currentEventCallback?.invoke(VoiceOutputEvent.SpeakingInterrupted(uid))
            }
        } catch (e: Exception) {
            Log.w(TAG, "Error stopping TTS: ${e.message}")
        }
    }

    override fun isSpeaking(): Boolean = isCurrentlySpeaking
}

/**
 * Dedicated phrase-based WakeWordDetector.
 * Decoupled from CommandSpeechRecognizer to allow swapping with specialized
 * DSP / on-device keyword engines without breaking the voice architecture.
 */
class PhraseWakeWordDetector(
    private val context: Context,
    initialPhrases: Set<String> = setOf("jarvis", "hey jarvis", "daddy's home", "jarvis wake up")
) : WakeWordDetector {

    private var supportedPhrases = initialPhrases.map { it.lowercase() }.toMutableSet()
    private var isDetecting = false
    private var onWakeCallback: ((String) -> Unit)? = null

    override fun isAvailable(): Boolean {
        return ContextCompat.checkSelfPermission(
            context,
            android.Manifest.permission.RECORD_AUDIO
        ) == PackageManager.PERMISSION_GRANTED
    }

    override fun setSupportedPhrases(phrases: Set<String>) {
        supportedPhrases = phrases.map { it.lowercase() }.toMutableSet()
    }

    override fun getSupportedPhrases(): Set<String> = supportedPhrases.toSet()

    override fun startDetecting(onWake: (phrase: String) -> Unit) {
        onWakeCallback = onWake
        isDetecting = true
    }

    override fun stopDetecting() {
        isDetecting = false
        onWakeCallback = null
    }

    /**
     * Evaluates text buffer or utterance against supported wake phrases.
     * Prevents accidental execution when a wake phrase is embedded as a grammatical word inside continuous speech.
     */
    fun evaluatePhraseMatch(utterance: String): String? {
        if (!isDetecting) return null
        val lower = utterance.trim().lowercase()
        for (phrase in supportedPhrases) {
            // Strict match: isolated phrase or clear command prefix
            if (lower == phrase || lower.startsWith("$phrase,") || lower.startsWith("$phrase ") || lower.startsWith("$phrase.")) {
                return phrase
            }
        }
        return null
    }
}
