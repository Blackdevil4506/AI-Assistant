package com.jarvis.companion.ai

import com.jarvis.companion.health.DeviceHealthMonitor
import com.jarvis.companion.health.DevicePowerMode

/**
 * Mobile AI Router for Android.
 * Evaluates directive characteristics and selects the appropriate intelligence backend:
 * 1. Gemini Nano (on-device local inference when hardware and model are ready)
 * 2. Gemini Cloud (conversational intelligence when network online and credentials configured)
 *
 * NOTE: Windows Core is an execution environment and delegation target, not an AI provider.
 * Core delegation is evaluated by Capability Resolution / VoiceInteractionController.
 *
 * Phase 10.2.3: Integrated with DeviceHealthMonitor to throttle heavy inference
 * when device is in LOW_POWER, CRITICAL_POWER, or THERMAL_LIMITED modes.
 */
class MobileAIRouter(
    val nanoProvider: GeminiNanoProvider,
    val cloudProvider: GeminiCloudProvider,
    val healthMonitor: DeviceHealthMonitor? = null
) {

    enum class IntelligenceTier {
        ON_DEVICE_NANO,
        CLOUD_GEMINI,
        OFFLINE_DEGRADED_NANO,
        ALL_INTELLIGENCE_UNAVAILABLE
    }

    data class RouterSelection(
        val provider: AIProvider?,
        val tier: IntelligenceTier
    )

    suspend fun selectIntelligenceBackend(forceLocal: Boolean = false): RouterSelection {
        val powerMode = healthMonitor?.getSnapshot()?.powerMode ?: DevicePowerMode.NORMAL

        // Under severe thermal limits or critical battery, avoid heavy local on-device NPU/GPU inference
        val avoidHeavyLocal = powerMode == DevicePowerMode.THERMAL_LIMITED || powerMode == DevicePowerMode.CRITICAL_POWER

        // 1. Check if local inference is forced or available
        if (forceLocal || (nanoProvider.isAvailable() && !avoidHeavyLocal)) {
            if (nanoProvider.isAvailable()) {
                return RouterSelection(nanoProvider, IntelligenceTier.ON_DEVICE_NANO)
            }
        }

        // 2. Check Cloud provider (preferred when device is thermally throttled or saving battery)
        if (cloudProvider.isAvailable()) {
            return RouterSelection(cloudProvider, IntelligenceTier.CLOUD_GEMINI)
        }

        // 3. Fallback to on-device Nano even if degraded (unless under critical power)
        if (nanoProvider.supportsGeminiNano() && powerMode != DevicePowerMode.CRITICAL_POWER) {
            return RouterSelection(nanoProvider, IntelligenceTier.OFFLINE_DEGRADED_NANO)
        }

        return RouterSelection(null, IntelligenceTier.ALL_INTELLIGENCE_UNAVAILABLE)
    }

    suspend fun routeAndExecute(request: AIRequestPayload): AIResponsePayload {
        val selection = selectIntelligenceBackend(request.requireLocal)
        val provider = selection.provider ?: throw IllegalStateException("No AI intelligence provider available: ${selection.tier}")
        return provider.generateResponse(request)
    }
}
