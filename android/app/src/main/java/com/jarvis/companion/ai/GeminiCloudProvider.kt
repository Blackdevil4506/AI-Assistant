package com.jarvis.companion.ai

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit

/**
 * Cloud intelligence provider via Google Gemini REST API.
 * Uses secure credential strategy (supplied through secure token provider, never hard-coded in source).
 */
class GeminiCloudProvider(
    private val apiKeyProvider: () -> String?,
    private val modelName: String = "gemini-1.5-flash"
) : AIProvider {

    override val name: String = "gemini_cloud"
    override val supportedCapabilities: Set<AICapability> = setOf(
        AICapability.TEXT_GENERATION,
        AICapability.STREAMING,
        AICapability.STRUCTURED_JSON
    )

    private val httpClient = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .build()

    override suspend fun isAvailable(): Boolean {
        val key = apiKeyProvider()
        return !key.isNullOrBlank()
    }

    override suspend fun checkHealth(): AIHealthStatus {
        return if (isAvailable()) AIHealthStatus.HEALTHY else AIHealthStatus.DEGRADED
    }

    override suspend fun generateResponse(request: AIRequestPayload): AIResponsePayload {
        val apiKey = apiKeyProvider() ?: throw IllegalStateException("Gemini API key is not configured or available")
        val startTime = System.currentTimeMillis()

        val url = "https://generativelanguage.googleapis.com/v1beta/models/$modelName:generateContent?key=$apiKey"

        val contentsArray = JSONArray().apply {
            put(JSONObject().apply {
                put("role", "user")
                put("parts", JSONArray().apply {
                    put(JSONObject().apply {
                        put("text", request.prompt)
                    })
                })
            })
        }

        val jsonBody = JSONObject().apply {
            put("contents", contentsArray)
            if (request.systemPrompt != null) {
                put("systemInstruction", JSONObject().apply {
                    put("parts", JSONArray().apply {
                        put(JSONObject().put("text", request.systemPrompt))
                    })
                })
            }
            put("generationConfig", JSONObject().apply {
                put("temperature", request.temperature)
                put("maxOutputTokens", request.maxTokens)
            })
        }

        val req = Request.Builder()
            .url(url)
            .post(jsonBody.toString().toRequestBody("application/json".toMediaType()))
            .build()

        val resp = httpClient.newCall(req).execute()
        if (!resp.isSuccessful) {
            val errBody = resp.body?.string() ?: "HTTP ${resp.code}"
            throw IOException("Gemini API request failed: ${resp.code} - $errBody")
        }

        val respText = resp.body?.string() ?: throw IOException("Empty response from Gemini API")
        val parsed = JSONObject(respText)
        val candidates = parsed.optJSONArray("candidates")
        val contentObj = candidates?.optJSONObject(0)?.optJSONObject("content")
        val parts = contentObj?.optJSONArray("parts")
        val outputText = parts?.optJSONObject(0)?.optString("text") ?: ""

        val latency = System.currentTimeMillis() - startTime
        return AIResponsePayload(
            text = outputText,
            providerName = name,
            latencyMs = latency,
            isLocal = false
        )
    }
}
