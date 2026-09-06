package com.jarvis.companion.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Binder
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import com.jarvis.companion.MainActivity
import com.jarvis.companion.runtime.JarvisRuntime
import com.jarvis.companion.runtime.MobileJarvisRuntime
import com.jarvis.companion.runtime.OperatingMode
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.collectLatest

/**
 * Concrete Foreground Service for Mobile JARVIS Runtime.
 *
 * Requirements & Architectural Invariants:
 * 1. Extends Android Service and runs as foreground service with connectedDevice type.
 * 2. Integrates with the existing singleton MobileJarvisRuntime; does NOT instantiate duplicate runtimes.
 * 3. Runtime lifecycle remains completely decoupled from Jetpack Compose UI closure.
 * 4. Uses modern NotificationChannel (API 26+) and ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE (API 29+/34+).
 * 5. CoroutineScope bound to SupervisorJob + Dispatchers.Default, safely cancelled on onDestroy().
 * 6. Cleanly handles repeated onStartCommand calls (START_STICKY).
 * 7. On destruction, cancels active connection work without deleting or corrupting persisted JARVIS state.
 * 8. Acknowledges Android platform limits (Doze mode, battery optimization).
 */
class JarvisForegroundService : Service() {

    companion object {
        private const val TAG = "JarvisFgService"
        const val CHANNEL_ID = "jarvis_runtime_foreground_channel"
        private const val NOTIFICATION_ID = 1001

        const val ACTION_START_RUNTIME = "com.jarvis.companion.action.START_RUNTIME"
        const val ACTION_STOP_RUNTIME = "com.jarvis.companion.action.STOP_RUNTIME"
        const val EXTRA_CORE_URL = "com.jarvis.companion.extra.CORE_URL"

        @Volatile
        private var sharedRuntime: MobileJarvisRuntime? = null

        fun getRuntime(context: Context, serverUrl: String = "ws://127.0.0.1:8765"): MobileJarvisRuntime {
            return sharedRuntime ?: synchronized(this) {
                sharedRuntime ?: MobileJarvisRuntime(
                    context = context.applicationContext,
                    serverUrl = serverUrl
                ).also { sharedRuntime = it }
            }
        }

        fun hasActiveRuntime(): Boolean = sharedRuntime != null
    }

    private val binder = LocalBinder()
    private val serviceJob = SupervisorJob()
    private val serviceScope = CoroutineScope(Dispatchers.Default + serviceJob)

    private var runtime: MobileJarvisRuntime? = null
    private var isForegroundStarted = false

    inner class LocalBinder : Binder() {
        fun getService(): JarvisForegroundService = this@JarvisForegroundService
        fun getRuntime(): JarvisRuntime? = runtime
    }

    override fun onCreate() {
        super.onCreate()
        Log.i(TAG, "JarvisForegroundService onCreate()")
        createNotificationChannel()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val action = intent?.action ?: ACTION_START_RUNTIME
        val serverUrl = intent?.getStringExtra(EXTRA_CORE_URL) ?: "ws://127.0.0.1:8765"

        Log.i(TAG, "JarvisForegroundService onStartCommand action=$action, startId=$startId")

        when (action) {
            ACTION_STOP_RUNTIME -> {
                stopForegroundService()
                return START_NOT_STICKY
            }
            ACTION_START_RUNTIME -> {
                startForegroundExecution()
                ensureRuntimeStarted(serverUrl)
            }
        }

        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder {
        return binder
    }

    private fun startForegroundExecution() {
        if (isForegroundStarted) return

        val notification = buildForegroundNotification("Initializing JARVIS Local Runtime...")
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                startForeground(
                    NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE
                )
            } else {
                startForeground(NOTIFICATION_ID, notification)
            }
            isForegroundStarted = true
            Log.i(TAG, "startForeground completed successfully with connectedDevice type")
        } catch (e: Exception) {
            Log.e(TAG, "Failed to start foreground service", e)
        }
    }

    private fun ensureRuntimeStarted(serverUrl: String) {
        if (runtime == null) {
            val rt = getRuntime(this, serverUrl)
            runtime = rt

            // Launch background monitoring of OperatingMode to keep notification updated
            serviceScope.launch {
                try {
                    rt.start()
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    Log.e(TAG, "Exception starting MobileJarvisRuntime", e)
                }
            }

            serviceScope.launch {
                rt.currentMode.collectLatest { mode ->
                    updateNotificationForMode(mode)
                }
            }
        }
    }

    private fun updateNotificationForMode(mode: OperatingMode) {
        val statusText = when (mode) {
            OperatingMode.CORE_CONNECTED -> "Connected to Sovereign Core (Sync Active)"
            OperatingMode.CORE_CONNECTING -> "Connecting to Sovereign Core..."
            OperatingMode.MOBILE_STANDALONE -> "Autonomous Mobile Standalone Mode"
            OperatingMode.DEGRADED -> "Operating with Degraded Capabilities"
        }
        val notificationManager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        notificationManager.notify(NOTIFICATION_ID, buildForegroundNotification(statusText))
    }

    private fun buildForegroundNotification(contentText: String): Notification {
        val launchIntent = packageManager.getLaunchIntentForPackage(packageName) ?: Intent(this, MainActivity::class.java)
        val pendingIntent = PendingIntent.getActivity(
            this,
            0,
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
        )

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("JARVIS Intelligence Hub")
            .setContentText(contentText)
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setOngoing(true)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setContentIntent(pendingIntent)
            .build()
    }

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "JARVIS Runtime Service",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Keeps JARVIS Mobile Intelligence and Core connection active"
                setShowBadge(false)
            }
            val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            manager.createNotificationChannel(channel)
        }
    }

    private fun stopForegroundService() {
        Log.i(TAG, "Stopping JarvisForegroundService gracefully")
        serviceScope.launch {
            try {
                runtime?.stop()
            } catch (e: Exception) {
                Log.e(TAG, "Error stopping runtime", e)
            } finally {
                stopForeground(STOP_FOREGROUND_REMOVE)
                stopSelf()
            }
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        Log.i(TAG, "JarvisForegroundService onDestroy()")
        // Cancel all coroutines belonging to this service instance
        serviceJob.cancel()
        // Note: We deliberately do NOT delete MobileStateStore persisted state files.
        // Persistence is preserved across process death.
        isForegroundStarted = false
    }
}
