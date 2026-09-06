package com.jarvis.companion.ai

/**
 * Declares the capabilities supported by an Android AI provider.
 */
enum class AICapability {
    TEXT_GENERATION,
    STREAMING,
    STRUCTURED_JSON,
    LOCAL_INFERENCE,
    CORE_DELEGATION
}

/**
 * Health status of an AI provider.
 */
enum class AIHealthStatus {
    HEALTHY,
    DEGRADED,
    UNAVAILABLE
}

data class AIRequestPayload(
    val prompt: String,
    val systemPrompt: String? = null,
    val maxTokens: Int = 1024,
    val temperature: Float = 0.7f,
    val requireLocal: Boolean = false
)

data class AIResponsePayload(
    val text: String,
    val providerName: String,
    val latencyMs: Long,
    val isLocal: Boolean
)

/**
 * Standard AI provider contract for Android Mobile JARVIS.
 * JARVIS remains the authority; providers supply intelligence.
 */
interface AIProvider {
    val name: String
    val supportedCapabilities: Set<AICapability>
    
    suspend fun isAvailable(): Boolean
    suspend fun checkHealth(): AIHealthStatus
    suspend fun generateResponse(request: AIRequestPayload): AIResponsePayload
}
