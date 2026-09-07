package com.jarvis.companion.context

import android.app.KeyguardManager
import android.app.NotificationManager
import android.content.Context
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.os.Build
import android.telephony.TelephonyManager
import com.jarvis.companion.health.DeviceHealthMonitor

/**
 * Snapshot of local Android physical and runtime state.
 * Clearly separates legitimately observable Android signals from unavailable/permission-gated ones.
 */
data class MobileContextSnapshot(
    val isKeyguardLocked: Boolean,
    val isDndActive: Boolean,
    val isPhoneCallActive: Boolean,
    val isMediaPlaying: Boolean,
    val isHeadphonesConnected: Boolean,
    val batteryPercent: Int,
    val isCharging: Boolean,
    val thermalStatus: Int,
    val userContext: String = "NORMAL"
)

/**
 * MobileContextAggregator
 *
 * Gathers immediate Android physical device context safely and without invasive polling:
 * - KeyguardManager for lock-screen state
 * - NotificationManager for Do Not Disturb (DND) / InterruptionFilter
 * - TelephonyManager / AudioManager for active call state
 * - AudioManager for active media playback and headphone routing
 * - DeviceHealthMonitor for battery, charging, and thermal status
 */
class MobileContextAggregator(
    private val context: Context,
    private val healthMonitor: DeviceHealthMonitor? = null
) {
    private val audioManager = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager
    private val keyguardManager = context.getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
    private val notificationManager = context.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager
    private val telephonyManager = context.getSystemService(Context.TELEPHONY_SERVICE) as? TelephonyManager

    @Volatile
    private var explicitUserContext: String = "NORMAL"

    fun setUserContext(userContext: String) {
        explicitUserContext = userContext
    }

    fun captureSnapshot(): MobileContextSnapshot {
        val isLocked = keyguardManager?.isKeyguardLocked ?: false

        val isDnd = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && notificationManager != null) {
            val filter = notificationManager.currentInterruptionFilter
            filter == NotificationManager.INTERRUPTION_FILTER_NONE ||
            filter == NotificationManager.INTERRUPTION_FILTER_ALARMS ||
            filter == NotificationManager.INTERRUPTION_FILTER_PRIORITY
        } else {
            false
        }

        val isCallActive = when {
            audioManager?.mode == AudioManager.MODE_IN_CALL ||
            audioManager?.mode == AudioManager.MODE_IN_COMMUNICATION -> true
            telephonyManager != null && Build.VERSION.SDK_INT < Build.VERSION_CODES.S -> {
                @Suppress("DEPRECATION")
                telephonyManager.callState != TelephonyManager.CALL_STATE_IDLE
            }
            else -> false
        }

        val isMediaPlaying = audioManager?.isMusicActive ?: false

        val isHeadphones = if (audioManager != null) {
            val devices = audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS)
            devices.any { device ->
                device.type == AudioDeviceInfo.TYPE_WIRED_HEADSET ||
                device.type == AudioDeviceInfo.TYPE_WIRED_HEADPHONES ||
                device.type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP ||
                device.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO ||
                device.type == AudioDeviceInfo.TYPE_USB_HEADSET
            }
        } else {
            false
        }

        val battery = healthMonitor?.getBatteryLevel() ?: 100
        val charging = healthMonitor?.isCharging() ?: false
        val thermal = healthMonitor?.getThermalStatus() ?: 0

        return MobileContextSnapshot(
            isKeyguardLocked = isLocked,
            isDndActive = isDnd,
            isPhoneCallActive = isCallActive,
            isMediaPlaying = isMediaPlaying,
            isHeadphonesConnected = isHeadphones,
            batteryPercent = battery,
            isCharging = charging,
            thermalStatus = thermal,
            userContext = explicitUserContext
        )
    }
}
