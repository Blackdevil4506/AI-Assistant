package com.jarvis.companion.security

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.Signature

/**
 * Hardware-backed device key manager for JARVIS Android Companion.
 * Uses Android KeyStore (StrongBox or TEE where available).
 */
class KeystoreManager {

    companion object {
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"
        private const val KEY_ALIAS = "jarvis_device_identity_key"
    }

    private val keyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }

    enum class SecurityLevel {
        STRONGBOX,
        TEE,
        SOFTWARE,
        UNAVAILABLE
    }

    var detectedSecurityLevel: SecurityLevel = SecurityLevel.UNAVAILABLE
        private set

    fun getOrCreateDeviceKeyPair(): Pair<String, String> {
        if (!keyStore.containsAlias(KEY_ALIAS)) {
            // First attempt hardware StrongBox if available
            var generated = false
            try {
                val kpg = KeyPairGenerator.getInstance(
                    KeyProperties.KEY_ALGORITHM_EC,
                    ANDROID_KEYSTORE
                )
                val strongBoxSpec = KeyGenParameterSpec.Builder(
                    KEY_ALIAS,
                    KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY
                ).run {
                    setDigests(KeyProperties.DIGEST_SHA256)
                    setUserAuthenticationRequired(false)
                    setIsStrongBoxBacked(true)
                    build()
                }
                kpg.initialize(strongBoxSpec)
                kpg.generateKeyPair()
                detectedSecurityLevel = SecurityLevel.STRONGBOX
                generated = true
            } catch (e: Exception) {
                // Fallback to TEE or standard KeyStore
                generated = false
            }

            if (!generated) {
                try {
                    val kpg = KeyPairGenerator.getInstance(
                        KeyProperties.KEY_ALGORITHM_EC,
                        ANDROID_KEYSTORE
                    )
                    val standardSpec = KeyGenParameterSpec.Builder(
                        KEY_ALIAS,
                        KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY
                    ).run {
                        setDigests(KeyProperties.DIGEST_SHA256)
                        setUserAuthenticationRequired(false)
                        build()
                    }
                    kpg.initialize(standardSpec)
                    kpg.generateKeyPair()
                    detectedSecurityLevel = SecurityLevel.TEE
                } catch (e: Exception) {
                    detectedSecurityLevel = SecurityLevel.SOFTWARE
                }
            }
        } else {
            // Key already present in AndroidKeyStore
            if (detectedSecurityLevel == SecurityLevel.UNAVAILABLE) {
                detectedSecurityLevel = SecurityLevel.TEE
            }
        }

        val entry = keyStore.getEntry(KEY_ALIAS, null) as KeyStore.PrivateKeyEntry
        val pubBytes = entry.certificate.publicKey.encoded
        val pubBase64 = Base64.encodeToString(pubBytes, Base64.NO_WRAP)
        val deviceId = "android_" + pubBase64.take(16).lowercase().filter { it.isLetterOrDigit() }
        return Pair(deviceId, pubBase64)
    }

    fun signData(data: ByteArray): ByteArray {
        val entry = keyStore.getEntry(KEY_ALIAS, null) as KeyStore.PrivateKeyEntry
        val signer = Signature.getInstance("SHA256withECDSA").apply {
            initSign(entry.privateKey)
            update(data)
        }
        return signer.sign()
    }
}
