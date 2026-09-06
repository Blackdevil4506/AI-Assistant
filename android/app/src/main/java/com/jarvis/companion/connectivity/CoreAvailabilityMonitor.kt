package com.jarvis.companion.connectivity

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Detailed availability and handshake states for the sovereign Windows Core.
 */
enum class CoreConnectionState {
    CORE_UNKNOWN,          // Initial state before probe
    CORE_AVAILABLE,        // Network endpoint pingable/discoverable
    CORE_UNAVAILABLE,      // Host unreachable or laptop offline
    CORE_CONNECTING,       // WebSocket transport connecting
    CORE_AUTHENTICATING,   // Challenge-response Ed25519 signature exchange
    CORE_SYNCING,          // sync.hello backlog synchronization
    CORE_DEGRADED          // Intermittent drops or high latency
}

/**
 * Monitors and coordinates Core connectivity state transitions.
 */
class CoreAvailabilityMonitor {

    private val _connectionState = MutableStateFlow(CoreConnectionState.CORE_UNKNOWN)
    val connectionState: StateFlow<CoreConnectionState> = _connectionState.asStateFlow()

    private val _isCoreOnline = MutableStateFlow(false)
    val isCoreOnline: StateFlow<Boolean> = _isCoreOnline.asStateFlow()

    fun updateState(newState: CoreConnectionState) {
        _connectionState.value = newState
        _isCoreOnline.value = (newState == CoreConnectionState.CORE_AVAILABLE ||
                               newState == CoreConnectionState.CORE_SYNCING ||
                               newState == CoreConnectionState.CORE_AUTHENTICATING)
    }

    fun onConnectedAndAuthenticated() {
        _connectionState.value = CoreConnectionState.CORE_SYNCING
        _isCoreOnline.value = true
    }

    fun onSyncCompleted() {
        _connectionState.value = CoreConnectionState.CORE_AVAILABLE
        _isCoreOnline.value = true
    }

    fun onConnectionLost(reason: String? = null) {
        _connectionState.value = CoreConnectionState.CORE_UNAVAILABLE
        _isCoreOnline.value = false
    }
}
