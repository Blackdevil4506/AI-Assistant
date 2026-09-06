package com.jarvis.companion.runtime

import kotlinx.coroutines.flow.StateFlow

/**
 * Explicit operating modes for Mobile JARVIS Runtime.
 */
enum class OperatingMode {
    MOBILE_STANDALONE,   // Operating autonomously using local intelligence & native capabilities
    CORE_CONNECTING,     // Attempting handshake/transport link to primary Windows Core
    CORE_CONNECTED,      // Authenticated with Core, continuous session & outbox synchronization active
    DEGRADED             // Resource exhaustion, hardware failure, or permission denials
}

/**
 * Lifecycle and state interface for the background-resilient JARVIS mobile runtime.
 */
interface JarvisRuntime {
    val currentMode: StateFlow<OperatingMode>
    val isCoreAvailable: StateFlow<Boolean>
    
    suspend fun start()
    suspend fun stop()
    suspend fun processUserDirective(text: String): String
}
