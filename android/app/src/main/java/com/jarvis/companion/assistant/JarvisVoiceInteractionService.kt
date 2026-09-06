package com.jarvis.companion.assistant

import android.os.Bundle
import android.service.voice.VoiceInteractionService
import android.util.Log
import com.jarvis.companion.service.JarvisForegroundService

/**
 * Concrete Android VoiceInteractionService for JARVIS.
 *
 * Sovereign & Platform Invariants:
 * 1. Declared in AndroidManifest.xml with android.permission.BIND_VOICE_INTERACTION.
 * 2. Does NOT run continuous background microphone recording.
 * 3. Microphone is engaged ONLY during active assistant sessions or explicit user interaction.
 * 4. Integrates with the shared MobileJarvisRuntime to provide system-level assistant availability.
 */
class JarvisVoiceInteractionService : VoiceInteractionService() {

    companion object {
        private const val TAG = "JarvisVoiceService"

        @Volatile
        var isServiceActive: Boolean = false
            private set
    }

    override fun onReady() {
        super.onReady()
        isServiceActive = true
        Log.i(TAG, "JarvisVoiceInteractionService onReady(). System assistant link established.")

        // Ensure runtime is active
        val runtime = JarvisForegroundService.getRuntime(this)
        Log.d(TAG, "MobileJarvisRuntime initialized with status: ${runtime.currentMode.value}")
    }

    override fun onShutdown() {
        super.onShutdown()
        isServiceActive = false
        Log.i(TAG, "JarvisVoiceInteractionService onShutdown()")
    }

    /**
     * Programmatic trigger to invoke assistant session (e.g. from hotword or system gesture).
     */
    fun showAssistantSession(args: Bundle? = null, flags: Int = 0) {
        showSession(args, flags)
    }
}
