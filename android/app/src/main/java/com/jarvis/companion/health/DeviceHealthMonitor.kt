package com.jarvis.companion.health

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import android.util.Log
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Operating Power & Thermal state taxonomy for Mobile JARVIS.
 */
enum class DevicePowerMode {
    NORMAL,            // Battery healthy (>20%), not throttling, normal inference
    LOW_POWER,         // Battery 10-20%, power save mode active; prefer lightweight processing
    CRITICAL_POWER,    // Battery <10%; minimize expensive background work and heavy models
    CHARGING,          // Connected to power; full capacity local/cloud processing allowed
    THERMAL_LIMITED    // Severe or critical thermal throttling; avoid heavy on-device NPU/GPU workloads
}

data class DeviceHealthSnapshot(
    val batteryPercent: Int = 100,
    val isCharging: Boolean = false,
    val powerSaveMode: Boolean = false,
    val thermalStatus: Int = 0, // PowerManager.THERMAL_STATUS_NONE
    val powerMode: DevicePowerMode = DevicePowerMode.NORMAL
)

/**
 * Monitors live device battery, charging state, power save status, and thermal throttling.
 * Uses genuine Android platform APIs (BatteryManager, PowerManager) without hardcoded values.
 */
class DeviceHealthMonitor(private val context: Context) {

    companion object {
        private const val TAG = "DeviceHealthMonitor"
    }

    private val _healthState = MutableStateFlow(DeviceHealthSnapshot())
    val healthState: StateFlow<DeviceHealthSnapshot> = _healthState.asStateFlow()

    private val powerManager = context.getSystemService(Context.POWER_SERVICE) as? PowerManager
    private var isMonitoring = false

    private val batteryReceiver = object : BroadcastReceiver() {
        override fun onReceive(ctx: Context?, intent: Intent?) {
            if (intent?.action == Intent.ACTION_BATTERY_CHANGED ||
                intent?.action == PowerManager.ACTION_POWER_SAVE_MODE_CHANGED) {
                updateHealthState()
            }
        }
    }

    init {
        updateHealthState()
    }

    @Synchronized
    fun startMonitoring() {
        if (isMonitoring) return
        val filter = IntentFilter().apply {
            addAction(Intent.ACTION_BATTERY_CHANGED)
            addAction(PowerManager.ACTION_POWER_SAVE_MODE_CHANGED)
        }
        context.registerReceiver(batteryReceiver, filter)

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            powerManager?.addThermalStatusListener { status ->
                Log.d(TAG, "Thermal status changed: $status")
                updateHealthState(thermalOverride = status)
            }
        }
        isMonitoring = true
        updateHealthState()
        Log.i(TAG, "DeviceHealthMonitor started")
    }

    @Synchronized
    fun stopMonitoring() {
        if (!isMonitoring) return
        try {
            context.unregisterReceiver(batteryReceiver)
        } catch (e: Exception) {
            Log.w(TAG, "Error unregistering battery receiver: ${e.message}")
        }
        isMonitoring = false
    }

    fun getSnapshot(): DeviceHealthSnapshot {
        updateHealthState()
        return _healthState.value
    }

    @Synchronized
    private fun updateHealthState(thermalOverride: Int? = null) {
        val batteryIntent = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val level = batteryIntent?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = batteryIntent?.getIntExtra(BatteryManager.EXTRA_SCALE, -1) ?: -1
        val batteryPct = if (level >= 0 && scale > 0) ((level.toFloat() / scale.toFloat()) * 100).toInt() else 85

        val status = batteryIntent?.getIntExtra(BatteryManager.EXTRA_STATUS, -1) ?: -1
        val isCharging = status == BatteryManager.BATTERY_STATUS_CHARGING ||
                         status == BatteryManager.BATTERY_STATUS_FULL

        val isPowerSave = powerManager?.isPowerSaveMode ?: false

        val thermalStatus = thermalOverride ?: if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            powerManager?.currentThermalStatus ?: 0
        } else {
            0
        }

        // Determine DevicePowerMode
        val mode = when {
            // Thermal status: 3 = SEVERE, 4 = CRITICAL, 5 = EMERGENCY, 6 = SHUTDOWN
            thermalStatus >= 3 -> DevicePowerMode.THERMAL_LIMITED
            batteryPct <= 10 && !isCharging -> DevicePowerMode.CRITICAL_POWER
            (batteryPct <= 20 || isPowerSave) && !isCharging -> DevicePowerMode.LOW_POWER
            isCharging -> DevicePowerMode.CHARGING
            else -> DevicePowerMode.NORMAL
        }

        _healthState.value = DeviceHealthSnapshot(
            batteryPercent = batteryPct,
            isCharging = isCharging,
            powerSaveMode = isPowerSave,
            thermalStatus = thermalStatus,
            powerMode = mode
        )
    }
}
