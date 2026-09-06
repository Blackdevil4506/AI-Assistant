package com.jarvis.companion.assistant

import android.app.KeyguardManager
import android.content.Context
import android.os.Bundle
import android.service.voice.VoiceInteractionSession
import android.util.Log
import android.view.Gravity
import android.view.LayoutInflater
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.TextView
import com.jarvis.companion.R
import com.jarvis.companion.service.JarvisForegroundService
import kotlinx.coroutines.*

/**
 * Concrete VoiceInteractionSession managing the assistant overlay window,
 * invocation lifecycle, lock-screen awareness, and pipeline invocation.
 *
 * Sovereign Security Invariants:
 * 1. Screen lock awareness: Checks KeyguardManager to tag voice directives with lock-screen context.
 * 2. Does NOT bypass SecurityGate or self-authorize sensitive operations when locked.
 * 3. Integrates with the single shared MobileJarvisRuntime via JarvisForegroundService.
 * 4. Clean lifecycle teardown on hide or dismissal.
 */
class JarvisVoiceInteractionSession(context: Context) : VoiceInteractionSession(context) {

    companion object {
        private const val TAG = "JarvisVoiceSession"
    }

    private val sessionScope = CoroutineScope(Dispatchers.Main + SupervisorJob())
    private var assistantStatusView: TextView? = null
    private val keyguardManager = context.getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager

    override fun onCreate() {
        super.onCreate()
        Log.i(TAG, "JarvisVoiceInteractionSession onCreate()")
    }

    override fun onCreateContentView(): View {
        val root = FrameLayout(context).apply {
            layoutParams = ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT
            )
            setBackgroundColor(0xCC0F172A.toInt()) // Sleek translucent dark slate
            setPadding(48, 48, 48, 48)
        }

        assistantStatusView = TextView(context).apply {
            text = "JARVIS Assistant Active"
            setTextColor(0xFF38BDF8.toInt()) // Cyan accent
            textSize = 18f
            gravity = Gravity.CENTER
            layoutParams = FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.WRAP_CONTENT
            ).apply {
                gravity = Gravity.CENTER
            }
        }
        root.addView(assistantStatusView)
        return root
    }

    override fun onShow(args: Bundle?, showFlags: Int) {
        super.onShow(args, showFlags)
        val isDeviceLocked = keyguardManager?.isKeyguardLocked ?: false
        val isDeviceSecure = keyguardManager?.isDeviceSecure ?: false
        Log.i(TAG, "onShow() invoked. isLocked=$isDeviceLocked, isSecure=$isDeviceSecure, showFlags=$showFlags")

        assistantStatusView?.text = if (isDeviceLocked) {
            "JARVIS (Locked Mode) — Listening..."
        } else {
            "JARVIS — Listening..."
        }

        // Trigger command listening on the shared mobile runtime's voice session manager
        val runtime = JarvisForegroundService.getRuntime(context)
        val controller = runtime.voiceController

        sessionScope.launch {
            // Note: Lock screen context is passed to controller
            controller.setLockScreenContext(isDeviceLocked)
            controller.sessionManager.startListeningCommand()
        }
    }

    override fun onHide() {
        super.onHide()
        Log.i(TAG, "onHide() invoked. Dismissing assistant session.")
        sessionScope.coroutineContext.cancelChildren()
    }

    override fun onDestroy() {
        super.onDestroy()
        Log.i(TAG, "onDestroy() invoked.")
        sessionScope.cancel()
    }
}
