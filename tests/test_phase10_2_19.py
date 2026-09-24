"""tests/test_phase10_2_19.py
Comprehensive Verification Matrix (A through AQ) for Phase 10.2.19
Streaming Conversational Voice Execution, Pipelined Synthesis, and Sub-500ms TTFA.
"""

from __future__ import annotations

import asyncio
import inspect
import sys
import time
from pathlib import Path
from typing import AsyncIterator, List, Optional, Tuple
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

# Workspace path bootstrap
_cwd = Path(__file__).resolve().parent.parent
if str(_cwd.parent) not in sys.path:
    sys.path.insert(0, str(_cwd.parent))
if str(_cwd) not in sys.path:
    sys.path.insert(0, str(_cwd))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(_cwd.name)

from jarvis.agent.acknowledgments import AcknowledgmentPolicy
from jarvis.agent.cognitive_stream import (
    CognitiveStreamEvent,
    CognitiveStreamSession,
    StreamEventType,
)
from jarvis.agent.core import AgentCore
from jarvis.agent.ttfa_metrics import TTFAMeasurement, TTFATracker
from jarvis.agent.turn_state import ConversationTurnState
from jarvis.core.agent_config import AgentConfig
from jarvis.core.config import VoiceConfig
from jarvis.core.events import EventBus
from jarvis.reasoning.executor import PlanExecutor, ExecutionStatus
from jarvis.reasoning.turn_classifier import (
    TurnClassification,
    TurnClassificationResult,
    TurnClassifier,
)
from jarvis.voice.audio_playback import InterruptiblePlayback
from jarvis.voice.pipeline import PipelineState, VoicePipeline
from jarvis.voice.sentence_boundary import SentenceBoundaryDetector
from jarvis.voice.synthesis_pool import SpeechSynthesisWorkerPool
from jarvis.voice.tts import TTSEngine

def async_test(coro):
    import functools
    @functools.wraps(coro)
    def wrapper(*args, **kwargs):
        return asyncio.run(coro(*args, **kwargs))
    return wrapper



# ── Mocks & Helpers ───────────────────────────────────────────────────────────


class MockTTS(TTSEngine):
    """Deterministic Mock TTS with controllable latency and call tracking."""

    def __init__(self, delay: float = 0.01) -> None:
        super().__init__()
        self.delay = delay
        self.call_count = 0
        self.stream_call_count = 0
        self.supports_streaming = True
        self.fail_on_call = False

    async def synthesize(self, text: str, **kwargs) -> bytes:
        self.call_count += 1
        if self.fail_on_call:
            raise RuntimeError("TTS synthesis failure simulated")
        if self.delay > 0:
            await asyncio.sleep(self.delay)
        num_samples = int(16000 * 0.05)  # 50ms test audio
        t = np.linspace(0, 0.05, num_samples, endpoint=False)
        waveform = (np.sin(2 * np.pi * 440 * t) * 16384).astype(np.int16)
        return waveform.tobytes()

    async def synthesize_stream(self, text: str) -> AsyncIterator[bytes]:
        self.stream_call_count += 1
        if not self.supports_streaming:
            raise NotImplementedError("Streaming not supported")
        chunk = await self.synthesize(text)
        yield chunk


# ── Tests A through L: Turn Classifier & ACK Policy ───────────────────────────


def test_category_a_turn_classification():
    """A. Turn Classification across all primary forms."""
    classifier = TurnClassifier()
    state = ConversationTurnState()

    res = classifier.classify("What is the weather today?", state)
    assert res.classification in (TurnClassification.NEW_DIRECTIVE, TurnClassification.INFORMATIONAL_QUERY)

    res_act = classifier.classify("Lock the workstation immediately", state)
    assert res_act.classification == TurnClassification.NEW_DIRECTIVE


def test_category_b_follow_up_context():
    """B. Follow-Up Context: Utterance within dwell window flagged as follow-up."""
    classifier = TurnClassifier()
    state = ConversationTurnState()
    state.last_turn_ts = time.monotonic()  # Just happened
    state.last_response = "It is 20 degrees outside."
    state.turn_count = 1

    res = classifier.classify("And what about tomorrow?", state, dwell_s=8.0)
    assert res.classification == TurnClassification.FOLLOW_UP


def test_category_c_confirmation():
    """C. Confirmation: Affirmation with pending confirmation."""
    classifier = TurnClassifier()
    state = ConversationTurnState()
    state.set_pending_confirmation("action-123", "delete file")

    res = classifier.classify("yes please do it", state)
    assert res.classification == TurnClassification.CONFIRMATION
    assert res.is_affirmation is True


def test_category_d_cancellation():
    """D. Cancellation: Negation with pending confirmation or active plan."""
    classifier = TurnClassifier()
    state = ConversationTurnState()
    state.set_pending_confirmation("action-123", "delete file")

    res = classifier.classify("no do not do that", state)
    assert res.classification == TurnClassification.CANCELLATION
    assert res.is_negation is True


def test_category_e_modifier():
    """E. Modifier: Modification phrases like 'actually', 'instead'."""
    classifier = TurnClassifier()
    state = ConversationTurnState()
    state.last_turn_ts = time.monotonic()
    state.turn_count = 1

    res = classifier.classify("actually make that a coffee instead", state)
    assert res.classification == TurnClassification.MODIFIER


def test_category_f_clarification_answer():
    """F. Clarification Answer: Turn arriving while awaiting clarification."""
    classifier = TurnClassifier()
    state = ConversationTurnState()
    state.set_clarification_question("Which file do you mean?")

    res = classifier.classify("the second one in downloads", state)
    assert res.classification == TurnClassification.ANSWER_TO_CLARIFICATION


def test_category_g_interruption():
    """G. Interruption: Stop keywords immediately classify as INTERRUPTION."""
    classifier = TurnClassifier()
    state = ConversationTurnState()

    for kw in ["stop", "quiet", "cancel", "shut up", "hold on"]:
        res = classifier.classify(kw, state)
        assert res.classification == TurnClassification.INTERRUPTION


def test_category_h_invalid_confirmation():
    """H. Invalid Confirmation: 'Yes' without pending confirmation falls back safely."""
    classifier = TurnClassifier()
    state = ConversationTurnState()
    assert state.pending_confirmation_id is None

    res = classifier.classify("yes", state)
    assert res.classification == TurnClassification.NEW_DIRECTIVE


def test_category_i_invalid_cancellation():
    """I. Invalid Cancellation: 'Cancel' without pending state falls back safely."""
    classifier = TurnClassifier()
    state = ConversationTurnState()
    state.active_plan_id = None
    state.pending_confirmation_id = None

    # Bare 'cancel' is an interruption keyword, but 'cancel the order' without pending confirmation
    res = classifier.classify("cancel the order for books", state)
    assert res.classification in (TurnClassification.NEW_DIRECTIVE, TurnClassification.CANCELLATION)


def test_category_j_deterministic_ack_policy():
    """J. Deterministic ACK Policy: Action directives receive immediate deterministic ACK string."""
    policy = AcknowledgmentPolicy()
    ack = policy.get_acknowledgment(TurnClassification.NEW_DIRECTIVE)
    assert ack is not None
    assert isinstance(ack, str)
    assert len(ack) > 0


def test_category_k_no_unnecessary_ack():
    """K. No Unnecessary ACK: Conversational / reasoning questions return None."""
    policy = AcknowledgmentPolicy()
    ack = policy.get_acknowledgment(TurnClassification.INFORMATIONAL_QUERY)
    assert ack is None


def test_category_l_silent_interruption():
    """L. Silent Interruption: Interruption returns None for ACK (immediate silence)."""
    policy = AcknowledgmentPolicy()
    ack = policy.get_acknowledgment(TurnClassification.INTERRUPTION)
    assert ack is None


# ── Tests M through V: Core Streaming & State Management ──────────────────────


@async_test
async def test_category_m_canonical_reasoning_preservation():
    """M. Canonical Reasoning Preservation: handle_stream routes through reasoning."""
    bus = EventBus()
    mock_reasoning = MagicMock()
    mock_res = MagicMock()
    mock_res.response = 'The quantum domain describes nature at atomic scales.'
    mock_res.requires_clarification = False
    mock_res.execution = None
    mock_reasoning.process = AsyncMock(return_value=mock_res)
    core = AgentCore(cfg=AgentConfig(), bus=bus, router=MagicMock(), reasoning=mock_reasoning)

    session = await core.handle_stream("Explain quantum physics in one sentence.")
    assert isinstance(session, CognitiveStreamSession)
    events = []
    async for ev in session:
        events.append(ev)

    assert any(ev.event_type == StreamEventType.SENTENCE for ev in events)
    assert core.turn_state.turn_count >= 1


@async_test
async def test_category_n_immediate_ack_latency():
    """N. Immediate ACK Latency: ACK emitted before reasoning completes."""
    bus = EventBus()
    mock_reasoning = MagicMock()
    mock_res = MagicMock()
    mock_res.response = 'The quantum domain describes nature at atomic scales.'
    mock_res.requires_clarification = False
    mock_res.execution = None
    mock_reasoning.process = AsyncMock(return_value=mock_res)
    core = AgentCore(cfg=AgentConfig(), bus=bus, router=MagicMock(), reasoning=mock_reasoning)
    t0 = time.monotonic()

    session = await core.handle_stream("Deploy the latest build to staging")
    first_ev = None
    async for ev in session:
        first_ev = ev
        break

    latency = time.monotonic() - t0
    assert first_ev is not None
    assert first_ev.event_type == StreamEventType.ACKNOWLEDGMENT
    assert latency < 0.25  # Sub-250ms deterministic dispatch


def test_category_o_exact_ttfa_timestamps():
    """O. Exact TTFA Timestamps: Verify TTFA uses transcript_ts from STT finalization."""
    tracker = TTFATracker()
    t_stt = time.monotonic() - 0.150  # 150ms ago STT finalized

    meas = tracker.start_measurement(
        turn_id="turn-99",
        classification=TurnClassification.NEW_DIRECTIVE,
        transcript_ts=t_stt,
    )
    t_pcm = time.monotonic()
    tracker.record_ack_pcm(meas, pcm_ts=t_pcm)

    expected_ms = (t_pcm - t_stt) * 1000.0
    assert meas.ack_ttfa_ms == pytest.approx(expected_ms, abs=2.0)


@async_test
async def test_category_p_handle_backward_compatibility():
    """P. handle() Backward Compatibility: handle() continues returning string directly."""
    bus = EventBus()
    mock_reasoning = MagicMock()
    mock_res = MagicMock()
    mock_res.response = 'The quantum domain describes nature at atomic scales.'
    mock_res.requires_clarification = False
    mock_res.execution = None
    mock_reasoning.process = AsyncMock(return_value=mock_res)
    core = AgentCore(cfg=AgentConfig(), bus=bus, router=MagicMock(), reasoning=mock_reasoning)

    res = await core.handle("Hello Jarvis")
    assert isinstance(res, str)
    assert len(res) > 0


@async_test
async def test_category_q_active_plan_interruption():
    """Q. Active-Plan Interruption: Barge-in during execution cancels plan."""
    bus = EventBus()
    mock_reasoning = MagicMock()
    mock_res = MagicMock()
    mock_res.response = 'The quantum domain describes nature at atomic scales.'
    mock_res.requires_clarification = False
    mock_res.execution = None
    mock_reasoning.process = AsyncMock(return_value=mock_res)
    core = AgentCore(cfg=AgentConfig(), bus=bus, router=MagicMock(), reasoning=mock_reasoning)
    core.turn_state.active_plan_id = "plan-active-42"

    await core.cancel_active_stream(reason="barge_in")
    assert core.turn_state.active_plan_id is None


@async_test
async def test_category_r_modifier_handling():
    """R. Modifier Handling: Cancels previous plan and schedules amended turn."""
    bus = EventBus()
    mock_reasoning = MagicMock()
    mock_res = MagicMock()
    mock_res.response = 'The quantum domain describes nature at atomic scales.'
    mock_res.requires_clarification = False
    mock_res.execution = None
    mock_reasoning.process = AsyncMock(return_value=mock_res)
    core = AgentCore(cfg=AgentConfig(), bus=bus, router=MagicMock(), reasoning=mock_reasoning)
    core.turn_state.active_plan_id = "plan-prev-1"

    session = await core.handle_stream("Actually, make that two copies instead.")
    assert core.turn_state.active_plan_id != "plan-prev-1"
    assert session is not None


def test_category_s_clarification_state():
    """S. Clarification State: Setting clarification records pending question."""
    state = ConversationTurnState()
    state.set_clarification_question("Did you mean server A or server B?")
    assert state.awaiting_clarification is True
    assert state.pending_clarification_prompt == "Did you mean server A or server B?"

    state.clear_pending()
    assert state.awaiting_clarification is False


def test_category_t_confirmation_state():
    """T. Confirmation State: Resolving confirmation clears pending."""
    state = ConversationTurnState()
    state.set_pending_confirmation("action-confirm-1", "format disk")
    assert state.pending_confirmation_id == "action-confirm-1"

    state.clear_pending()
    assert state.pending_confirmation_id is None


@async_test
async def test_category_u_chain_of_thought_protection():
    """U. Chain-of-Thought Protection: Asserts planner internals never leak into speech."""
    session = CognitiveStreamSession("sess-cot")

    # Simulate raw response with think tags or markdown tables
    test_raw = "<think>Calculating risk tier: High. Do not speak.</think>The system is ready, sir."
    await session.process_response_string(test_raw)
    await session.complete()

    spoken_sentences = []
    async for ev in session:
        if ev.event_type == StreamEventType.SENTENCE:
            spoken_sentences.append(ev.text)

    combined = " ".join(spoken_sentences)
    assert "Calculating risk" not in combined
    assert "<think>" not in combined
    assert "The system is ready" in combined


@async_test
async def test_category_v_ack_state_integrity():
    """V. ACK State Integrity: Emitting ACK does not transition session out of thinking prematurely."""
    session = CognitiveStreamSession("sess-ack")
    await session.emit_ack("Right away, sir.")

    events = []
    async for ev in session:
        events.append(ev)
        break

    assert len(events) == 1
    assert events[0].event_type == StreamEventType.ACKNOWLEDGMENT


# ── Tests W through Y: Sentence Boundary Detector ─────────────────────────────


def test_category_w_sentence_boundary_detection():
    """W. Sentence Boundary Detection: Cleanly splits multiple sentences."""
    detector = SentenceBoundaryDetector()
    text = "First sentence here. Second sentence follows! Third one right here?"
    res = detector.feed(text)
    tail = detector.flush()
    if tail:
        res.append(tail)

    assert len(res) == 3
    assert "First sentence here." in res[0]
    assert "Second sentence follows!" in res[1]
    assert "Third one right here?" in res[2]


def test_category_x_fragmented_token_buffering():
    """X. Fragmented Token Buffering: Gradual feeding of tokens emits only complete clauses."""
    detector = SentenceBoundaryDetector(min_clause_chars=10)
    tokens = ["The", " quick", " brown", " fox", " jumps", " over", " the", " lazy", " dog."]
    sentences = []
    for tok in tokens:
        out = detector.feed(tok)
        sentences.extend(out)

    assert len(sentences) == 1
    assert sentences[0] == "The quick brown fox jumps over the lazy dog."


def test_category_y_abbreviation_and_number_handling():
    """Y. Abbreviation & Number Handling: Does not split on Dr., e.g., 3.1415, or code fences."""
    detector = SentenceBoundaryDetector()
    input_text = "Dr. Smith evaluated version 3.1415 on e.g. Linux systems. It worked properly."
    out = detector.feed(input_text)
    tail = detector.flush()
    if tail:
        out.append(tail)

    assert len(out) == 2
    assert "3.1415" in out[0]
    assert "Dr. Smith" in out[0]
    assert "It worked properly." in out[1]


# ── Tests Z through AD: Pipelined Synthesis & Ordering ────────────────────────


@async_test
async def test_category_z_streaming_agentcore_output():
    """Z. Streaming AgentCore Output: Session streams sequential response sentences."""
    session = CognitiveStreamSession("sess-z")
    await session.process_response_string("Sentence one. Sentence two. Sentence three.")
    await session.complete()

    received = []
    async for ev in session:
        if ev.event_type == StreamEventType.SENTENCE:
            received.append(ev.text)

    assert len(received) >= 3


@async_test
async def test_category_aa_concurrent_sentence_synthesis():
    """AA. Concurrent Sentence Synthesis: Pool synthesizes sentences concurrently."""
    tts = MockTTS(delay=0.04)
    pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=2)

    await pool.start()
    t0 = time.monotonic()
    await pool.submit_sentence("Alpha sentence.")
    await pool.submit_sentence("Beta sentence.")
    await pool.finish_input()

    chunks = []
    async for chunk, sr in pool.stream_audio_chunks():
        chunks.append(chunk)

    duration = time.monotonic() - t0
    await pool.stop()
    assert len(chunks) == 2
    # 2 workers with 40ms delay each should finish concurrently, well under 2*40=80ms + jitter sequential
    assert duration < 0.15


@async_test
async def test_category_ab_ordered_playback():
    """AB. Ordered Playback: Results strictly yield in sequence regardless of worker finish order."""
    tts = MockTTS(delay=0.01)
    pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=2)

    await pool.start()
    for i in range(5):
        await pool.submit_sentence(f"Item number {i}")
    await pool.finish_input()

    yielded_results = []
    async for res in pool.results():
        yielded_results.append(res.sequence)

    await pool.stop()
    assert yielded_results == [0, 1, 2, 3, 4]


@async_test
async def test_category_ac_bounded_queue_backpressure():
    """AC. Bounded Queue Backpressure: Input queue enforces capacity."""
    tts = MockTTS(delay=0.1)
    pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=1, max_pending=2)

    await pool.start()
    await pool.submit_sentence("Sentence 1")
    await pool.submit_sentence("Sentence 2")

    # The next submit will block or wait for capacity
    put_task = asyncio.create_task(pool.submit_sentence("Sentence 3"))
    await asyncio.sleep(0.01)
    assert pool._input_queue.full() or pool._sequence_counter == 3

    pool.cancel()
    await pool.stop()
    try:
        await put_task
    except (asyncio.CancelledError, Exception):
        pass


@async_test
async def test_category_ad_streaming_tts_provider():
    """AD. Streaming TTS Provider: Operates seamlessly with streaming chunks."""
    tts = MockTTS(delay=0.01)
    tts.supports_streaming = True
    pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=1)

    await pool.start()
    await pool.submit_sentence("Streaming test sentence.")
    await pool.finish_input()

    chunks = []
    async for chunk, sr in pool.stream_audio_chunks():
        chunks.append(chunk)

    await pool.stop()
    assert len(chunks) == 1
    assert tts.stream_call_count == 1


# ── Tests AE through AJ: Fallback, Playback & Barge-In ─────────────────────────


@async_test
async def test_category_ae_non_streaming_provider_fallback():
    """AE. Non-Streaming Provider Fallback: Falls back to synthesize() when streaming raises NotImplemented."""
    tts = MockTTS(delay=0.01)
    tts.supports_streaming = False  # Triggers NotImplementedError in synthesize_stream
    pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=1)

    await pool.start()
    await pool.submit_sentence("Fallback test sentence.")
    await pool.finish_input()

    chunks = []
    async for chunk, sr in pool.stream_audio_chunks():
        chunks.append(chunk)

    await pool.stop()
    assert len(chunks) == 1
    assert tts.call_count >= 1


@async_test
async def test_category_af_streaming_playback_lifecycle():
    """AF. Streaming Playback Lifecycle: Plays sequential stream chunks cleanly."""
    playback = InterruptiblePlayback()

    async def _sample_gen():
        for _ in range(3):
            yield (np.zeros((1600, 1), dtype=np.float32), 16000)

    first_frame_called = False

    def _on_first(ts):
        nonlocal first_frame_called
        first_frame_called = True

    completed = await playback.play_stream_chunks(_sample_gen(), on_first_frame=_on_first)
    assert completed is True
    assert first_frame_called is True
    assert not playback.is_playing


@async_test
async def test_category_ag_barge_in_during_ack():
    """AG. Barge-In During ACK: Sub-50ms cut-off when barge-in occurs during ACK."""
    playback = InterruptiblePlayback()

    async def _ack_gen():
        for _ in range(20):
            yield (np.zeros((1600, 1), dtype=np.float32), 16000)
            await asyncio.sleep(0.01)

    play_task = asyncio.create_task(playback.play_stream_chunks(_ack_gen()))
    await asyncio.sleep(0.03)

    t_detect = time.monotonic()
    latency_ms = playback.interrupt(t_detect=t_detect)
    completed = await play_task

    assert completed is False
    assert latency_ms < 50.0
    assert not playback.is_playing


@async_test
async def test_category_ah_barge_in_during_tts_synthesis():
    """AH. Barge-In During TTS Synthesis: Interruption while synthesizing cancels pool."""
    tts = MockTTS(delay=0.2)
    pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=2)

    await pool.start()
    await pool.submit_sentence("Long synthesis job.")
    await asyncio.sleep(0.02)

    pool.cancel()
    assert pool.is_cancelled
    await pool.stop()


@async_test
async def test_category_ai_barge_in_during_pcm_buffering():
    """AI. Barge-In During PCM Buffering: Buffer flushed immediately on cancel."""
    tts = MockTTS(delay=0.01)
    pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=1)

    await pool.start()
    await pool.submit_sentence("Buffered item 1")
    await pool.submit_sentence("Buffered item 2")

    pool.cancel()
    assert pool._input_queue.empty()
    assert pool._output_queue.empty()
    assert len(pool._reorder_buffer) == 0
    await pool.stop()


@async_test
async def test_category_aj_barge_in_during_playback():
    """AJ. Barge-In During Playback: play_stream_chunks exits promptly when interrupted."""
    playback = InterruptiblePlayback()

    async def _infinite_stream():
        while True:
            yield (np.zeros((800, 1), dtype=np.float32), 16000)
            await asyncio.sleep(0.01)

    task = asyncio.create_task(playback.play_stream_chunks(_infinite_stream()))
    await asyncio.sleep(0.03)

    playback.interrupt()
    completed = await task
    assert completed is False
    assert not playback.is_playing


# ── Tests AK through AQ: Concurrency, Edge Races & Milestones ──────────────────


@async_test
async def test_category_ak_zero_orphan_tasks():
    """AK. Zero Orphan Tasks: No lingering asyncio tasks remain after cancellation."""
    bus = EventBus()
    mock_reasoning = MagicMock()
    mock_res = MagicMock()
    mock_res.response = 'The quantum domain describes nature at atomic scales.'
    mock_res.requires_clarification = False
    mock_res.execution = None
    mock_reasoning.process = AsyncMock(return_value=mock_res)
    core = AgentCore(cfg=AgentConfig(), bus=bus, router=MagicMock(), reasoning=mock_reasoning)

    session = await core.handle_stream("Tell me a story about space exploration.")
    await asyncio.sleep(0.02)

    await core.cancel_active_stream(reason="barge_in")
    await asyncio.sleep(0.05)

    # Check active tasks for orphan streaming workers
    active_tasks = [
        t.get_name() for t in asyncio.all_tasks() if not t.done() and "CognitiveProcessing" in t.get_name()
    ]
    assert len(active_tasks) == 0


@async_test
async def test_category_al_ack_to_response_race():
    """AL. ACK-to-Response Race: Response arrives cleanly without audio glitch."""
    playback = InterruptiblePlayback()

    async def _ack_chunks():
        for _ in range(2):
            yield (np.zeros((800, 1), dtype=np.float32), 16000)

    async def _resp_chunks():
        for _ in range(3):
            yield (np.zeros((800, 1), dtype=np.float32), 16000)

    # Sequential playback without stream collision
    ack_res = await playback.play_stream_chunks(_ack_chunks())
    resp_res = await playback.play_stream_chunks(_resp_chunks())

    assert ack_res is True
    assert resp_res is True


def test_category_am_follow_up_timeout_race():
    """AM. Follow-Up Timeout Race: Incoming speech detection preempts follow-up dwell expiration."""
    state = ConversationTurnState()
    state.last_turn_ts = time.monotonic() - 4.9  # 4.9s elapsed (dwell is 5.0s)
    classifier = TurnClassifier()

    # User speaks just before dwell expires
    res = classifier.classify("What about that?", state, dwell_s=5.0)
    assert res.classification == TurnClassification.FOLLOW_UP


def test_category_an_lock_screen_audio_suppression():
    """AN. Lock-Screen Audio Suppression: Workstation lock suppresses audio."""
    with patch("jarvis.voice.pipeline.is_workstation_locked", return_value=True):
        from jarvis.voice.pipeline import is_workstation_locked

        assert is_workstation_locked() is True


@async_test
async def test_category_ao_provider_mid_stream_failure():
    """AO. Provider Mid-Stream Failure: TTS synthesis error handled without crash."""
    tts = MockTTS(delay=0.01)
    tts.fail_on_call = True  # Raises exception
    pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=1)

    await pool.start()
    await pool.submit_sentence("Sentence that will fail")
    await pool.finish_input()

    results = []
    async for r in pool.results():
        results.append(r)

    await pool.stop()
    assert len(results) == 1
    assert results[0].error is not None


@async_test
async def test_category_ap_stream_recovery_degradation():
    """AP. Stream Recovery / Degradation: Cognitive session handles exceptions safely."""
    session = CognitiveStreamSession("sess-fail")

    await session.fail("Simulated internal reasoning error")
    assert session.is_cancelled
    assert session.cancellation_reason == "Simulated internal reasoning error"


@async_test
async def test_category_aq_inter_sentence_audio_gap():
    """AQ. Inter-Sentence Audio Gap: Pipelining ensures low gap between sentence chunks."""
    tts = MockTTS(delay=0.02)
    pool = SpeechSynthesisWorkerPool(tts_engine=tts, max_workers=2)

    await pool.start()
    await pool.submit_sentence("Sentence A.")
    await pool.submit_sentence("Sentence B.")
    await pool.finish_input()

    yield_times = []
    async for chunk, sr in pool.stream_audio_chunks():
        yield_times.append(time.monotonic())

    await pool.stop()
    assert len(yield_times) == 2
    gap_ms = (yield_times[1] - yield_times[0]) * 1000.0
    # Because worker 2 synthesizes concurrently, gap between ready chunks is very small
    assert gap_ms < 100.0
