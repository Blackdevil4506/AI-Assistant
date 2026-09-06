package com.jarvis.companion.receiver

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import com.jarvis.companion.service.JarvisForegroundService

/**
 * Lightweight Boot Receiver for JARVIS Companion.
 *
 * Strict Architectural Invariants:
 * 1. Restores ONLY safe, permitted lightweight background scheduling and connectivity.
 * 2. NEVER starts a continuous microphone service or SpeechRecognizer upon boot.
 * 3. VoiceInteractionService lifecycle is managed independently by Android OS.
 * 4. Respects Android 8+ (API 26+) background service execution limits.
 */
class JarvisBootReceiver : BroadcastReceiver() {

    companion object {
        private const val TAG = "JarvisBootReceiver"
    }

    override fun onReceive(context: Context, intent: Intent?) {
        val action = intent?.action
        Log.i(TAG, "onReceive action=$action")

        if (action == Intent.ACTION_BOOT_COMPLETED || action == Intent.ACTION_MY_PACKAGE_REPLACED) {
            Log.i(TAG, "Restoring lightweight JARVIS background services...")

            val serviceIntent = Intent(context, JarvisForegroundService::class.java).apply {
                this.action = JarvisForegroundService.ACTION_START_RUNTIME
            }

            try {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    context.startForegroundService(serviceIntent)
                } else {
                    context.startService(serviceIntent)
                }
                Log.i(TAG, "JarvisForegroundService launched successfully on boot.")
            } catch (e: Exception) {
                Log.e(TAG, "Failed to start foreground service on boot: ${e.message}", e)
            }
        }
    }
}
