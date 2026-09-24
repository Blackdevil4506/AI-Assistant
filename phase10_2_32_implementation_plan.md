# Phase 10.2.32 — Stage 1: Architectural Audit & Implementation Plan

## 1. Phase Objective

The objective of **Phase 10.2.32: Full-Duplex Conversational Arbitration, Voice Turn Boundary Hardening & Streaming Synthesis Synchronization** is to elevate JARVIS from raw component reliability into cohesive, robust real-time conversational voice interaction. 

Phase 10.2.31 hardened individual component boundaries (timeouts, cancellations, credential diagnostics, confirmation idempotence, non-destructive health checks, and 67-tool preservation). Phase 10.2.32 specifically targets the **voice turn lifecycle and acoustic arbitration boundaries**:
1. Preventing race conditions and speech audio drops during rapid wake-word and acoustic speech barge-in transitions.
2. Synchronizing streaming synthesis playback states with full-duplex acoustic speech detection.
3. Ensuring voice pipeline state transitions adhere to strict FIFO invariants across `IDLE`, `FOLLOW_UP`, `SPEAKING`, `LISTENING`, and `TRANSCRIBING`.
4. Hardening the transition between active cognitive streaming sessions and offline fallback without orphan tasks or audio clicks.
5. Preserving all canonical invariants, frozen files, zero credential exposure, and the canonical 67-tool suite.

---

## 2. Current Architectural State

The current runtime baseline was audited and established in Phase 10.2.31:
- **Full Regression Suite**: 182 passed, 4 cleanly skipped (real audio hardware & remote LLM provider absent), 0 failed.
- **Dedicated Hardening Suite**: 27 passed, 1 cleanly skipped.
- **Voice E2E Suite (`tests/test_phase10_2_24_voice_e2e.py`)**: 10 passed, 0 failed.
- **UI Production Bundle**: Clean Vite production build (`dist/` generated without error in 1.48s).
- **Tool Invariants**: Exactly 67 registered tools in `all_tools()` and `CANONICAL_TOOL_NAMES`.
- **Frozen File Posture**: 0 diff across all 7 canonical frozen targets (`ui/jarvis-core.html`, `ui/public/jarvis-core.html`, `ui/public/three.min.js`, `ui/src/scripts/hologram_visualizer.js`, `ui/presence.py`, `voice/stt.py`, `voice/wake_word.py`).

---

## 3. Phase 10.2.31 Checkpoint Reconciliation

| Phase 10.2.31 Claim | Actual Code Implementation | Actual Test Verification | Current Status |
| :--- | :--- | :--- | :---: |
| **Credential Precedence & Masking** | `core/agent_config.py` lines 80-141 | `test_01` to `test_04` in `test_phase10_2_31_production_hardening.py` | **PASS** |
| **LLM Reliability & Timeout Bounds** | `agent/llm.py` lines 79-195 | `test_05` to `test_08` in `test_phase10_2_31_production_hardening.py` | **PASS** |
| **AgentCore Terminal-State Guarantee** | `agent/core.py` lines 180-245 | `test_09` to `test_12` in `test_phase10_2_31_production_hardening.py` | **PASS** |
| **Voice Feeder Draining & State Reset** | `voice/pipeline.py` lines 250-292 | `test_14`, `test_15` in `test_phase10_2_31_production_hardening.py` | **PASS** |
| **Confirmation Gate Idempotency** | `agent/dispatcher.py` lines 42-120 | `test_16` to `test_20` in `test_phase10_2_31_production_hardening.py` | **PASS** |
| **System Health Inspection** | `core/capabilities.py` lines 316-410 | `test_21`, `test_22` in `test_phase10_2_31_production_hardening.py` | **PASS** |
| **Clean Live Provider Skip** | `tests/test_phase10_2_31_provider_readiness.py` | Clean skip when credentials absent; 0 fabricated responses | **PASS** |
| **Canonical 67 Tools Preserved** | `agent/tools/registry.py` lines 100-126 | `test_23` in `test_phase10_2_31_production_hardening.py` | **PASS** |
| **Frozen Systems Untouched** | 7 canonical targets verified with `git diff` | `test_24` in `test_phase10_2_31_production_hardening.py` | **PASS** |

---

## 4. Detailed Subsystem Audit

### A. Voice Pipeline & Audio Playback (`voice/pipeline.py`, `voice/audio_playback.py`)
- **Acoustic Barge-in Race Window**: In `voice/pipeline.py` (lines 590–605), when acoustic speech barge-in is triggered while `SPEAKING`, `self.interrupt(t_detect=t_detect)` is called, which transitions `self._ctx.state` from `SPEAKING` to `IDLE` (line 288). Immediately afterward, `_check_speaking_barge_in()` transitions state to `LISTENING` and launches `_do_collect_and_transcribe()`. However, if `_do_streaming_thinking()` or `_do_speak()` is concurrently exiting in its `finally:` block (lines 913-915 or lines 985-987), it checks `if self._ctx.state in (PipelineState.SPEAKING, PipelineState.THINKING): self._enter_follow_up_or_idle()`. If `_ctx.state` was already altered, an unhandled interleaving can cause `_enter_follow_up_or_idle()` to overwrite `LISTENING` with `FOLLOW_UP` or `IDLE`, prematurely killing the active utterance collection!
- **Streaming Playback Cancellation Flag Clearing**: In `voice/audio_playback.py` (`play_stream_chunks`, lines 252-254), `self._interrupt_flag.clear()` is called unconditionally at the start of streaming playback. If an interrupt occurred milliseconds before playback actually began, the flag is cleared, potentially resuming playback of canceled sentence chunks.
- **Feeder Task Cancellation Timing**: In `voice/pipeline.py` lines 855-870, `_feed_sentences_to_pool` checks `pool.is_cancelled` but does not check `self._ctx.state == PipelineState.IDLE`.

### B. AgentCore Streaming & Turn Classification (`agent/core.py`, `reasoning/turn_classifier.py`)
- **Cognitive Stream Cancellation**: In `agent/core.py` lines 496-508, `cancel_active_stream` calls `self._active_cognitive_stream.cancel()`. If the session was already cancelled by a barge-in event, repeated calls should be idempotent.
- **Turn Classifier Modifier Context**: In `reasoning/turn_classifier.py`, modifier detection requires an active plan or a follow-up window. In rapid multi-turn speech, if `ConversationTurnState` timestamp is not strictly updated on stream cancellation, the modifier confidence drops to `NEW_DIRECTIVE`.

### C. Tool Dispatcher & Execution Gate (`agent/dispatcher.py`)
- **Hardening Intact**: Dispatcher correctly generates unique `uuid4` IDs and rejects duplicate and stale resolutions. Eviction sweeper operates cleanly.

### D. Capabilities & System Health (`core/capabilities.py`)
- **Introspection Intact**: Audits 12 subsystems without side effects, non-destructive, and idempotent.

---

## 5. Identified Gaps & Operational Risks

1. **Voice Pipeline State Clobbering on Rapid Interruption (ARCHITECTURAL RISK)**:
   - When user interrupts TTS playback via acoustic speech or wake phrase, `interrupt()` sets state to `IDLE`, the barge-in handler switches state to `LISTENING`, but the concurrently terminating playback loop's post-completion handler can evaluate `_enter_follow_up_or_idle()` and clobber `LISTENING` back to `IDLE` or `FOLLOW_UP`.
   - *Impact*: The user's interruption audio is dropped, and STT is never triggered for the new command.

2. **Dwell Timer Cancellation Inconsistency (MINOR GAP)**:
   - When transitioning directly into `LISTENING` from a barge-in, `_cancel_dwell_timer()` is called, but if a pending `_dwell_task` is in `await asyncio.sleep(self._dwell_s)`, race conditions can emit `pipeline.follow_up_end` after the new turn has already started.
   - *Impact*: UI/HUD receives an out-of-order `follow_up_end` event while the user is actively speaking in `LISTENING`.

3. **Audio Pre-roll Starvation on Immediate Break-in (ARCHITECTURAL RISK)**:
   - During `SPEAKING`, `_emit_spectrum(pcm, source="mic")` runs, but `_pre_roll` chunks are not populated during `SPEAKING` because chunk capture in `_cb` only appends when the pipeline is actively buffering. If speech barge-in triggers, the first syllable of the user's interruption word (e.g. "cancel", "what") risks clipping if pre-roll is empty.
   - *Impact*: Reduced STT transcription accuracy for barge-in phrases.

4. **Speech-Started Debounce Window Alignment (MINOR GAP)**:
   - In `voice/pipeline.py` line 557, `_speech_started_ts` debounce is 120ms, while in `audio_playback.py` first frame callback latency is ~32ms. Misalignment can lead to acoustic echo triggers if the host speaker volume is high.

---

## 6. Why Those Gaps Matter

For a voice assistant like JARVIS, full-duplex conversational flow is the core user experience. If a user interrupts JARVIS while speaking, the interruption MUST reliably stop TTS output and cleanly capture the user's subsequent words. Any race condition where the playback loop's cleanup task clobbers the new `LISTENING` state breaks conversational naturalness and forces the user to repeat wake words.

---

## 7. Proposed Phase 10.2.32 Architecture

```mermaid
flowchart TD
    A[Speaking State / TTS Playback Active] -->|User Speaks / Barge-In| B(Multi-Signal Arbitration)
    B -->|Verified Acoustic Speech / Wake| C[Instant Interrupt: playback.interrupt]
    C --> D[Atomically Lock & Set State: LISTENING]
    D --> E[Cancel Synthesis Worker Pool & Feeder]
    D --> F[Cancel Dwell Timer & Suppress Stale Follow-up Transitions]
    D --> G[Drain Pre-roll + Collect Audio Stream]
    E --> H[Playback Termination Block]
    H -->|Check: State != LISTENING?| I[Revert to Follow-up/Idle]
    H -->|State IS LISTENING: DO NOT CLOBBER| J[Preserve Listening State]
    G --> K[VAD Silence Detected / Utterance Ready]
    K --> L[STT Engine Transcription]
    L --> M[AgentCore / Reasoning Engine]
```

Key Architectural Enhancements:
1. **Protected State Transitions**: Add atomic state guards in `_enter_follow_up_or_idle()` and post-playback completion handlers in `voice/pipeline.py`: if `self._ctx.state` has already transitioned to `LISTENING` or `TRANSCRIBING` due to a barge-in, skip `_enter_follow_up_or_idle()` completely.
2. **Pre-roll Preservation During Playback**: Maintain a sliding pre-roll ring buffer even during `SPEAKING` so that when barge-in fires, the first 200ms of the user's interruption speech are immediately available to `_collect_utterance()`.
3. **Dwell Timer Suppression Token**: Introduce a monotonic sequence ID or cancellation flag to ensure expired dwell timers cannot emit `pipeline.follow_up_end` or alter state if a new turn has superseded them.
4. **Playback Stream Clean Reset**: Ensure `InterruptiblePlayback.play_stream_chunks()` respects cancellation state atomically without clearing active interrupt signals from preceding tasks.

---

## 8. Files Expected to be Modified

1. `voice/pipeline.py`:
   - Harden `_check_speaking_barge_in()`, `interrupt()`, `_enter_follow_up_or_idle()`, and `_do_streaming_thinking()` against state clobbering.
   - Maintain continuous pre-roll capture during `SPEAKING` for seamless barge-in utterance collection.
   - Synchronize dwell timer worker with monotonic turn generation tokens to eliminate out-of-order `follow_up_end` emissions.
2. `voice/audio_playback.py`:
   - Ensure `play_stream_chunks()` and `_play_sync()` do not reset active interrupt flags across concurrent calls.

---

## 9. Files Expected to be Created

1. `tests/test_phase10_2_32_conversational_arbitration.py`:
   - Dedicated Phase 10.2.32 test suite covering:
     - Full-duplex acoustic barge-in without state clobbering.
     - Preservation of `LISTENING` state during concurrent playback teardown.
     - Pre-roll retention and speech continuity across interruption.
     - Dwell timer sequence protection (no out-of-order `follow_up_end`).
     - Rapid alternation between speech synthesis and barge-in.
     - Invariant verification (67 tools, frozen files, zero credential leaks).

---

## 10. Files That Must Remain Frozen

The following 7 canonical files are strictly frozen and MUST NOT be modified:
1. `ui/jarvis-core.html`
2. `ui/public/jarvis-core.html`
3. `ui/public/three.min.js`
4. `ui/src/scripts/hologram_visualizer.js`
5. `ui/presence.py`
6. `voice/stt.py`
7. `voice/wake_word.py`

---

## 11. Security & Privacy Implications

- **Workstation Lock Boundary**: The workstation lock privacy gate in `voice/pipeline.py` (`is_workstation_locked()`) must remain inviolate (no audio recording, no STT, no TTS when screen is locked).
- **Zero Credential Exposure**: Telemetry events (`pipeline.barge_in`, `pipeline.state`, `pipeline.transcript`) must continue to be recursively sanitized.
- **Audio Memory Safety**: PCM audio buffers in pre-roll must be wiped upon utterance collection to prevent memory leaks and residual speech retention.

---

## 12. Failure & Recovery Considerations

- If audio playback device encounters a PortAudio buffer underflow or driver reset during barge-in, `InterruptiblePlayback` must catch the exception, abort the stream, and allow the pipeline to recover cleanly to `IDLE` or `LISTENING`.
- If STT transcription produces an empty result after a barge-in, the pipeline must cleanly transition back to `IDLE` without throwing exceptions or deadlocking.

---

## 13. Test Strategy

1. **Dedicated Phase 10.2.32 Suite**:
   - Create `tests/test_phase10_2_32_conversational_arbitration.py` with mock audio hardware, synthetic speech frames, and concurrent playback/interruption tasks.
2. **Stress Testing**:
   - Execute 50 rapid sequential barge-in cycles with randomized interruption timings to verify zero state desynchronization.
3. **Voice E2E Suite**:
   - Execute `tests/test_phase10_2_24_voice_e2e.py` (10 tests) to ensure baseline voice lifecycle remains 100% passing.
4. **Hardening Suite**:
   - Execute `tests/test_phase10_2_31_production_hardening.py` (27 tests) to verify Phase 10.2.31 hardening holds.
5. **Full Regression Suite**:
   - Execute the entire project test suite (>180 tests) ensuring zero failures.

---

## 14. Regression Strategy

- Run full regression with `py -3.14 -m pytest tests/ -q`.
- Run UI production build with `npm run build` in `ui/`.
- Verify `git diff --name-only` across all 7 frozen files.
- Verify `canonical_tools()` count remains exactly 67.

---

## 15. Acceptance Criteria

1. **Zero State Clobbering**: In 100% of tested barge-in scenarios, `LISTENING` state is never overwritten by a terminating playback task.
2. **Pre-roll Retention**: Barge-in speech collection retains at least 3 pre-roll chunks (~100–200ms) prior to the detection trigger.
3. **Dwell Timer Consistency**: No stale `pipeline.follow_up_end` event is emitted after a new turn or barge-in has started.
4. **Deterministic Sub-50ms Cutoff**: Interruption latency from detection to PortAudio abort remains $<50\text{ms}$.
5. **Canonical 67 Tools**: Tool registry maintains exactly 67 registered tools.
6. **Frozen Files Zero Diff**: Zero modifications to any frozen target.
7. **Zero Regressions**: All existing tests in the full test suite pass cleanly.

---

## 16. Performance & Latency Considerations

- State transition checks must be pure memory/lock comparisons ($<0.01\text{ms}$) with zero disk I/O.
- Audio pre-roll buffer during `SPEAKING` uses fixed-size deque of max 6 frames (~200ms), consuming $<20\text{KB}$ of RAM.
- Interrupt latency remains $<10\text{ms}$ software latency and $<50\text{ms}$ physical output cessation.

---

## 17. Invariant Preservation Strategy

- **Tools Count**: Verify `len(all_tools()) == 67` and `len(canonical_tools()) == 67`.
- **Frozen Integrity**: Enforce pre-commit and test-level git diff checks.
- **Terminal State**: Ensure every error path in `voice/pipeline.py` converges to `IDLE` or `ERROR` with automatic recovery.

---

## 18. Documentation & Update Requirements

- After implementation, generate `phase10_2_32_walkthrough.md` detailing the architectural enhancements, test results, and verified invariants.
- Update `walkthrough.md` with the new capability status.

---

## 19. Explicit Stage 2 Implementation Sequence

Once approved, Phase 10.2.32 Stage 2 will proceed in the following strict order:
1. **Pre-Implementation Verification**: Verify git diff is clean on frozen files and full regression passes.
2. **Implement Voice Pipeline Protected Transitions**: Modify `voice/pipeline.py` to guard `_enter_follow_up_or_idle()` against clobbering `LISTENING` or `TRANSCRIBING`, and protect dwell timer sequence tokens.
3. **Implement Pre-Roll Capture During Speaking**: Enable continuous sliding pre-roll buffering during `SPEAKING` in `voice/pipeline.py` for barge-in audio capture.
4. **Harden Playback Interruption Flag**: Adjust `voice/audio_playback.py` to preserve atomic interrupt state.
5. **Create Dedicated Test Suite**: Write `tests/test_phase10_2_32_conversational_arbitration.py`.
6. **Run Verification**: Execute Phase 10.2.32 suite, Voice E2E suite, Phase 10.2.31 hardening suite, and full regression.
7. **Run UI Build**: Validate `npm run build` in `ui/`.
8. **Run Audit & Invariant Verification**: Verify 67 tools, frozen files, and zero secret leaks.
9. **Checkpoint**: Document results and present for audit.

---

## 20. Explicit Stop Condition

**STAGE 1 COMPLETE — NO CODE HAS BEEN MODIFIED.**

We STOP here and await user approval before proceeding to Stage 2 implementation.
