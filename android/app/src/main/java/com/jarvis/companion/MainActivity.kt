package com.jarvis.companion

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.lifecycle.lifecycleScope
import com.jarvis.companion.runtime.MobileJarvisRuntime
import com.jarvis.companion.service.JarvisForegroundService
import com.jarvis.companion.ui.JarvisDashboardScreen
import kotlinx.coroutines.launch

/**
 * Main Activity for JARVIS Android Companion.
 * Launches and binds to the persistent JarvisForegroundService and displays the HUD.
 */
class MainActivity : ComponentActivity() {

    private lateinit var runtime: MobileJarvisRuntime

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        // 1. Obtain shared runtime instance
        runtime = JarvisForegroundService.getRuntime(this)

        // 2. Start Foreground Service so runtime lives independent of UI
        val serviceIntent = Intent(this, JarvisForegroundService::class.java).apply {
            action = JarvisForegroundService.ACTION_START_RUNTIME
        }
        if (android.os.Build.VERSION.SDK_INT >= android.os.Build.VERSION_CODES.O) {
            startForegroundService(serviceIntent)
        } else {
            startService(serviceIntent)
        }

        // 3. Compose HUD presentation
        setContent {
            val mode by runtime.currentMode.collectAsState()
            val isCoreOnline by runtime.isCoreAvailable.collectAsState()
            val activeMissions = runtime.missionManager.listActiveMissions().map {
                "${it.title} [${it.syncState.name}]"
            }

            JarvisDashboardScreen(
                connectionStatus = if (isCoreOnline) "CONNECTED" else "STANDALONE",
                operatingMode = mode.name,
                aiProvider = runtime.cloudProvider.name,
                localAiStatus = runtime.nanoProvider.localAIStatus(),
                activeMissions = activeMissions,
                onExecuteTerminal = { cmd ->
                    lifecycleScope.launch {
                        runtime.processUserDirective(cmd)
                    }
                },
                onVoiceTrigger = {
                    // Voice prompt integration placeholder
                }
            )
        }
    }
}
