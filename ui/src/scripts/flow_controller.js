/**
 * flow_controller.js
 * ──────────────────
 * Conversation-flow state machine for the HUD:
 *   send ─▶ PENDING (thinking, live timer, typing dots, progress sweep)
 *        ─▶ SPEAKING (orb throbs) ─▶ IDLE (always returns, even if the backend
 *           never sends a final state event).
 * Also records per-request latency so slow responses can be diagnosed:
 *   console: [latency] ack in X ms  /  [latency] total Y s   (+ RESP in status bar)
 */
export function createFlow({
  visualizer, terminal, setMode = () => {}, respEl = null, subtextEl = null,
  body = (typeof document !== 'undefined' ? document.body : null),
  timeoutMs = 45000,
} = {}) {
  const pending = { active: false, t0: 0, acked: false, detail: '', tick: 0, watchdog: 0 };
  let speakTimer = 0;
  let ttsTimer = 0;
  let errTimer = 0;

  const phase = (s) =>
    s < 2 ? 'Transmitting directive…'
    : s < 6 ? 'Awaiting neural core…'
    : s < 15 ? 'Processing — still working…'
    : 'Heavy computation — hang tight…';

  const elapsed = () => (performance.now() - pending.t0) / 1000;

  function renderTick() {
    const s = elapsed();
    if (subtextEl) subtextEl.innerText = `${pending.detail || phase(s)} · ${s.toFixed(1)}s`;
  }

  function clearSpeech() {
    clearTimeout(speakTimer);
    clearTimeout(ttsTimer);
  }

  function goIdle(sub = 'Monitoring environment.') {
    clearSpeech();
    clearTimeout(errTimer);
    visualizer.setState('idle', sub);
    setMode('IDLE');
  }

  function beginPending() {
    if (pending.active) return;
    clearSpeech();
    clearTimeout(errTimer);
    Object.assign(pending, { active: true, t0: performance.now(), acked: false, detail: '' });
    body?.classList.add('is-pending');
    terminal?.showTyping?.();
    visualizer.setState('thinking', phase(0));
    setMode('THINKING');
    renderTick();
    pending.tick = setInterval(renderTick, 100);
    pending.watchdog = setTimeout(onTimeout, timeoutMs);
  }

  /** Stop the waiting UI. Returns elapsed seconds (or 0 if nothing was pending). */
  function endPending(record = true) {
    if (!pending.active) return 0;
    const s = elapsed();
    clearInterval(pending.tick);
    clearTimeout(pending.watchdog);
    pending.active = false;
    body?.classList.remove('is-pending');
    terminal?.hideTyping?.();
    if (record) {
      if (respEl) respEl.innerText = `${s.toFixed(1)}s`;
      console.info(`[latency] total ${s.toFixed(2)}s` + (pending.acked ? '' : ' (backend never acked)'));
    }
    return s;
  }

  function onTimeout() {
    endPending(false);
    visualizer.setState('error', 'No response from the core (timeout).');
    setMode('ERROR');
    terminal?.addMessage?.('system', `No response after ${Math.round(timeoutMs / 1000)}s. The core may be busy or offline.`, 'TIMEOUT');
    errTimer = setTimeout(() => { if (visualizer.state === 'error') goIdle(); }, 5000);
  }

  function noteAck(label) {
    if (pending.active && !pending.acked) {
      pending.acked = true;
      console.info(`[latency] ${label} ack after ${Math.round(performance.now() - pending.t0)}ms`);
    }
  }

  function armSpeak(ms) {
    clearTimeout(speakTimer);
    speakTimer = setTimeout(() => { if (visualizer.state === 'speaking') goIdle(); }, ms);
  }

  return {
    pending, goIdle, beginPending, endPending,

    /** Text/voice request started (terminal send). */
    onSend() { beginPending(); },

    /** pipeline.state. Returns true if fully handled (caller must not apply it). */
    onPipelineState(state) {
      if (state === 'thinking') {
        noteAck('pipeline.state');
        if (!pending.active) beginPending(); // voice turn: backend started thinking
        return true;
      }
      if (state === 'speaking') {
        endPending(true);
        armSpeak(30000); // safety net if no tts_end ever arrives
        return false;
      }
      if (state === 'error') { endPending(false); clearSpeech(); return false; }
      if (state === 'idle' && pending.active) return true; // keep "thinking" until the answer lands
      clearSpeech();
      return false;
    },

    onAgentThinking(action) {
      noteAck('agent.thinking');
      if (!pending.active) beginPending();
      if (action) pending.detail = String(action);
    },

    /** agent.response with text: show speaking, then auto-return to idle. */
    startSpeaking(text) {
      endPending(true);
      clearTimeout(errTimer);
      visualizer.setState('speaking', 'Vocalizing response.');
      visualizer.setAudioEnergy(0.85);
      setMode('SPEAKING');
      armSpeak(Math.max(3000, String(text || '').length * 75) + 2000);
    },

    /** Live audio still flowing: keep speaking; when it stops, idle ~1.5 s later. */
    audioActivity(rms) {
      if (visualizer.state === 'speaking' && rms > 0.02) armSpeak(1500);
    },

    /** pipeline.tts_end: finish speaking → idle (a follow-up/idle event may override within 350 ms). */
    ttsEnd() {
      visualizer.setAudioEnergy(0);
      clearTimeout(ttsTimer);
      ttsTimer = setTimeout(() => { if (visualizer.state === 'speaking') goIdle(); }, 350);
    },

    cancelSpeech() { clearSpeech(); },
  };
}
