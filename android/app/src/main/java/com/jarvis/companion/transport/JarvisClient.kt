package com.jarvis.companion.transport

import android.util.Log
import okhttp3.*
import org.json.JSONObject
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * Native OkHttp client implementing the JARVIS Phase 9 protocol:
 * - SAS Pairing
 * - Monotonic Sequence Tracking
 * - Replay prevention
 * - Durable outbox ACKs
 * - Remote terminal dispatch
 */
class JarvisClient(
    private val serverUrl: String,
    private val listener: JarvisEventListener
) {
    interface JarvisEventListener {
        fun onConnected()
        fun onDisconnected(reason: String)
        fun onEventReceived(eventJson: JSONObject)
        fun onCommandStatus(statusJson: JSONObject)
        fun onError(code: String, message: String)
    }

    private val client = OkHttpClient.Builder()
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(15, TimeUnit.SECONDS)
        .build()

    private var webSocket: WebSocket? = null
    private val sequenceCounter = AtomicInteger(0)
    var sessionId: String? = null
        private set

    fun connect() {
        val request = Request.Builder().url(serverUrl).build()
        webSocket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(ws: WebSocket, response: Response) {
                listener.onConnected()
            }

            override fun onMessage(ws: WebSocket, text: String) {
                handleIncomingMessage(text)
            }

            override fun onClosed(ws: WebSocket, code: Int, reason: String) {
                listener.onDisconnected(reason)
            }

            override fun onFailure(ws: WebSocket, t: Throwable, response: Response?) {
                listener.onDisconnected(t.message ?: "Connection failure")
            }
        })
    }

    fun disconnect() {
        webSocket?.close(1000, "Client disconnect")
        webSocket = null
    }

    fun sendPairingInitiate(deviceId: String, deviceName: String, pubKeyB64: String) {
        val msg = JSONObject().apply {
            put("type", "pairing.initiate")
            put("device_id", deviceId)
            put("device_name", deviceName)
            put("device_type", "android_phone")
            put("public_key_b64", pubKeyB64)
            put("requested_role", "TRUSTED_MOBILE")
        }
        webSocket?.send(msg.toString())
    }

    fun sendSyncHello(lastAckSeq: Int) {
        val msg = JSONObject().apply {
            put("type", "sync.hello")
            put("session_id", sessionId)
            put("last_ack_seq", lastAckSeq)
            put("sequence_num", sequenceCounter.incrementAndGet())
        }
        webSocket?.send(msg.toString())
    }

    fun sendSyncAck(ackSeq: Int) {
        val msg = JSONObject().apply {
            put("type", "sync.ack")
            put("session_id", sessionId)
            put("ack_seq", ackSeq)
            put("sequence_num", sequenceCounter.incrementAndGet())
        }
        webSocket?.send(msg.toString())
    }

    fun executeRemoteTerminal(clientCmdId: String, commandStr: String) {
        val payload = JSONObject().apply {
            put("command_str", commandStr)
        }
        val msg = JSONObject().apply {
            put("type", "command.execute")
            put("session_id", sessionId)
            put("sequence_num", sequenceCounter.incrementAndGet())
            put("client_command_id", clientCmdId)
            put("command_type", "REMOTE_TERMINAL")
            put("payload", payload)
        }
        webSocket?.send(msg.toString())
    }

    fun executeAgentDirective(clientCmdId: String, directive: String, context: JSONObject? = null, missionId: String? = null) {
        val payload = JSONObject().apply {
            put("directive", directive)
            if (context != null) {
                put("context", context)
            }
            if (missionId != null) {
                put("mission_id", missionId)
            }
        }
        val msg = JSONObject().apply {
            put("type", "command.execute")
            put("session_id", sessionId)
            put("sequence_num", sequenceCounter.incrementAndGet())
            put("client_command_id", clientCmdId)
            put("command_type", "AGENT_DIRECTIVE")
            if (missionId != null) {
                put("mission_id", missionId)
            }
            put("payload", payload)
        }
        webSocket?.send(msg.toString())
    }

    fun sendCommandConfirm(clientCmdId: String, confirmationId: String, approved: Boolean) {
        val msg = JSONObject().apply {
            put("type", "command.confirm")
            put("session_id", sessionId)
            put("sequence_num", sequenceCounter.incrementAndGet())
            put("client_command_id", clientCmdId)
            put("confirmation_id", confirmationId)
            put("approved", approved)
        }
        webSocket?.send(msg.toString())
    }

    fun sendRawMessage(json: JSONObject) {
        if (!json.has("sequence_num")) {
            json.put("sequence_num", sequenceCounter.incrementAndGet())
        }
        webSocket?.send(json.toString())
    }

    private fun handleIncomingMessage(text: String) {
        try {
            val json = JSONObject(text)
            val type = json.optString("type")
            when {
                type == "auth.session_established" -> {
                    sessionId = json.optString("session_id")
                    listener.onConnected()
                }
                type == "command.status" -> {
                    listener.onCommandStatus(json)
                }
                type == "error" -> {
                    listener.onError(json.optString("code"), json.optString("message"))
                }
                json.has("event_id") -> {
                    listener.onEventReceived(json)
                }
            }
        } catch (e: Exception) {
            Log.e("JarvisClient", "Error parsing message: $text", e)
        }
    }
}
