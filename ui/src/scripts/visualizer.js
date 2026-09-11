/**
 * visualizer.js
 * ─────────────
 * High-performance HTML5 Canvas Arc Reactor & Waveform Visualizer.
 * Drives distinct states: IDLE, LISTENING, THINKING, SPEAKING, ERROR.
 */

export class HUDVisualizer {
  constructor(canvasId) {
    this.canvas = document.getElementById(canvasId);
    if (!this.canvas) return;
    this.ctx = this.canvas.getContext('2d');

    this.state = 'idle'; // 'idle' | 'listening' | 'thinking' | 'speaking' | 'follow_up' | 'error'
    this.time = 0;
    this.audioEnergy = 0.08; // Real-time RMS acoustic energy [0..1]
    this.spectrumBands = new Array(16).fill(0.0); // Real-time 16 logarithmic FFT bands
    this.rotationAngle = 0;
    this.animationFrameId = null;

    // Responsive canvas dimensions
    this.resize();
    window.addEventListener('resize', () => this.resize());

    // Start animation loop
    this.render = this.render.bind(this);
    this.start();
  }

  resize() {
    if (!this.canvas) return;
    const rect = this.canvas.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    this.width = rect.width * dpr;
    this.height = rect.height * dpr;
    this.canvas.width = this.width;
    this.canvas.height = this.height;
    this.centerX = this.width / 2;
    this.centerY = this.height / 2;
  }

  setState(newState, subtext = '') {
    this.state = newState.toLowerCase();
    const labelEl = document.getElementById('hudStateLabel');
    const subtextEl = document.getElementById('hudStateSubtext');

    if (labelEl) {
      labelEl.innerText = this.state.toUpperCase();
      // Adjust color on error
      if (this.state === 'error') {
        labelEl.style.color = 'var(--theme-danger)';
      } else {
        labelEl.style.color = 'var(--theme-primary-bright)';
      }
    }
    if (subtextEl && subtext) {
      subtextEl.innerText = subtext;
    }
  }

  setAudioEnergy(val) {
    this.audioEnergy = Math.max(0.02, Math.min(1.0, val));
  }

  setSpectrumBands(bands) {
    if (Array.isArray(bands) && bands.length > 0) {
      this.spectrumBands = bands;
    }
  }

  start() {
    if (!this.animationFrameId) {
      this.animationFrameId = requestAnimationFrame(this.render);
    }
  }

  stop() {
    if (this.animationFrameId) {
      cancelAnimationFrame(this.animationFrameId);
      this.animationFrameId = null;
    }
  }

  getThemePrimary() {
    return getComputedStyle(document.documentElement)
      .getPropertyValue('--theme-primary')
      .trim() || '#00e5ff';
  }

  getThemeBright() {
    return getComputedStyle(document.documentElement)
      .getPropertyValue('--theme-primary-bright')
      .trim() || '#80f2ff';
  }

  render(timestamp) {
    this.time = timestamp * 0.001;
    const ctx = this.ctx;
    if (!ctx) return;

    ctx.clearRect(0, 0, this.width, this.height);

    const primary = this.getThemePrimary();
    const bright = this.getThemeBright();

    // Render based on state
    switch (this.state) {
      case 'listening':
        this.renderListeningState(ctx, primary, bright);
        break;
      case 'thinking':
        this.renderThinkingState(ctx, primary, bright);
        break;
      case 'speaking':
        this.renderSpeakingState(ctx, primary, bright);
        break;
      case 'follow_up':
        this.renderFollowUpState(ctx, primary, bright);
        break;
      case 'error':
        this.renderErrorState(ctx);
        break;
      case 'idle':
      default:
        this.renderIdleState(ctx, primary, bright);
        break;
    }

    this.animationFrameId = requestAnimationFrame(this.render);
  }

  // ── FOLLOW_UP STATE: Attentive pulsating reactor waiting for user speech ──
  renderFollowUpState(ctx, primary, bright) {
    const cx = this.centerX;
    const cy = this.centerY;
    const baseR = 125 + Math.sin(this.time * 3.5) * 6;

    ctx.save();
    // Glowing active aura
    ctx.strokeStyle = bright;
    ctx.lineWidth = 2.5;
    ctx.globalAlpha = 0.75 + Math.sin(this.time * 4) * 0.2;
    ctx.beginPath();
    ctx.arc(cx, cy, baseR + 25, 0, Math.PI * 2);
    ctx.stroke();

    // Segmented ring
    const count = 12;
    for (let i = 0; i < count; i++) {
      const start = (i * Math.PI * 2) / count + this.time * 0.6;
      const end = start + Math.PI / count;
      ctx.beginPath();
      ctx.arc(cx, cy, baseR, start, end);
      ctx.stroke();
    }
    ctx.restore();
  }

  // ── SPEAKING STATE: Radial audio equalizer bars oscillating in rhythm with live FFT ──────
  renderSpeakingState(ctx, primary, bright) {
    const cx = this.centerX;
    const cy = this.centerY;
    const baseR = 110;
    const bars = 64;
    const bands = this.spectrumBands;

    ctx.save();
    for (let i = 0; i < bars; i++) {
      const angle = (i / bars) * Math.PI * 2 + this.time * 0.1;

      // Map 64 visual bars across 16 FFT frequency bands with acoustic energy
      const bandIdx = Math.floor((i % 32) / 2);
      const bandVal = (bands && bands[bandIdx] !== undefined) ? bands[bandIdx] : this.audioEnergy;
      const barLen = 10 + Math.max(0, bandVal * 95) + (this.audioEnergy * 30);

      const x1 = cx + Math.cos(angle) * baseR;
      const y1 = cy + Math.sin(angle) * baseR;
      const x2 = cx + Math.cos(angle) * (baseR + barLen);
      const y2 = cy + Math.sin(angle) * (baseR + barLen);

      ctx.strokeStyle = i % 2 === 0 ? bright : primary;
      ctx.lineWidth = 3;
      ctx.globalAlpha = 0.85;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }

    // Pulsing speech core driven by real-time audio energy
    const coreR = baseR * 0.7 + (this.audioEnergy * 18);
    ctx.strokeStyle = bright;
    ctx.lineWidth = 2.5;
    ctx.globalAlpha = 0.9;
    ctx.beginPath();
    ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();
  }

  // ── ERROR STATE: Crimson emergency containment & chromatic aberration ─────
  renderErrorState(ctx) {
    const cx = this.centerX;
    const cy = this.centerY;
    const baseR = 130 + Math.sin(this.time * 20) * 8; // Rapid jitter

    ctx.save();
    ctx.strokeStyle = '#ff3344';
    ctx.lineWidth = 4;
    ctx.globalAlpha = 0.9;

    // Hexagonal warning containment
    ctx.beginPath();
    for (let i = 0; i < 6; i++) {
      const angle = (i * Math.PI) / 3;
      const x = cx + Math.cos(angle) * baseR;
      const y = cy + Math.sin(angle) * baseR;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.closePath();
    ctx.stroke();

    // Red warning pulse fill
    ctx.fillStyle = 'rgba(255, 51, 68, 0.2)';
    ctx.fill();
    ctx.restore();
  }
}
