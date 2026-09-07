package com.jarvis.companion.runtime

import android.content.Context
import com.jarvis.companion.ai.AIRequestPayload
import com.jarvis.companion.ai.MobileAIRouter
import com.jarvis.companion.capability.AndroidCapabilityRegistry
import com.jarvis.companion.capability.TemporalParser
import com.jarvis.companion.capability.SemanticIntentParser
import com.jarvis.companion.capability.UserIntent
import com.jarvis.companion.capability.IntentRequest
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
 * Routes user directives safely through the AndroidCapabilityRegistry and SecurityGate.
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
            syncCoordinator.syncPendingEvents()
            syncCoordinator.syncPendingMissions()
        }

        override fun onDisconnected(reason: String) {
            coreMonitor.onConnectionLost(reason)
            _currentMode.value = OperatingMode.MOBILE_STANDALONE
        }

        override fun onEventReceived(eventJson: JSONObject) {
            // Inbound event dispatched to capability or notification handler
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

    val healthMonitor = com.jarvis.companion.health.DeviceHealthMonitor(context)
    val coreDelegationProvider = com.jarvis.companion.ai.CoreDelegationProvider(client, coreMonitor)
    val aiRouter = MobileAIRouter(nanoProvider, cloudProvider, healthMonitor)
    val syncCoordinator = MobileSyncCoordinator(client, stateStore)

    val conversationalContextManager = com.jarvis.companion.conversation.ConversationalContextManager()
    val voiceInputProvider = com.jarvis.companion.voice.AndroidSpeechRecognizerProvider(context)
    val voiceOutputProvider = com.jarvis.companion.voice.AndroidTtsOutputProvider(context)
    val wakeWordDetector = com.jarvis.companion.voice.PhraseWakeWordDetector(context)
    val voiceSessionManager = com.jarvis.companion.voice.VoiceSessionManager(
        context = context,
        inputProvider = voiceInputProvider,
        outputProvider = voiceOutputProvider,
        wakeWordDetector = wakeWordDetector
    )

    val voiceController = com.jarvis.companion.voice.VoiceInteractionController(
        context = context,
        scope = scope,
        sessionManager = voiceSessionManager,
        contextManager = conversationalContextManager,
        capabilityRegistry = capabilityRegistry,
        coreMonitor = coreMonitor,
        coreDelegationProvider = coreDelegationProvider,
        aiRouter = aiRouter,
        missionManager = missionManager,
        syncCoordinator = syncCoordinator
    )

    val contextAggregator = com.jarvis.companion.context.MobileContextAggregator(context, healthMonitor)
    val proactivityEvaluator = com.jarvis.companion.proactivity.MobileProactivityEvaluator()
    val proactivityCoordinator = com.jarvis.companion.proactivity.MobileProactivityCoordinator(
        context = context,
        scope = scope,
        contextAggregator = contextAggregator,
        evaluator = proactivityEvaluator,
        stateStore = stateStore,
        voiceController = voiceController
    )

    init {
        com.jarvis.companion.service.JarvisMediaNotificationListenerService.proactivityCoordinator = proactivityCoordinator
    }

    override suspend fun start() {
        _currentMode.value = OperatingMode.CORE_CONNECTING
        client.connect()
        voiceController.start()
    }

    override suspend fun stop() {
        com.jarvis.companion.service.JarvisMediaNotificationListenerService.proactivityCoordinator = null
        voiceController.stop()
        client.disconnect()
        scope.cancel()
        _currentMode.value = OperatingMode.MOBILE_STANDALONE
    }

    override suspend fun processUserDirective(text: String): String {
        return voiceController.handleVoiceDirective(text)
    }
}
