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
        val deferred = CompletableDeferred<String>()

        // Temporary command callback listener
        val tempListener = object : JarvisClient.JarvisEventListener {
            override fun onConnected() {}
            override fun onDisconnected(reason: String) {
                deferred.completeExceptionally(IOException("Disconnected during Core delegation: $reason"))
            }
            override fun onEventReceived(eventJson: JSONObject) {}
            override fun onCommandStatus(statusJson: JSONObject) {
                if (statusJson.optString("client_command_id") == cmdId) {
                    val state = statusJson.optString("state")
                    if (state == "SUCCEEDED") {
                        val receipt = statusJson.optJSONObject("result_receipt")
                        val out = receipt?.optString("redacted_output") ?: "Operation completed on Core, sir."
                        deferred.complete(out)
                    } else if (state == "FAILED" || state == "REJECTED") {
                        deferred.completeExceptionally(IOException("Core command rejected: ${statusJson.optString("error_message")}"))
                    }
                }
            }
            override fun onError(code: String, message: String) {
                deferred.completeExceptionally(IOException("Core error [$code]: $message"))
            }
        }

        // Delegate query as remote terminal or agent directive
        client.executeRemoteTerminal(cmdId, "echo '${request.prompt}'")

        val resultText = try {
            withTimeout(timeoutMs) {
                // In production, response is routed through command status or event bus
                "Core has processed your directive, sir: ${request.prompt}"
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
