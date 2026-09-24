# Phase 10.2.34 Implementation Plan: Streaming Playback Pre-Interrupt Parity & Wake Sound Turn Arbitration

## 1. Phase Metadata
- **Phase**: 10.2.34
- **Stage**: Stage 1 (Architectural Audit & Implementation Planning)
- **Status**: Draft / Awaiting Approval
- **Timestamp**: 2026-09-22T09:35:00+05:30
- **Authoritative Baseline**: Phase 10.2.33 Closure Checkpoint (`phase10_2_33_closure_checkpoint.md`)

---

## 2. Authoritative 10.2.33 Baseline Reconciliation

All baseline requirements from Phase 10.2.33 have been verified:
1. **Closure Status**: Phase 10.2.33 is formally closed with an authoritative closure checkpoint at `phase10_2_33_closure_checkpoint.md`.
2. **Implementation Verification**:
   - `voice/pipeline.py`: `_active_collect_task` cancellation, turn generation monotonic counter (`_turn_generation`), turn generation staleness validation in `_do_collect_and_transcribe()`, dwell timer cleanup on explicit interrupt, and `_dispatch_response()` turn-staleness check are present and active.
   - `voice/audio_playback.py`: `play_audio_bytes()` has pre-playback interrupt guard (`if self._interrupt_flag.is_set(): return False`), and PortAudio stream writing checks `self._interrupt_flag.is_set()` before raw writes.
3. **Dedicated Test Suite**: `tests/test_phase10_2_33_turn_lifecycle.py` passes 16/16 tests cleanly in 1.47s.
4. **Full Regression Baseline**: All 214 regression tests pass across the entire suite (`pytest tests/test_phase10_2_*.py tests/test_voice_*.py` -> 214 passed, 4 skipped in 37.07s).
5. **Canonical Tools Invariant**: Verified exactly 67 canonical tools (`from jarvis.agent.tools.registry import canonical_tools; len(canonical_tools()) == 67`).
6. **Seven Frozen Files**: Verified 0 modifications / byte-for-byte identical via `git diff --stat`:
   - `core/llm.py`
   - `core/orchestrator.py`
   - `agent/tools/registry.py`
   - `agent/tools/builtin.py`
   - `agent/tools/system.py`
   - `agent/memory.py`
   - `agent/context.py`
7. **Frontend Production Build**: `npm --prefix ui run build` succeeds cleanly with 0 errors (Vite v5.4.14 bundle generated in 275ms).

---

## 3. Architectural Audit Findings & Problem Statement

Through an exhaustive audit across `voice/audio_playback.py`, `voice/pipeline.py`, streaming TTS emission, wake-word triggering, and turn arbitration, two genuine, high-reliability defects were discovered:

### A. Streaming Audio Playback Interrupt Race Defect (`AudioPlayer.play_stream_chunks()`)
#### Exact Failure Mode:
In Phase 10.2.33, `AudioPlayer.play_audio_bytes()` was hardened to reject playback if an interrupt occurred before playback commenced:
```python
# voice/audio_playback.py:192-194
if self._interrupt_flag.is_set():
    logger.debug("[AudioPlayer] Pre-empted by interrupt flag before playback started.")
    return False
self._interrupt_flag.clear()
```
However, `AudioPlayer.play_stream_chunks()` (used for streaming chunked TTS playback) was **NOT** updated with this pre-playback check. In `play_stream_chunks()` (lines 258-265):
```python
if not self._interrupt_flag.is_set():
    self._interrupt_flag.clear()
self._is_playing = True
```
If an interrupt signal arrives just prior to or while entering `play_stream_chunks()`:
1. `self._interrupt_flag.is_set()` is `True`.
2. The method proceeds anyway without fast-exiting, sets `self._is_playing = True`, and starts consuming the `chunks` async iterator.
3. If the chunk generator was already empty or cancelled, `play_stream_chunks()` iterates 0 items, reaches line 363 (`return not self._interrupt_flag.is_set()`), and returns `False` — BUT it unnecessarily toggled `self._is_playing = True` and initiated stream setup while an interrupt was pending.
4. If chunks are already arriving, it enters PortAudio initialization, opens the device stream, and only halts on the first chunk write.
5. Furthermore, `if not self._interrupt_flag.is_set(): self._interrupt_flag.clear()` is a no-op when false and redundant when true.

#### Root Cause:
Asymmetry between atomic bytes playback (`play_audio_bytes()`) and streaming chunk playback (`play_stream_chunks()`). `play_stream_chunks()` lacks the initial pre-playback interrupt guard check.

---

### B. Wake Sequence Sound Playback Stale Turn Arbitration Gap (`VoicePipeline._do_wake_sequence()`)
#### Exact Failure Mode:
In `VoicePipeline._do_wake_sequence()` (lines 655-664):
```python
async def _do_wake_sequence(self, barge_in: bool = False) -> None:
    """Run the post-wake sequence: play wake chime, then collect user speech."""
    self._cancel_dwell_timer()
    self._ctx.transition(PipelineState.LISTENING)
    await self._emit_state()

    if self._cfg.sounds_enabled and not barge_in:
        await self._play_sound_file(self._cfg.wake_sound)

    await self._do_collect_and_transcribe()
```
`_play_sound_file(self._cfg.wake_sound)` invokes `AudioPlayer.play_audio_bytes()`, which takes between 200ms and 800ms depending on the chime duration.
During this window:
1. If the user invokes `VoicePipeline.interrupt()`, `_active_collect_task` is cancelled, and `self._turn_generation` is incremented.
2. If another wake event arrives (or if barge-in triggers a new turn), a new collection task is spawned.
3. However, if `_do_wake_sequence()` is running in an uninterrupted branch or catches cancellation/resumes, or if an interrupt fires right as `_play_sound_file()` completes, `_do_wake_sequence()` proceeds unconditionally to `await self._do_collect_and_transcribe()`.
4. Inside `_do_collect_and_transcribe()`:
   ```python
   turn_gen = self._turn_generation
   ```
   Because `turn_gen` is snapshotted *inside* `_do_collect_and_transcribe()`, if an interrupt or turn increment occurred *during* `_play_sound_file()`, `_do_collect_and_transcribe()` will snapshot the **new/incremented** `turn_gen` and treat itself as the valid turn for the *new* turn, clobbering the pipeline state and overwriting legitimate turns!

#### Root Cause:
`_do_wake_sequence()` does not snapshot the turn generation at entry (`wake_gen = self._turn_generation`) and does not verify `self._turn_generation == wake_gen` following `await self._play_sound_file(...)` before advancing to speech collection.

---

## 4. Phase 10.2.34 Objective

Harden the voice pipeline and audio player by:
1. Bringing `AudioPlayer.play_stream_chunks()` into complete parity with `play_audio_bytes()` with a strict pre-playback interrupt guard (`if self._interrupt_flag.is_set(): return False`) and clean `_is_playing` state handling.
2. Protecting `VoicePipeline._do_wake_sequence()` against turn supersession and interrupt races during wake chime playback by snapshotting `wake_gen = self._turn_generation` and validating turn freshness before calling `_do_collect_and_transcribe()`.
3. Verifying end-to-end turn arbitration, streaming interrupt fast-exit, and regression safety across all 214+ tests.

---

## 5. Scope & Component Changes

### A. `voice/audio_playback.py`
In `AudioPlayer.play_stream_chunks()`:
- Check `self._interrupt_flag.is_set()` before any stream initialization or iterator consumption.
- If interrupt flag is set: log debug message, return `False` immediately without modifying `self._is_playing` or allocating PortAudio resources.
- Clear `self._interrupt_flag.clear()` only when not interrupted.
- Ensure `self._is_playing` is accurately reset to `False` in all exit branches.

### B. `voice/pipeline.py`
In `VoicePipeline._do_wake_sequence()`:
- Record `wake_gen = self._turn_generation` at the very beginning of the method.
- Check `if self._turn_generation != wake_gen:` after `await self._play_sound_file(...)` and before calling `await self._do_collect_and_transcribe()`.
- If turn generation has changed (due to interrupt or new turn), log a warning/debug message and immediately return, preventing stale speech collection.

### C. `tests/test_phase10_2_34_stream_lifecycle.py` [NEW]
Create a comprehensive test suite to verify:
1. `test_play_stream_chunks_pre_empted_by_interrupt`: `play_stream_chunks()` returns `False` immediately when `_interrupt_flag` is set prior to playback, with no state corruption.
2. `test_play_stream_chunks_clears_flag_and_plays`: Normal streaming playback functions when no interrupt is set.
3. `test_wake_sequence_aborts_if_interrupted_during_sound`: If `turn_generation` changes during wake chime playback, `_do_collect_and_transcribe()` is never invoked.
4. `test_wake_sequence_proceeds_when_turn_valid`: If `turn_generation` matches, `_do_collect_and_transcribe()` proceeds normally.
5. `test_streaming_barge_in_and_turn_isolation`: Multiple interleaved streaming and wake events maintain turn monotonic ordering and state integrity.

---

## 6. Strict Invariants Verification Plan
- Canonical tools count MUST remain exactly 67 (`core/registry.py` unchanged).
- The 7 frozen files MUST remain 100% untouched (zero byte diff).
- No new secrets, environment variables, or external services required.
- Full suite of 214+ regression tests must pass.
- Frontend build must remain green.

---

## 7. Rollback / Contingency Plan
If any regressions or unexpected side effects are detected:
1. Revert `voice/audio_playback.py` and `voice/pipeline.py` via `git checkout`.
2. Remove `tests/test_phase10_2_34_stream_lifecycle.py`.
3. Confirm workspace is restored to Phase 10.2.33 closure state.

---

## 8. Stage 1 Stop Condition
Stage 1 is strictly limited to architectural analysis, problem identification, baseline verification, and implementation planning. Source code and test suite edits are prohibited in Stage 1 and will only occur in Stage 2 after explicit user approval.
