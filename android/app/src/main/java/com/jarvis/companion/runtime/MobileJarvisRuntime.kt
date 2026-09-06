package com.jarvis.companion.runtime

import android.content.Context
import com.jarvis.companion.ai.AIRequestPayload
import com.jarvis.companion.ai.MobileAIRouter
import com.jarvis.companion.capability.AndroidCapabilityRegistry
import com.jarvis.companion.connectivity.CoreAvailabilityMonitor
import com.jarvis.companion.connectivity.CoreConnectionState
import com.jarvis.companion.mission.MobileMissionManager
import com.jarvis.companion.state.MobileStateStore
import com.jarvis.companion.sync.MobileSyncCoordinator
import com.jarvis.companion.transport.JarvisClient
import kotlinx.coroutines.*
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONObject
import java.io.File

/**
 * Concrete implementation of Mobile JARVIS Runtime.
 * Runs autonomously on Android and coordinates seamlessly with Core when connected.
 */
class MobileJarvisRuntime(
    private val context: Context,
    private val serverUrl: String,
    private val apiKeyProvider: () -> String? = { null },
    storageDir: File = context.filesDir
) : JarvisRuntime {

    private val scope = CoroutineScope(Dispatchers.Default + SupervisorJob())

    val stateStore = MobileStateStore(storageDir)
    val coreMonitor = CoreAvailabilityMonitor()
    val capabilityRegistry = AndroidCapabilityRegistry(context)
    val missionManager = MobileMissionManager(context, stateStore, capabilityRegistry)

    private val _currentMode = MutableStateFlow(OperatingMode.MOBILE_STANDALONE)
    override val currentMode: StateFlow<OperatingMode> = _currentMode.asStateFlow()

    override val isCoreAvailable: StateFlow<Boolean> = coreMonitor.isCoreOnline

    val nanoProvider = com.jarvis.companion.ai.GeminiNanoProvider()
    val cloudProvider = com.jarvis.companion.ai.GeminiCloudProvider(apiKeyProvider)

    val client: JarvisClient = JarvisClient(serverUrl, object : JarvisClient.JarvisEventListener {
        override fun onConnected() {
            coreMonitor.onConnectedAndAuthenticated()
            _currentMode.value = OperatingMode.CORE_CONNECTED
            syncCoordinator.performInitialSync()
            syncCoordinator.syncPendingMissions()
        }

        override fun onDisconnected(reason: String) {
            coreMonitor.onConnectionLost(reason)
            _currentMode.value = OperatingMode.MOBILE_STANDALONE
        }

        override fun onEventReceived(eventJson: JSONObject) {
            // Handle inbound events from Core
        }

        override fun onCommandStatus(statusJson: JSONObject) {
            val clientCmdId = statusJson.optString("client_command_id")
            if (clientCmdId.startsWith("sync_mob_msn_")) {
                val provId = clientCmdId.removePrefix("sync_")
                val isSucceeded = statusJson.optString("state") == "SUCCEEDED"
                val receipt = statusJson.optJSONObject("result_receipt")
                val canonicalId = receipt?.optString("canonical_mission_id") ?: "msn_core_$provId"
                syncCoordinator.handleReconciliationResponse(provId, canonicalId, isSucceeded)
            }
        }

        override fun onError(code: String, message: String) {
            if (code == "UNAUTHENTICATED" || code == "FORBIDDEN") {
                _currentMode.value = OperatingMode.DEGRADED
            }
        }
    })

    val coreDelegationProvider = com.jarvis.companion.ai.CoreDelegationProvider(client, coreMonitor)
    val aiRouter = MobileAIRouter(nanoProvider, cloudProvider, coreDelegationProvider)
    val syncCoordinator = MobileSyncCoordinator(client, stateStore)

    override suspend fun start() {
        _currentMode.value = OperatingMode.CORE_CONNECTING
        client.connect()
    }

    override suspend fun stop() {
        client.disconnect()
        scope.cancel()
        _currentMode.value = OperatingMode.MOBILE_STANDALONE
    }

    override suspend fun processUserDirective(text: String): String {
        val tClean = text.trim().lowercase()

        // 1. Check for autonomous mobile reminder intent
        if (tClean.startsWith("remind me to ") || tClean.contains("set a reminder")) {
            val reminderTitle = text.substringAfter("remind me to ").substringBefore(" at ").substringBefore(" tomorrow").trim()
            val targetEpoch = System.currentTimeMillis() + 86400000L // 24 hours out
            val mission = missionManager.createReminderMission(
                title = if (reminderTitle.isNotBlank()) reminderTitle else "Follow up",
                targetEpochMs = targetEpoch
            )
            
            // If connected, sync immediately
            if (_currentMode.value == OperatingMode.CORE_CONNECTED) {
                syncCoordinator.syncPendingMissions()
            }
            return "Certainly, sir. I have scheduled your reminder to '${mission.title}'."
        }

        // 2. Otherwise route via Mobile AI Router
        return try {
            val resp = aiRouter.routeAndExecute(AIRequestPayload(prompt = text))
            resp.text
        } catch (e: Exception) {
            "I encountered a difficulty processing that directive locally, sir: ${e.message}"
        }
    }
}
