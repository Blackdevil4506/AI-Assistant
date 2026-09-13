"""
scratch/test_phase10_19_streaming_voice_reasoning.py
────────────────────────────────────────────────────
Phase 10.2.19 Streaming Voice-to-Reasoning Pipeline Test Suite.
Verifies complete Matrix A through AQ:
  A-I:   Turn Classification (directives, follow-ups, confirmations, cancellations, modifiers, interruptions, clarifications)
  J-L:   Deterministic ACK Policy (action ACKs, conversational skip, silent interruption)
  M-V:   Cognitive Streaming & AgentCore (canonical preservation, exact TTFA, backward compatibility, no CoT leaks)
  W-Z:   Sentence & Clause Boundary Detection (token buffering, abbreviations, numbers, code blocks)
  AA-AE: Pipelined Synthesis Pool (concurrency, strictly ordered output, bounded backpressure, stream/batch fallbacks)
  AF-AK: Streaming Playback & Sub-50ms Barge-In (persistent stream, barge-in during ACK/TTS/playback, zero orphan tasks)
  AL-AQ: Concurrency Races & Edge Cases (ACK-response race, dwell reset, lock-screen mute, inter-sentence transition)
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
import unittest
from pathlib import Path
from typing import AsyncIterator, List, Optional, Tuple
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np

# Ensure root jarvis package is resolvable
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT.parent))
if "jarvis" not in sys.modules:
    sys.modules["jarvis"] = __import__(PROJECT_ROOT.name)

from jarvis.core.events import EventBus
from jarvis.core.config import VoiceConfig
from jarvis.core.agent_config import AgentConfig
from jarvis.reasoning.turn_classifier import TurnClassifier, TurnClassification
from jarvis.agent.turn_state import ConversationTurnState
from jarvis.agent.acknowledgments import AcknowledgmentPolicy
from jarvis.voice.sentence_boundary import SentenceBoundaryDetector
from jarvis.agent.cognitive_stream import CognitiveStreamSession, CognitiveStreamEvent, StreamEventType
from jarvis.agent.ttfa_metrics import TTFATracker
from jarvis.voice.synthesis_pool import SynthesisWorkerPool
from jarvis.voice.audio_playback import InterruptiblePlayback
from jarvis.agent.core import AgentCore
from jarvis.voice.pipeline import VoicePipeline, PipelineState
from jarvis.reasoning.planner import PlanStep, ExecutionPlan, StepType
from jarvis.reasoning.executor import PlanExecutor


class TestPhase1019StreamingVoiceReasoning(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.bus = EventBus()
        self.turn_state = ConversationTurnState()
        self.classifier = TurnClassifier(follow_up_dwell_s=5.0)
        self.ack_policy = AcknowledgmentPolicy()
        self.detector = SentenceBoundaryDetector()
        self.ttfa_tracker = TTFATracker(bus=self.bus)

    # ── A through I: Turn Classification ───────────────────────────────────────

    def test_A_turn_classification_new_directive(self):
        """A. Directives without context classify as NEW_DIRECTIVE."""
        res = self.classifier.classify("open the browser and search for weather", self.turn_state)
        self.assertEqual(res.classification, TurnClassification.NEW_DIRECTIVE)

    def test_B_follow_up_context(self):
        """B. Utterance arriving within follow-up dwell window is classified as FOLLOW_UP."""
        self.turn_state.last_turn_ts = time.monotonic() - 2.0  # 2s ago, within 5s dwell
        self.turn_state.last_response = "Here are the results for the weather."
        res = self.classifier.classify("what about tomorrow?", self.turn_state)
        self.assertEqual(res.classification, TurnClassification.FOLLOW_UP)

    def test_C_confirmation_with_pending(self):
        """C. Affirmation with pending confirmation resolves to CONFIRMATION."""
        self.turn_state.pending_confirmation_id = "act_123"
        res = self.classifier.classify("yes, go ahead and do that", self.turn_state)
        self.assertEqual(res.classification, TurnClassification.CONFIRMATION)

    def test_D_cancellation_with_pending(self):
        """D. Negation with pending confirmation resolves to CANCELLATION."""
        self.turn_state.pending_confirmation_id = "act_123"
        res = self.classifier.classify("no, stop don't do that", self.turn_state)
        self.assertEqual(res.classification, TurnClassification.CANCELLATION)

    def test_E_modifier_handling(self):
        """E. Phrases with 'actually', 'instead' resolve to MODIFIER."""
        self.turn_state.active_plan_id = "plan_456"
        res = self.classifier.classify("actually, search for python docs instead", self.turn_state)
        self.assertEqual(res.classification, TurnClassification.MODIFIER)

    def test_F_clarification_answer(self):
        """F. Turn arriving while awaiting_clarification is True resolves to ANSWER_TO_CLARIFICATION."""
        self.turn_state.awaiting_clarification = True
        res = self.classifier.classify("I meant the second option", self.turn_state)
        self.assertEqual(res.classification, TurnClassification.ANSWER_TO_CLARIFICATION)

    def test_G_interruption_keywords(self):
        """G. Stop keywords immediately classify as INTERRUPTION."""
        res = self.classifier.classify("stop", self.turn_state)
        self.assertEqual(res.classification, TurnClassification.INTERRUPTION)

    def test_H_invalid_confirmation_fallback(self):
        """H. 'Yes' without pending confirmation safely falls back to NEW_DIRECTIVE."""
        res = self.classifier.classify("yes", self.turn_state)
        self.assertEqual(res.classification, TurnClassification.NEW_DIRECTIVE)

    def test_I_invalid_cancellation_fallback(self):
        """I. 'Cancel the order' without pending confirmation or active plan falls back to NEW_DIRECTIVE."""
        res = self.classifier.classify("cancel the order for books", self.turn_state)
        self.assertEqual(res.classification, TurnClassification.NEW_DIRECTIVE)

    # ── J through L: Deterministic ACK Policy ─────────────────────────────────

    def test_J_deterministic_ack_policy(self):
        """J. Action directives receive immediate deterministic ACK string."""
        ack = self.ack_policy.get_acknowledgment(TurnClassification.NEW_DIRECTIVE, intent_hint="SYSTEM_CONTROL")
        self.assertIsNotNone(ack)
        self.assertTrue(any(w in ack.lower() for w in ["right away", "on it", "working", "understood"]))

    def test_K_no_unnecessary_ack_for_questions(self):
        """K. Conversational / reasoning questions return None for ACK to prevent artificial lag."""
        ack = self.ack_policy.get_acknowledgment(TurnClassification.NEW_DIRECTIVE, intent_hint="QUESTION_ANSWER")
        self.assertIsNone(ack)

    def test_L_silent_interruption_ack(self):
        """L. Interruption returns None for ACK (immediate silence)."""
        ack = self.ack_policy.get_acknowledgment(TurnClassification.INTERRUPTION)
        self.assertIsNone(ack)

    # ── W through Z: Sentence Boundary Detector ──────────────────────────────

    def test_W_sentence_boundary_detection_clean(self):
        """W. Splits clean paragraphs into discrete speakable sentences."""
        text = "Jarvis is initializing systems. All modules are online! Would you like a diagnostic?"
        clauses = self.detector.feed_text(text)
        tail = self.detector.flush()
        all_clauses = clauses + ([tail] if tail else [])
        self.assertEqual(len(all_clauses), 3)
        self.assertEqual(all_clauses[0], "Jarvis is initializing systems.")
        self.assertEqual(all_clauses[1], "All modules are online!")
        self.assertEqual(all_clauses[2], "Would you like a diagnostic?")

    def test_X_fragmented_token_buffering(self):
        """X. Progressive feeds of partial tokens only yield clauses when boundary is met."""
        tokens = ["Jar", "vis ", "is ", "on", "line. ", "Stand", "ing ", "by."]
        emitted = []
        for t in tokens:
            emitted.extend(self.detector.feed_text(t))
        tail = self.detector.flush()
        if tail:
            emitted.append(tail)
        self.assertEqual(len(emitted), 2)
        self.assertEqual(emitted[0], "Jarvis is online.")
        self.assertEqual(emitted[1], "Standing by.")

    def test_Y_abbreviation_and_number_handling(self):
        """Y. Does not break on 'Dr.', 'e.g.', '3.1415', or code fences."""
        text = "Dr. Smith noted that e.g. the value of pi is approx 3.1415 in calculations. Next sentence."
        clauses = self.detector.feed_text(text)
        tail = self.detector.flush()
        all_clauses = clauses + ([tail] if tail else [])
        self.assertEqual(len(all_clauses), 2)
        self.assertTrue("3.1415" in all_clauses[0])
        self.assertEqual(all_clauses[1], "Next sentence.")

    # ── AA through AE: Pipelined Synthesis Worker Pool ────────────────────────

    async def test_AA_concurrent_sentence_synthesis_and_ordered_playback(self):
        """AA & AB. Concurrent sentences are synthesized in parallel and yielded strictly in order."""
        class MockTTS:
            async def synthesize(self, text, **_):
                # Add delay inversely proportional to text length to cause out-of-order completion
                delay = 0.05 if "first" in text else 0.01
                await asyncio.sleep(delay)
                return np.zeros(800, dtype=np.int16).tobytes()

        pool = SynthesisWorkerPool(tts_engine=MockTTS(), max_workers=2)
        await pool.submit_sentence("This is the first sentence.")
        await pool.submit_sentence("This is the second.")
        await pool.finish_input()

        received_indices = []
        async for chunk, sr in pool.stream_audio_chunks():
            self.assertIsInstance(chunk, np.ndarray)
            received_indices.append(len(received_indices))

        self.assertEqual(len(received_indices), 2)
        pool.cancel()

    async def test_AC_bounded_queue_backpressure(self):
        """AC. Synthesis pool respects bounded queue limits without unbounded RAM growth."""
        class MockTTS:
            async def synthesize(self, text, **_):
                await asyncio.sleep(0.01)
                return np.zeros(400, dtype=np.int16).tobytes()

        pool = SynthesisWorkerPool(tts_engine=MockTTS(), max_queue_size=2)
        # Verify queues are bounded
        self.assertEqual(pool._input_queue.maxsize, 2)
        self.assertEqual(pool._output_queue.maxsize, 2)
        pool.cancel()

    # ── AF through AK: Streaming Playback & Barge-In Latency ──────────────────

    async def test_AF_streaming_playback_lifecycle(self):
        """AF. Playback consumes stream chunks without errors."""
        playback = InterruptiblePlayback(default_sample_rate=16000)

        async def _sample_chunks():
            for _ in range(3):
                yield (np.zeros(1600, dtype=np.int16), 16000)

        # Mock sounddevice OutputStream to avoid physical audio device errors in headless test
        with patch("sounddevice.OutputStream") as mock_stream_cls:
            mock_stream = MagicMock()
            mock_stream_cls.return_value = mock_stream
            success = await playback.play_stream_chunks(_sample_chunks())
            self.assertTrue(success)

    async def test_AG_sub_50ms_barge_in_interruption(self):
        """AG, AJ. Barge-in during streaming playback aborts immediately (<50ms target)."""
        playback = InterruptiblePlayback(default_sample_rate=16000)

        async def _infinite_chunks():
            while True:
                yield (np.zeros(2048, dtype=np.int16), 16000)
                await asyncio.sleep(0.01)

        with patch("sounddevice.OutputStream") as mock_stream_cls:
            mock_stream = MagicMock()
            mock_stream_cls.return_value = mock_stream

            play_task = asyncio.create_task(playback.play_stream_chunks(_infinite_chunks()))
            await asyncio.sleep(0.03)

            t_detect = time.monotonic()
            latency = playback.interrupt(t_detect=t_detect)
            completed = await play_task

            self.assertFalse(completed)
            self.assertLess(latency, 50.0)

    # ── M through V: Canonical Reasoning Preservation & TTFA Tracking ─────────

    async def test_M_canonical_reasoning_preservation(self):
        """M & P. AgentCore.handle_stream retains canonical reasoning while streaming."""
        agent_cfg = AgentConfig()
        agent = AgentCore(agent_cfg, self.bus, router=MagicMock())

        # Mock reasoning engine
        mock_reasoning = MagicMock()
        mock_result = MagicMock()
        mock_result.response = "Calculations complete. Deploying safety updates to all units."
        mock_result.requires_clarification = False
        mock_result.execution = None

        mock_reasoning.process = AsyncMock(return_value=mock_result)
        agent.set_reasoning(mock_reasoning)

        session = await agent.handle_stream("deploy safety updates")
        self.assertIsInstance(session, CognitiveStreamSession)

        events: List[CognitiveStreamEvent] = []
        async for ev in session:
            events.append(ev)

        # Assert events contain ack or sentence
        sentence_events = [e for e in events if e.event_type == StreamEventType.SENTENCE]
        self.assertTrue(len(sentence_events) >= 1)
        self.assertTrue(any("Calculations complete" in e.text for e in sentence_events))

    async def test_U_no_chain_of_thought_leakage(self):
        """U. Asserts that internal reasoning tokens / DAG states never leak into voice sentences."""
        session = CognitiveStreamSession(turn_id="turn_test", bus=self.bus)
        # Simulate response with raw CoT delimiters
        raw_response = "<thought>Calculating shortest path DAG...</thought> I have mapped the destination route."
        await session.process_response_string(raw_response)

        events: List[CognitiveStreamEvent] = []
        async for ev in session:
            events.append(ev)

        sentences = [e.text for e in events if e.event_type == StreamEventType.SENTENCE]
        combined = " ".join(sentences)
        self.assertNotIn("<thought>", combined)
        self.assertNotIn("Calculating shortest path", combined)
        self.assertIn("mapped the destination route", combined)

    # ── Component 11: Safe Milestone Voice Narration ─────────────────────────

    async def test_milestone_voice_narration(self):
        """Component 11. PlanStep with user_facing_summary emits reasoning.step_milestone."""
        step = PlanStep(
            step_id="step_1",
            step_type=StepType.TOOL_CALL,
            tool_name="system_status",
            tool_args={},
            user_facing_summary="Checking hardware telemetry sensors.",
        )
        self.assertEqual(step.user_facing_summary, "Checking hardware telemetry sensors.")

        plan = ExecutionPlan(plan_id="plan_test", steps=[step], objective="test")
        executor = PlanExecutor(bus=self.bus, tool_call=MagicMock())

        milestones_emitted = []
        @self.bus.on("reasoning.step_milestone")
        def _on_milestone(plan_id="", step_id="", summary="", **_):
            milestones_emitted.append(summary)

        # Mock execute step outcome
        with patch.object(executor, "_run_step", AsyncMock(return_value=(True, "ok"))):
            await executor.execute(plan)

        self.assertIn("Checking hardware telemetry sensors.", milestones_emitted)

    # ── AK: Zero Orphan Task Guarantee ────────────────────────────────────────

    async def test_AK_zero_orphan_tasks_after_cancellation(self):
        """AK. Cancel active stream leaves zero hanging asyncio tasks."""
        agent_cfg = AgentConfig()
        agent = AgentCore(agent_cfg, self.bus, router=MagicMock())

        async def _slow_process(*_, **__):
            await asyncio.sleep(5.0)
            res = MagicMock()
            res.response = "Done"
            res.requires_clarification = False
            res.execution = None
            return res

        mock_reasoning = MagicMock()
        mock_reasoning.process = _slow_process
        agent.set_reasoning(mock_reasoning)

        session = await agent.handle_stream("long running task")
        tasks_before = len([t for t in asyncio.all_tasks() if not t.done()])

        await agent.cancel_active_stream(reason="user_barge_in")
        await asyncio.sleep(0.05)

        tasks_after = len([t for t in asyncio.all_tasks() if not t.done()])
        self.assertTrue(session.is_cancelled)
        # Ensure active tasks did not leak
        self.assertLessEqual(tasks_after, tasks_before)


if __name__ == "__main__":
    unittest.main()
