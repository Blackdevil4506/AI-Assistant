package com.jarvis.companion.service

import android.content.ComponentName
import android.content.Context
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import android.util.Log

/**
 * JarvisMediaNotificationListenerService
 *
 * Dedicated Android NotificationListenerService required by Android framework
 * to grant the JARVIS companion application legitimate access to cross-app active media sessions
 * via MediaSessionManager.getActiveSessions(ComponentName).
 *
 * Architectural & Security Invariants:
 * 1. Declared in AndroidManifest.xml with android.permission.BIND_NOTIFICATION_LISTENER_SERVICE.
 * 2. Only the Android system can bind to this service (exported=true with system signature permission).
 * 3. Does NOT execute capabilities directly or expose an alternate command execution path.
 * 4. Provides helper to verify if Notification Access has been granted by the user in Android Settings.
 */
class JarvisMediaNotificationListenerService : NotificationListenerService() {

    companion object {
        private const val TAG = "JarvisMediaNLS"

        @Volatile
        var isConnected: Boolean = false
            private set

        fun getComponentName(context: Context): ComponentName {
            return ComponentName(context, JarvisMediaNotificationListenerService::class.java)
        }

        fun isNotificationAccessGranted(context: Context): Boolean {
            val enabledListeners = Settings.Secure.getString(
                context.contentResolver,
                "enabled_notification_listeners"
            ) ?: return false
            val myComponent = getComponentName(context).flattenToString()
            return enabledListeners.contains(myComponent)
        }
    }

    override fun onListenerConnected() {
        super.onListenerConnected()
        isConnected = true
        Log.i(TAG, "JarvisMediaNotificationListenerService connected. MediaSession access active.")
    }

    override fun onListenerDisconnected() {
        super.onListenerDisconnected()
        isConnected = false
        Log.i(TAG, "JarvisMediaNotificationListenerService disconnected.")
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        // Observational only; no capability bypass
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification?) {
        // Observational only; no capability bypass
    }
}
