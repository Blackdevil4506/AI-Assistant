# Phase 10.2.33 Implementation Plan — Conversational Turn & Audio Lifecycle Hardening

## 1. Phase Metadata
- **Phase Number**: Phase 10.2.33
- **Phase Name**: Conversational Turn & Audio Lifecycle Hardening
- **Target Subsystem**: Voice Pipeline & Audio Playback Subsystems (`voice/pipeline.py`, `voice/audio_playback.py`, `tests/test_phase10_2_33_turn_lifecycle.py`)
- **Authoritative Baseline**: Phase 10.2.32 Closure Checkpoint (`phase10_2_32_closure_checkpoint.md` — CLOSED, 26 voice tests passing, 198 full regression tests passing, 67 canonical tools, zero diff on frozen files)
- **Current Stage**: Stage 1 (Architectural Audit & Implementation Planning)
- **Constraint Level**: Strict — Stage 1 planning only. No source code modifications, no test edits, no frozen system edits.

---

## 2. Executive Summary
During the comprehensive architectural audit following Phase 10.2.32, a critical gap in asynchronous conversational turn management was identified:
1. **Unmanaged In-Flight Collection/Transcription Tasks**: In `voice/pipeline.py`, barge-in and conversational transitions spawn fire-and-forget tasks (`asyncio.create_task(self._do_collect_and_transcribe())`) without storing a task handle (`self._active_collect_task`). When an interruption or new wake word occurs during active collection or transcription, the previous task continues running in the background, consuming frames from `_chunk_q` and potentially invoking `_do_transcription()` concurrently.
2. **Missing Generation Guarding on Speech-to-Text Results**: Neither `_do_transcription` nor `_do_collect_and_transcribe` captures or verifies `_turn_generation`. If a delayed transcription completes after a newer turn has already transitioned to `LISTENING` or `THINKING`, it emits a stale transcript and triggers `_do_thinking()`, clobbering the active turn.
3. **Interrupt Flag Clobbering in Unary Playback**: In `voice/audio_playback.py`, `play_audio_bytes()` unconditionally executes `self._interrupt_flag.clear()` at the start of playback. If an interruption occurs immediately after TTS synthesis completes but milliseconds before `play_audio_bytes()` is called, the interrupt signal is wiped and playback plays out regardless.

Phase 10.2.33 hardens conversational turn integrity, lifecycle tracking, and interrupt synchronization across the voice pipeline.

---

## 3. Authoritative Baseline Verification
- **Baseline Checkpoint**: `phase10_2_32_closure_checkpoint.md` verified CLOSED.
- **Dedicated Baseline Test Suite**:
  - `tests/test_phase10_2_32_conversational_arbitration.py`: 16 passed
  - `tests/test_phase10_2_24_voice_e2e.py`: 10 passed
- **Full Regression**: 198 passed, 4 skipped, 0 failed.
- **Canonical Tool Count**: Exactly 67 registered and canonical tools.
- **Frozen File Baseline**:
  - `ui/jarvis-core.html`: UNTOUCHED
  - `ui/public/jarvis-core.html`: UNTOUCHED
  - `ui/public/three.min.js`: UNTOUCHED
  - `ui/src/scripts/hologram_visualizer.js`: UNTOUCHED
  - `ui/presence.py`: UNTOUCHED
  - `voice/stt.py`: UNTOUCHED
  - `voice/wake_word.py`: UNTOUCHED

---

## 4. Problem Statement & Architectural Audit
### 4.1 Unmanaged Active Collection Task Lifecycle
In `voice/pipeline.py`:
- In `_check_speaking_barge_in` (line 625) and follow-up speech detection (line 536), tasks are spawned via `asyncio.create_task(self._do_collect_and_transcribe())`.
- In `interrupt()` and `stop()`, while `_active_task` (the thinking/TTS task) is cancelled, any running collection task remains active.
- **Risk**: A user who barges in and then immediately interrupts (or triggers another wake word) leaves a "zombie" collection task draining microphone chunks from `_chunk_q`, leading to framing corruption and split utterances.

### 4.2 Turn Generation Desynchronization
In `voice/pipeline.py`:
- `_turn_generation` was introduced to arbitrate LLM thinking and TTS streaming, but `_do_transcription` and `_do_collect_and_transcribe` do not bind or check `_turn_generation`.
- **Risk**: Slow cloud STT responses can arrive after a user has cancelled or restarted a turn, triggering a spurious `pipeline.transcript` event and unexpected response generation.

### 4.3 Unary Audio Playback Flag Race
In `voice/audio_playback.py`:
- `play_stream_chunks` properly inspects `self._interrupt_flag.is_set()` before clearing.
- `play_audio_bytes` unconditionally clears `self._interrupt_flag.clear()`, discarding pre-existing interrupt requests that arrived during the synthesis phase.
- **Risk**: Interrupted utterances still start playing back if the interrupt arrived between TTS synthesis return and `play_audio_bytes` entry.

---

## 5. Objectives & Success Criteria
1. **Explicit Collection Task Tracking**: Track `self._active_collect_task` in `VoicePipeline`; properly cancel and await or suppress it upon `interrupt()`, `stop()`, or new turn initialization.
2. **Turn Generation Validation in Collection & STT**: Capture the active `turn_gen = self._turn_generation` at the start of collection/transcription; discard results if `self._turn_generation != turn_gen` upon transcription completion.
3. **Interrupt Pre-Check in Unary Playback**: Check `if self._interrupt_flag.is_set(): return` before clearing in `play_audio_bytes()` in `voice/audio_playback.py`.
4. **Comprehensive Test Suite**: Create `tests/test_phase10_2_33_turn_lifecycle.py` covering:
   - Collection task cancellation during barge-in.
   - Stale STT result discard across turn generation increments.
   - Pre-interrupt preservation in `play_audio_bytes()`.
   - Clean shutdown without orphaned tasks.
5. **Zero Invariant Violations**: 100% compliance with frozen files, 67 canonical tools, and full test suite passing.

---

## 6. Proposed Scope of Changes (Stage 2)
### Component: Voice Pipeline (`voice/pipeline.py`)
- Add `self._active_collect_task: Optional[asyncio.Task] = None` in `VoicePipeline.__init__`.
- In `interrupt()`: Cancel `self._active_collect_task` if running, in addition to `self._active_task`.
- In `_do_collect_and_transcribe()`:
  - Store current task handle in `self._active_collect_task`.
  - Capture current `turn_gen = self._turn_generation`.
  - Check `if self._turn_generation != turn_gen: return` before emitting transcript or calling `_do_thinking()`.
  - Ensure `self._active_collect_task` is cleaned up in a `finally` block.

### Component: Audio Playback (`voice/audio_playback.py`)
- In `play_audio_bytes(self, audio_data: bytes)`:
  - If `self._interrupt_flag.is_set()`, do not play audio; return immediately or reset safely.
  - Consistent behavior with `play_stream_chunks()`.

### Component: Dedicated Verification Tests (`tests/test_phase10_2_33_turn_lifecycle.py`)
- Test active collection task cancellation on interrupt.
- Test turn generation mismatch rejection for late transcription.
- Test unary audio playback respecting pre-set interrupt flag.
- Test rapid back-to-back barge-in transitions without task leaks.

---

## 7. Verification Plan
### Automated Tests
1. Run new suite:
   ```bash
   pytest tests/test_phase10_2_33_turn_lifecycle.py -v
   ```
2. Run combined voice arbitration and lifecycle tests:
   ```bash
   pytest tests/test_phase10_2_33_turn_lifecycle.py tests/test_phase10_2_32_conversational_arbitration.py tests/test_phase10_2_24_voice_e2e.py -v
   ```
3. Run full regression test suite:
   ```bash
   pytest tests/ -k "not test_open_application_real"
   ```
4. Canonical tool check:
   Verify `canonical_tools()` and `all_tools()` count = 67.
5. Frozen files check:
   Verify `git diff --name-only` produces zero changes for the 7 frozen files.

---

## 8. Rollback & Contingency Plan
If any regressions occur during Stage 2:
- Revert modifications to `voice/pipeline.py` and `voice/audio_playback.py`.
- Delete `tests/test_phase10_2_33_turn_lifecycle.py`.
- Re-verify Phase 10.2.32 baseline tests pass completely.

---

## 9. Stage 1 Sign-Off Declaration
Phase 10.2.33 Stage 1 is complete. No source code modifications or test changes were performed. The implementation plan has been established and is awaiting explicit user approval to proceed to Stage 2.
