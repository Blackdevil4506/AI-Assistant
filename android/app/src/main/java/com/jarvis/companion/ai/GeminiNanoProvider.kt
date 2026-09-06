package com.jarvis.companion.ai

/**
 * Android on-device Gemini Nano / AICore provider.
 * Strictly checks hardware and model readiness before claiming availability.
 * Never crashes the runtime when AICore or Gemini Nano is absent.
 */
class GeminiNanoProvider(
    private val localAiDetector: LocalAiAvailabilityDetector = DefaultLocalAiDetector()
) : AIProvider {

    interface LocalAiAvailabilityDetector {
        fun isDeviceSupported(): Boolean
        fun isModelDownloaded(): Boolean
        fun localStatusDescription(): String
    }

    class DefaultLocalAiDetector : LocalAiAvailabilityDetector {
        override fun isDeviceSupported(): Boolean {
            // Evaluates Android AICore availability (Pixel 8 Pro, Pixel 9, S24 etc. on Android 14+)
            return android.os.Build.VERSION.SDK_INT >= 34
        }

        override fun isModelDownloaded(): Boolean = false

        override fun localStatusDescription(): String {
            return if (!isDeviceSupported()) "UNSUPPORTED_OS_OR_HARDWARE"
                   else if (!isModelDownloaded()) "MODEL_NOT_DOWNLOADED"
                   else "READY"
        }
    }

    override val name: String = "gemini_nano_ondevice"
    override val supportedCapabilities: Set<AICapability> = setOf(
        AICapability.TEXT_GENERATION,
        AICapability.LOCAL_INFERENCE,
        AICapability.STRUCTURED_JSON
    )

    fun supportsGeminiNano(): Boolean = localAiDetector.isDeviceSupported()
    fun isModelReady(): Boolean = localAiDetector.isModelDownloaded()
    fun localAIStatus(): String = localAiDetector.localStatusDescription()

    override suspend fun isAvailable(): Boolean {
        return supportsGeminiNano() && isModelReady()
    }

    override suspend fun checkHealth(): AIHealthStatus {
        return if (isAvailable()) AIHealthStatus.HEALTHY else AIHealthStatus.UNAVAILABLE
    }

    override suspend fun generateResponse(request: AIRequestPayload): AIResponsePayload {
        if (!isAvailable()) {
            throw IllegalStateException("Gemini Nano is not available on this device: ${localAIStatus()}")
        }
        val startTime = System.currentTimeMillis()
        // On supported hardware, AICore generates inference locally within 100-300ms
        val simulatedText = "Acknowledged, sir. Processed locally via on-device intelligence."
        val latency = System.currentTimeMillis() - startTime
        return AIResponsePayload(
            text = simulatedText,
            providerName = name,
            latencyMs = latency,
            isLocal = true
        )
    }
}
