package com.jarvis.companion.assistant

import android.os.Bundle
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import android.util.Log

/**
 * Concrete VoiceInteractionSessionService providing assistant sessions to Android OS.
 */
class JarvisVoiceInteractionSessionService : VoiceInteractionSessionService() {

    companion object {
        private const val TAG = "JarvisSessionService"
    }

    override fun onNewSession(args: Bundle?): VoiceInteractionSession {
        Log.i(TAG, "onNewSession() requested by Android system")
        return JarvisVoiceInteractionSession(this)
    }
}
