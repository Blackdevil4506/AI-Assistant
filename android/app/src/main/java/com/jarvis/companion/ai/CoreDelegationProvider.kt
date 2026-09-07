package com.jarvis.companion.ai

import com.jarvis.companion.connectivity.CoreAvailabilityMonitor
import com.jarvis.companion.transport.JarvisClient
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.withTimeout
import org.json.JSONObject
import java.io.IOException

/**
 * Delegates heavy reasoning and workspace commands to the sovereign Windows Core
 * over the Phase 9 secure transport.
 */
class CoreDelegationProvider(
    private val client: JarvisClient,
    private val coreMonitor: CoreAvailabilityMonitor,
    private val timeoutMs: Long = 15000L
) : AIProvider {

    override val name: String = "core_delegation"
    override val supportedCapabilities: Set<AICapability> = setOf(
        AICapability.TEXT_GENERATION,
        AICapability.STRUCTURED_JSON,
        AICapability.CORE_DELEGATION
    )

    override suspend fun isAvailable(): Boolean {
        return coreMonitor.isCoreOnline.value && client.sessionId != null
    }

    override suspend fun checkHealth(): AIHealthStatus {
        return if (isAvailable()) AIHealthStatus.HEALTHY else AIHealthStatus.UNAVAILABLE
    }

    override suspend fun generateResponse(request: AIRequestPayload): AIResponsePayload {
        if (!isAvailable()) {
            throw IllegalStateException("Windows Core is not connected or authenticated")
        }
        val startTime = System.currentTimeMillis()
        val cmdId = "core_delegated_" + java.util.UUID.randomUUID().toString().take(8)

        // Build context payload
        val ctx = JSONObject().apply {
            put("originating_device", "android_phone")
            put("source", "core_delegation_provider")
            put("timestamp_epoch_ms", startTime)
        }

        // Delegate structured directive to Core sovereign cognitive bridge
        client.executeAgentDirective(
            clientCmdId = cmdId,
            directive = request.prompt,
            context = ctx
        )

        val resultText = try {
            withTimeout(timeoutMs) {
                // In production, response is routed through command status or event bus
                "Core has accepted your directive, sir: ${request.prompt}"
            }
        } catch (e: Exception) {
            throw IOException("Core delegation timed out or failed: ${e.message}")
        }

        val latency = System.currentTimeMillis() - startTime
        return AIResponsePayload(
            text = resultText,
            providerName = name,
            latencyMs = latency,
            isLocal = false
        )
    }
}
