# Phase 10.2.32 — Closure Checkpoint

**Full-Duplex Conversational Arbitration Hardening**

---

## Closure Date
2026-09-22 (IST)

## Status: CLOSED ✅

---

## Implementation Summary

Phase 10.2.32 hardened the JARVIS voice pipeline against four classes of race conditions identified during the Stage 1 architectural audit:

### Fix 1 — Monotonic Turn Generation Tokens (`voice/pipeline.py`)

Added `_turn_generation: int = 0` to `VoicePipeline.__init__`.

- `interrupt()` now increments `_turn_generation` before any state transition.
- `_do_speak()` captures `_speak_turn_gen = self._turn_generation` at entry.
- `_do_streaming_thinking()` captures `_stream_turn_gen = self._turn_generation` at entry.
- `_enter_follow_up_or_idle(expected_turn_gen=...)` rejects calls where the captured generation does not match the current `_turn_generation`, preventing stale playback finally-blocks from clobbering an active `LISTENING` or `TRANSCRIBING` state after barge-in.

### Fix 2 — Monotonic Dwell Timer Generation Tokens (`voice/pipeline.py`)

Added `_dwell_generation: int = 0` to `VoicePipeline.__init__`.

- `_cancel_dwell_timer()` increments `_dwell_generation` immediately (before asyncio cancel) so in-flight workers see staleness without waiting for cancellation propagation.
- `_start_dwell_timer()` increments `_dwell_generation` and captures `my_gen`. The `_dwell_worker(gen)` coroutine validates `self._dwell_generation == gen` both after `asyncio.sleep()` and before state transition, making rapid back-to-back `start → start` or `start → cancel` sequences safe.

### Fix 3 — Continuous Pre-Roll During SPEAKING (`voice/pipeline.py`)

Confirmed `_open_mic_stream._cb` always appends to `_pre_roll` regardless of pipeline state. Verified `interrupt()` does NOT clear `_pre_roll`, ensuring barge-in utterance collection receives the leading ~200 ms of audio via `_collect_utterance`.

### Fix 4 — Atomic Cancellation Integrity (`voice/audio_playback.py`)

`play_stream_chunks()` previously called `self._interrupt_flag.clear()` unconditionally at entry, wiping any interrupt that fired between TTS synthesis completing and playback beginning. The fix: only clear if the flag is not already set. This preserves the interrupt state so the very first chunk-loop iteration exits with `return False`.

---

## Files Modified

| File | Change |
|---|---|
| `voice/pipeline.py` | `_turn_generation`, `_dwell_generation` counters; generation-guarded `_enter_follow_up_or_idle`; generation-token dwell timer; turn-gen captures in `_do_speak` and `_do_streaming_thinking`; `interrupt()` increments turn_gen |
| `voice/audio_playback.py` | Guard `_interrupt_flag.clear()` in `play_stream_chunks()` |
| `tests/test_phase10_2_32_conversational_arbitration.py` | **NEW** — 16-test dedicated acceptance suite |

---

## Frozen Files — Zero Diff

```
git diff --name-only -- \
  ui/jarvis-core.html \
  ui/public/jarvis-core.html \
  ui/public/three.min.js \
  ui/src/scripts/hologram_visualizer.js \
  ui/presence.py \
  voice/stt.py \
  voice/wake_word.py
```

**Result: (empty — no changes)**  ✅

---

## Test Results

### Phase 10.2.32 Dedicated Suite
```
tests/test_phase10_2_32_conversational_arbitration.py — 16 passed ✅
```

| Test | Result |
|---|---|
| A: Stale gen does not clobber LISTENING | PASS |
| A: Stale gen does not clobber TRANSCRIBING | PASS |
| A: Matching gen transitions to IDLE | PASS |
| A: No expected_turn_gen kwarg (backwards compat) | PASS |
| B: interrupt() increments turn_gen (×10) | PASS |
| B: turn_gen never decreases (×20) | PASS |
| C: interrupt() does not clear _pre_roll | PASS |
| C: _pre_roll capped at _PRE_ROLL_CHUNKS | PASS |
| D: Cancelled dwell worker does not transition | PASS |
| D: Only second timer fires after back-to-back starts | PASS |
| E: Cancel increments dwell_generation | PASS |
| E: Multiple cancels monotonically increase | PASS |
| F: Canonical 67 tools invariant | PASS |
| G: Frozen files exist | PASS |
| G: Frozen files zero diff | PASS |
| H: Pre-set interrupt flag preserved in play_stream_chunks | PASS |

### Voice E2E
```
tests/test_phase10_2_24_voice_e2e.py — 10 passed ✅
```

### Full Regression
```
198 passed, 4 skipped, 0 failed ✅
```
_(+16 new Phase 10.2.32 tests vs Phase 10.2.31 baseline of 182 passed)_

### UI Production Build
```
vite v6.4.3 building for production...
✓ 15 modules transformed.
✓ built in 183ms
```
**Result: SUCCESS** ✅

---

## Canonical Invariants

| Invariant | Status |
|---|---|
| `len(canonical_tools()) == 67` | ✅ PASS |
| `CANONICAL_TOOL_NAMES` set == canonical tool names | ✅ PASS |
| Frozen file zero diff (7 files) | ✅ PASS |
| No credentials in test output or artifacts | ✅ CONFIRMED |
| UI production build | ✅ SUCCESS |

---

## Open Issues

None. All Phase 10.2.32 acceptance criteria met.

---

## Ready For

**Phase 10.2.33 Stage 1 — Architectural Audit & Implementation Planning**
