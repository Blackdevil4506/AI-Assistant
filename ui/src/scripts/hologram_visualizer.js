/**
 * hologram_visualizer.js
 * ──────────────────────
 * The one orb controller for the JARVIS shell. Renders the real Ultron Orb
 * (Three.js, orbScene.ts) straight into the full-bleed #orbStage, and exposes
 * the Visualizer contract used by app.js:
 *   setState(state, subtext) · setAudioEnergy(v) · setSpectrumBands(bands)
 * plus the orb controls: hand gestures, reset view, zoom.
 */
import { createOrbScene } from '../lib/orbScene.ts';
import { HandTracker } from '../lib/handTracker.ts';

export class HologramVisualizer {
  constructor(opts = {}) {
    const { containerId = 'orbStage', videoId = 'camVideo', overlayId = 'camOverlay', gestureBtnId = 'btnGestures' } = opts;
    this.container = document.getElementById(containerId);
    this.video = document.getElementById(videoId);
    this.overlay = document.getElementById(overlayId);
    this.gestureBtn = document.getElementById(gestureBtnId);
    this.labelEl = document.getElementById('hudStateLabel');
    this.subtextEl = document.getElementById('hudStateSubtext');

    this.state = 'idle';
    this.audioEnergy = 0;
    this.vocalAmp = 0;
    this.tracker = null;
    this.scene = null;
    this.stateListeners = new Set();

    if (!this.container) {
      console.warn(`[Orb] #${containerId} not found.`);
      return;
    }
    try {
      this.scene = createOrbScene(this.container);
    } catch (err) {
      console.error('[Orb] Failed to start (WebGL unavailable?):', err);
    }
  }

  onState(fn) { this.stateListeners.add(fn); return () => this.stateListeners.delete(fn); }

  // ── Visualizer contract ──────────────────────────────────────────
  setState(newState, subtext = '') {
    const s = String(newState || 'idle').toLowerCase();
    if (s !== 'speaking') {
      this.audioEnergy = 0;
      this.vocalAmp = 0;
      this.scene?.setAudioLevel?.(0);
    }
    this.state = s;
    document.body?.classList.toggle('orb-error', s === 'error');
    if (this.labelEl) {
      this.labelEl.innerText = s.replace(/_/g, ' ').toUpperCase();
      this.labelEl.style.color = s === 'error' ? 'var(--theme-danger)' : '';
    }
    if (this.subtextEl && subtext) this.subtextEl.innerText = subtext;
    this.scene?.setState?.(s); // orbScene maps follow_up / on_hold / etc.
    this.stateListeners.forEach((fn) => fn(s));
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

  // ── Orb controls ────────────────────────────────────────────────
  resetView() { this.scene?.resetView(); }
  zoomIn() { this.scene?.zoomIn(); }
  zoomOut() { this.scene?.zoomOut(); }

  _gestureLabel(text) {
    const el = this.gestureBtn?.querySelector('.btn-label');
    if (el) el.textContent = text;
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
    this._gestureLabel('STARTING…');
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
      console.warn('[Orb] Gesture start failed:', err);
      tracker.stop();
      if (this.tracker === tracker) this.tracker = null;
      this._gestureLabel('CAMERA DENIED');
    }
  }

  start() {}
  stop() { this.tracker?.stop(); this.tracker = null; this.setState('idle'); }
  resize() { window.dispatchEvent(new Event('resize')); }
}
