package com.jarvis.companion.assistant

import android.app.role.RoleManager
import android.content.ComponentName
import android.content.Context
import android.os.Build
import android.provider.Settings
import android.util.Log

/**
 * Helper to inspect Android system Assistant role and user selection state.
 */
object AssistantRoleHelper {

    private const val TAG = "AssistantRoleHelper"

    /**
     * Checks if JARVIS is currently selected as the active system assistant.
     */
    fun isJarvisSelectedAssistant(context: Context): Boolean {
        // 1. On Android 10+ (API 29+), check RoleManager if ASSISTANT role exists
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val roleManager = context.getSystemService(Context.ROLE_SERVICE) as? RoleManager
            if (roleManager != null && roleManager.isRoleAvailable(RoleManager.ROLE_ASSISTANT)) {
                val isRoleHeld = roleManager.isRoleHeld(RoleManager.ROLE_ASSISTANT)
                Log.d(TAG, "RoleManager.isRoleHeld(ROLE_ASSISTANT): $isRoleHeld")
                if (isRoleHeld) return true
            }
        }

        // 2. Check Settings.Secure.VOICE_INTERACTION_SERVICE
        val currentAssistant = Settings.Secure.getString(
            context.contentResolver,
            "voice_interaction_service"
        ) ?: ""

        val myServiceComponent = ComponentName(context, JarvisVoiceInteractionService::class.java).flattenToString()
        val isServiceMatched = currentAssistant.isNotBlank() && currentAssistant.contains(context.packageName)

        Log.d(TAG, "Current assistant setting: '$currentAssistant', expected pkg: '${context.packageName}'")
        return isServiceMatched
    }

    /**
     * Checks whether the device hardware/platform supports assistant role selection.
     */
    fun isAssistantRoleSupported(context: Context): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            val roleManager = context.getSystemService(Context.ROLE_SERVICE) as? RoleManager
            roleManager?.isRoleAvailable(RoleManager.ROLE_ASSISTANT) ?: true
        } else {
            true
        }
    }
}
