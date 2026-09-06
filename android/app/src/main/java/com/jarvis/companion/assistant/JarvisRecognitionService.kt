package com.jarvis.companion.assistant

import android.content.Intent
import android.speech.RecognitionService
import android.util.Log

/**
 * Standard RecognitionService declaration required by VoiceInteractionService metadata contract.
 */
class JarvisRecognitionService : RecognitionService() {

    companion object {
        private const val TAG = "JarvisRecognitionSvc"
    }

    override fun onStartListening(recognizerIntent: Intent?, listener: Callback?) {
        Log.i(TAG, "onStartListening()")
    }

    override fun onCancel(listener: Callback?) {
        Log.i(TAG, "onCancel()")
    }

    override fun onStopListening(listener: Callback?) {
        Log.i(TAG, "onStopListening()")
    }
}
