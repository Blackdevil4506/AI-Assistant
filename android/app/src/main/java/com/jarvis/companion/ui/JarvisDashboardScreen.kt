package com.jarvis.companion.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
fun JarvisDashboardScreen(
    connectionStatus: String,
    operatingMode: String = "MOBILE_STANDALONE",
    aiProvider: String = "gemini_cloud",
    localAiStatus: String = "UNAVAILABLE",
    activeMissions: List<String>,
    onExecuteTerminal: (String) -> Unit,
    onVoiceTrigger: () -> Unit
) {
    var terminalInput by remember { mutableStateOf("") }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(Color(0xFF0D1117))
            .padding(16.dp)
    ) {
        // Top Header: System Status & HUD Banner
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = "J.A.R.V.I.S.",
                color = Color(0xFF00E5FF),
                fontSize = 24.sp,
                style = MaterialTheme.typography.titleLarge
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Badge(
                    containerColor = if (operatingMode == "CORE_CONNECTED") Color(0xFF00E676) else Color(0xFFFFB300)
                ) {
                    Text(operatingMode, color = Color.Black, modifier = Modifier.padding(4.dp))
                }
                Badge(
                    containerColor = if (connectionStatus == "CONNECTED") Color(0xFF00E676) else Color(0xFFFF5252)
                ) {
                    Text(connectionStatus, color = Color.Black, modifier = Modifier.padding(4.dp))
                }
            }
        }

        Spacer(modifier = Modifier.height(8.dp))

        // Provider & Local AI status chip
        Row(
            modifier = Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween
        ) {
            Text("AI: $aiProvider", color = Color(0xFF8B949E), fontSize = 12.sp)
            Text("Nano: $localAiStatus", color = Color(0xFF8B949E), fontSize = 12.sp)
        }

        Spacer(modifier = Modifier.height(16.dp))

        // Center Voice Trigger HUD
        Box(
            modifier = Modifier
                .fillMaxWidth()
                .height(140.dp)
                .background(Color(0xFF161B22)),
            contentAlignment = Alignment.Center
        ) {
            Button(
                onClick = onVoiceTrigger,
                colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF00E5FF))
            ) {
                Text("PUSH TO TALK", color = Color.Black)
            }
        }

        Spacer(modifier = Modifier.height(16.dp))

        // Mission Tracker Section
        Text("ACTIVE MISSIONS", color = Color.White, fontSize = 14.sp)
        LazyColumn(
            modifier = Modifier
                .fillMaxWidth()
                .weight(1f)
        ) {
            items(activeMissions) { mission ->
                Card(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(vertical = 4.dp),
                    colors = CardDefaults.cardColors(containerColor = Color(0xFF21262D))
                ) {
                    Text(mission, color = Color.White, modifier = Modifier.padding(12.dp))
                }
            }
        }

        Spacer(modifier = Modifier.height(8.dp))

        // Remote Terminal Command Bar
        Row(
            modifier = Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically
        ) {
            TextField(
                value = terminalInput,
                onValueChange = { terminalInput = it },
                placeholder = { Text("Remote Terminal Command...", color = Color.Gray) },
                modifier = Modifier.weight(1f),
                colors = TextFieldDefaults.colors(
                    focusedTextColor = Color.White,
                    unfocusedTextColor = Color.White,
                    focusedContainerColor = Color(0xFF161B22),
                    unfocusedContainerColor = Color(0xFF161B22)
                )
            )
            Spacer(modifier = Modifier.width(8.dp))
            Button(
                onClick = {
                    if (terminalInput.isNotBlank()) {
                        onExecuteTerminal(terminalInput)
                        terminalInput = ""
                    }
                },
                colors = ButtonDefaults.buttonColors(containerColor = Color(0xFF00E5FF))
            ) {
                Text("RUN", color = Color.Black)
            }
        }
    }
}
