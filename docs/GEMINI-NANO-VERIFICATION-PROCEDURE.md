# GEMINI NANO / AICORE MANUAL VERIFICATION PROCEDURE
**Target Devices**: Google Pixel 8 Pro, Google Pixel 9 Series, Samsung Galaxy S24 Series (Android 14+ / API 34+)
**Document Purpose**: Standard operating procedure for verifying real hardware on-device Gemini Nano inference when physical device testing becomes available.

---

## 1. Prerequisites
1. **Physical Device**: Device running Android 14 (API 34) or Android 15 (API 35).
2. **AICore System Update**:
   - Verify AICore is installed:
     ```bash
     adb shell pm list packages | grep aicore
     # Expected: package:com.google.android.aicore
     ```
   - Verify AICore version & system updates:
     - Open device **Settings** $\rightarrow$ **Security & Privacy** $\rightarrow$ **System & updates** $\rightarrow$ **Google Play system update**. Ensure latest update is applied.
3. **Model Download Verification**:
   - In Developer Options, enable AICore persistent service if debugging.
   - Verify model status:
     ```bash
     adb shell dumpsys activity service com.google.android.aicore
     ```
     Ensure `model_status` indicates `DOWNLOADED` / `READY`.

---

## 2. Test Execution Matrix

### Test Case 1: AICore Availability & Capability Detection
- **Step**: Launch JARVIS Companion app on target device.
- **Expected Outcome**:
  - `nanoProvider.supportsGeminiNano()` returns `true`.
  - `nanoProvider.localAIStatus()` transitions from `MODEL_NOT_DOWNLOADED` to `READY` once weights are cached.
  - The UI status chip displays `Nano: READY`.

### Test Case 2: On-Device Local Inference
- **Step**: Enable Airplane Mode (disable Wi-Fi and Cellular data).
- **Prompt**: `"Jarvis, what is the capital of France?"`
- **Expected Outcome**:
  - `MobileAIRouter` detects offline mode with no Core delegation needed.
  - Selects `GeminiNanoProvider` (`PREFER_LOCAL_NANO` / `OFFLINE_FALLBACK_NANO`).
  - Response generated locally within 150–350ms with `isLocal: true`.
  - Notification bar displays autonomous local processing.

### Test Case 3: Unavailable Model / Fallback
- **Step**: On a device without model download or SDK_INT < 34.
- **Expected Outcome**:
  - `supportsGeminiNano()` or `isModelReady()` returns `false`.
  - `MobileAIRouter` skips Nano and attempts `GeminiCloudProvider` or `CoreDelegationProvider`.
  - If offline and Nano is unavailable, returns structured `ALL_PROVIDERS_UNAVAILABLE` error without application crash or unhandled exception.

### Test Case 4: Core Delegation Bypass
- **Step**: Online with Laptop Core connected.
- **Prompt**: `"What files are open in my PC workspace?"`
- **Expected Outcome**:
  - Router detects Windows-specific intent (`on my pc` / `workspace`).
  - Routes to `CoreDelegationProvider` even if Nano is ready locally.
  - Remote Gateway processes query on sovereign Core and returns canonical result.

### Test Case 5: Offline Mission Creation
- **Step**: Airplane Mode enabled.
- **Directive**: `"Remind me to submit my report tomorrow"`
- **Expected Outcome**:
  - Intent parsed locally into `MobileMission`.
  - Dispatched to `AlarmsTimersCapability` (`LOCAL_SCHEDULED`).
  - When connection to laptop Core is restored, mission reconciles automatically with Core MissionStore (`CORE_ACCEPTED`).
