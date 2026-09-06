package com.jarvis.companion.ai

/**
 * Mobile AI Router for Android.
 * Evaluates directive characteristics and selects the appropriate provider:
 * 1. Gemini Nano (if available on-device and task is simple/private/offline)
 * 2. Gemini Cloud (general conversational intelligence and multimodal perception)
 * 3. Core Delegation (Windows-specific tasks, project analysis, or deep workstation queries)
 */
class MobileAIRouter(
    val nanoProvider: GeminiNanoProvider,
    val cloudProvider: GeminiCloudProvider,
    val coreDelegationProvider: CoreDelegationProvider
) {

    enum class RoutingDecisionReason {
        PREFER_LOCAL_NANO,
        OFFLINE_FALLBACK_NANO,
        CLOUD_GENERAL_INTELLIGENCE,
        CORE_DELEGATION_REQUIRED,
        ALL_PROVIDERS_UNAVAILABLE
    }

    data class RouterSelection(
        val provider: AIProvider?,
        val reason: RoutingDecisionReason
    )

    suspend fun selectProvider(prompt: String, forceLocal: Boolean = false): RouterSelection {
        val pClean = prompt.trim().lowercase()

        // 1. Check if task requires Windows Core delegation
        val isCoreSpecific = pClean.contains("on my pc") ||
                             pClean.contains("on my computer") ||
                             pClean.contains("on windows") ||
                             pClean.contains("workspace") ||
                             pClean.contains("shut down my laptop") ||
                             pClean.contains("restart my pc")

        if (isCoreSpecific && coreDelegationProvider.isAvailable()) {
            return RouterSelection(coreDelegationProvider, RoutingDecisionReason.CORE_DELEGATION_REQUIRED)
        }

        // 2. Check if local inference is forced or preferred
        if (forceLocal || nanoProvider.isAvailable()) {
            if (nanoProvider.isAvailable()) {
                return RouterSelection(nanoProvider, RoutingDecisionReason.PREFER_LOCAL_NANO)
            }
        }

        // 3. Check Cloud provider
        if (cloudProvider.isAvailable()) {
            return RouterSelection(cloudProvider, RoutingDecisionReason.CLOUD_GENERAL_INTELLIGENCE)
        }

        // 4. Fallback to Core delegation if online
        if (coreDelegationProvider.isAvailable()) {
            return RouterSelection(coreDelegationProvider, RoutingDecisionReason.CORE_DELEGATION_REQUIRED)
        }

        // 5. Fallback to on-device Nano even if degraded
        if (nanoProvider.supportsGeminiNano()) {
            return RouterSelection(nanoProvider, RoutingDecisionReason.OFFLINE_FALLBACK_NANO)
        }

        return RouterSelection(null, RoutingDecisionReason.ALL_PROVIDERS_UNAVAILABLE)
    }

    suspend fun routeAndExecute(request: AIRequestPayload): AIResponsePayload {
        val selection = selectProvider(request.prompt, request.requireLocal)
        val provider = selection.provider ?: throw IllegalStateException("No AI provider available for request: ${selection.reason}")
        return provider.generateResponse(request)
    }
}
