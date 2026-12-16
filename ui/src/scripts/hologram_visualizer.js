/**
 * hologram_visualizer.js
 * ──────────────────────
 * Ultron Orb controller shared by the main HUD (index.html) and the standalone
 * orb app (ultron-orb.html). Renders the orb straight into a container (no
 * iframe) and exposes the Visualizer contract used by app.js:
 *   setState(state, subtext) · setAudioEnergy(v) · setSpectrumBands(bands)
 * plus the orb features: hand gestures, reset view, zoom.
 */
import { createOrbScene } from '../lib/orbScene.ts';
import { HandTracker } from '../lib/handTracker.ts';

export class HologramVisualizer {
  constructor(opts = {}) {
    const {
      containerId = 'hologramFrame',
      videoId = 'camVideo',
      overlayId = 'camOverlay',
      gestureBtnId = 'btnGestures',
      onStateChange = null,
    } = opts;

    this.container = document.getElementById(containerId);
    this.video = document.getElementById(videoId);
    this.overlay = document.getElementById(overlayId);
    this.gestureBtn = document.getElementById(gestureBtnId);
    this.labelEl = document.getElementById('hudStateLabel');
    this.subtextEl = document.getElementById('hudStateSubtext');
    this.onStateChange = onStateChange;

    this.state = 'idle';
    this.audioEnergy = 0;
    this.vocalAmp = 0;
    this.tracker = null;
    this.scene = null;

    if (!this.container) {
      console.warn(`[HologramVisualizer] #${containerId} not found.`);
      return;
    }
    try {
      this.scene = createOrbScene(this.container);
    } catch (err) {
      console.error('[HologramVisualizer] Orb failed to start (WebGL unavailable?):', err);
      return;
    }

    // Keep the WebGL canvas matched to the container (e.g. fullscreen overlay resize)
    if ('ResizeObserver' in window) {
      let raf = 0;
      new ResizeObserver(() => {
        cancelAnimationFrame(raf);
        raf = requestAnimationFrame(() => window.dispatchEvent(new Event('resize')));
      }).observe(this.container);
    }
  }

  // ── Visualizer contract ──────────────────────────────────────────
  setState(newState, subtext = '') {
    const s = String(newState || 'idle').toLowerCase();
    if (s !== 'speaking') {
      this.audioEnergy = 0;
      this.vocalAmp = 0;
      this.scene?.setAudioLevel?.(0);
    }
    this.state = s;

    if (this.labelEl) {
      this.labelEl.innerText = s.toUpperCase();
      this.labelEl.style.color = s === 'error' ? 'var(--theme-danger)' : 'var(--theme-primary-bright)';
    }
    if (this.subtextEl && subtext) this.subtextEl.innerText = subtext;

    this.scene?.setState?.(s); // orbScene maps follow_up/on_hold/etc. itself
    if (typeof this.onStateChange === 'function') this.onStateChange(s);
  }

  setAudioEnergy(val) {
    this.audioEnergy = Math.max(0, Math.min(1, Number(val) || 0));
    if (this.audioEnergy === 0) this.vocalAmp = 0; // TTS ended
    this._pushLevel();
  }

  setSpectrumBands(bands) {
    if (!Array.isArray(bands) || bands.length === 0) return;
    const count = Math.min(8, bands.length);
    let sum = 0;
    for (let i = 2; i < count; i++) sum += bands[i] || 0;
    this.vocalAmp = count > 2 ? Math.min(1, sum / (count - 2)) : 0;
    this._pushLevel();
  }

  _pushLevel() {
    if (this.state === 'speaking') {
      this.scene?.setAudioLevel?.(Math.max(this.audioEnergy, this.vocalAmp));
    }
  }

  // ── Orb features ────────────────────────────────────────────────
  resetView() { this.scene?.resetView(); }
  zoomIn() { this.scene?.zoomIn(); }
  zoomOut() { this.scene?.zoomOut(); }

  _gestureLabel(text) {
    if (!this.gestureBtn) return;
    const icon = this.gestureBtn.querySelector('.btn-icon');
    this.gestureBtn.textContent = ` ${text}`;
    if (icon) this.gestureBtn.prepend(icon);
  }

  async toggleGestures() {
    if (!this.scene || !this.video || !this.overlay) return;
    if (this.tracker) {
      this.tracker.stop();
      this.tracker = null;
      this.video.style.display = 'none';
      this.overlay.style.display = 'none';
      this.gestureBtn?.classList.remove('is-on');
      this._gestureLabel('GESTURES OFF');
      return;
    }
    this._gestureLabel('STARTING...');
    const tracker = new HandTracker(this.video, this.overlay, {
      onRotate: (dt, dp) => this.scene.rotateBy(dt, dp),
      onZoom: (f) => this.scene.zoomBy(f),
      onStatus: (s) => this._gestureLabel(`${s.mode.toUpperCase()} (${s.hands})`),
    });
    this.tracker = tracker;
    try {
      await tracker.start();
      if (this.tracker !== tracker) { tracker.stop(); return; } // toggled off while starting
      this.video.style.display = 'block';
      this.overlay.style.display = 'block';
      this.gestureBtn?.classList.add('is-on');
      this._gestureLabel('GESTURES ON');
    } catch (err) {
      console.warn('[HologramVisualizer] Gesture start failed:', err);
      tracker.stop();
      if (this.tracker === tracker) this.tracker = null;
      this._gestureLabel('CAMERA DENIED');
    }
  }

  stop() {
    this.tracker?.stop();
    this.tracker = null;
    this.setState('idle');
  }
  start() {}
  resize() { window.dispatchEvent(new Event('resize')); }
}

/** Open an app page in its own window (Tauri window if available, else browser popup). */
export async function openInNewWindow(path, label = 'app', title = 'JARVIS') {
  try {
    if (window.__TAURI_INTERNALS__ || window.__TAURI__) {
      const { WebviewWindow } = await import('@tauri-apps/api/webviewWindow');
      const existing = await WebviewWindow.getByLabel(label);
      if (existing) { await existing.setFocus(); return; }
      const w = new WebviewWindow(label, { url: path, title, width: 1280, height: 820, resizable: true });
      w.once('tauri://error', (e) => {
        console.warn('[HUD] Tauri window failed, falling back to popup:', e);
        window.open(path, '_blank', 'noopener,width=1280,height=820');
      });
      return;
    }
  } catch (err) {
    console.debug('[HUD] Tauri window API unavailable, using popup:', err);
  }
  window.open(path, '_blank', 'noopener,width=1280,height=820');
}

/** Wire a JarvisWSClient's pipeline events to a visualizer (used by the standalone orb app). */
export function bindPipeline(ws, viz) {
  ws.on('welcome', (d) => viz.setState(d?.state || 'idle'));
  ws.on('pipeline.state', (d) => viz.setState(d?.state || 'idle'));
  ws.on('pipeline.transcript', () => viz.setState('listening'));
  ws.on('agent.thinking', (d) => viz.setState('thinking', d?.action));
  ws.on('agent.response', (d) => {
    if (d?.text) { viz.setState('speaking'); viz.setAudioEnergy(0.85); }
  });
  ws.on('pipeline.tts_end', () => viz.setAudioEnergy(0));
  ws.on('pipeline.audio_spectrum', (d) => {
    if (d && Array.isArray(d.bands)) viz.setSpectrumBands(d.bands);
    if (d && typeof d.rms === 'number') viz.setAudioEnergy(d.rms);
  });
  ws.on('pipeline.audio_energy', (d) => {
    if (d && typeof d.energy === 'number') viz.setAudioEnergy(d.energy);
  });
  ws.on('pipeline.follow_up_start', () => viz.setState('follow_up'));
  ws.on('pipeline.follow_up_end', () => viz.setState('idle'));
  ws.on('pipeline.barge_in', () => { viz.setState('listening'); viz.setAudioEnergy(0); });
  ws.on('system.alert', (d) => { if (d?.level === 'error') viz.setState('error', d.message); });
}
