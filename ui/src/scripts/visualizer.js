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

    this.state = 'idle'; // 'idle' | 'listening' | 'thinking' | 'speaking' | 'error'
    this.time = 0;
    this.audioEnergy = 0.2; // Simulated or live audio intensity [0..1]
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
    this.audioEnergy = Math.max(0.05, Math.min(1.0, val));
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

  // ── IDLE STATE: Gentle breathing reactor core + harmonic wave ──────────────
  renderIdleState(ctx, primary, bright) {
    const cx = this.centerX;
    const cy = this.centerY;
    const baseR = 120 + Math.sin(this.time * 1.5) * 8;

    // Outer subtle ring
    ctx.save();
    ctx.strokeStyle = primary;
    ctx.lineWidth = 1.5;
    ctx.globalAlpha = 0.4;
    ctx.beginPath();
    ctx.arc(cx, cy, baseR + 40, 0, Math.PI * 2);
    ctx.stroke();

    // Arc segments
    ctx.globalAlpha = 0.7;
    ctx.lineWidth = 3;
    const count = 8;
    for (let i = 0; i < count; i++) {
      const start = (i * Math.PI * 2) / count + this.time * 0.2;
      const end = start + Math.PI / count;
      ctx.beginPath();
      ctx.arc(cx, cy, baseR, start, end);
      ctx.stroke();
    }

    // Core glow
    const grad = ctx.createRadialGradient(cx, cy, 10, cx, cy, baseR * 0.7);
    grad.addColorStop(0, bright);
    grad.addColorStop(0.5, primary);
    grad.addColorStop(1, 'transparent');
    ctx.fillStyle = grad;
    ctx.globalAlpha = 0.35 + Math.sin(this.time * 2) * 0.1;
    ctx.beginPath();
    ctx.arc(cx, cy, baseR * 0.7, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  // ── LISTENING STATE: High sensitivity sonic ripples & acoustic arcs ────────
  renderListeningState(ctx, primary, bright) {
    const cx = this.centerX;
    const cy = this.centerY;
    const baseR = 130;

    ctx.save();
    // Radiating sound rings
    for (let r = 0; r < 4; r++) {
      const radius = baseR + ((this.time * 80 + r * 50) % 180);
      const alpha = Math.max(0, 1 - (radius - baseR) / 180);
      ctx.strokeStyle = bright;
      ctx.lineWidth = 2;
      ctx.globalAlpha = alpha * 0.6;
      ctx.beginPath();
      ctx.arc(cx, cy, radius, 0, Math.PI * 2);
      ctx.stroke();
    }

    // High-frequency circular waveform
    ctx.strokeStyle = primary;
    ctx.lineWidth = 3;
    ctx.globalAlpha = 0.9;
    ctx.beginPath();
    const points = 120;
    for (let i = 0; i <= points; i++) {
      const angle = (i / points) * Math.PI * 2;
      const noise = Math.sin(angle * 12 + this.time * 8) * 14 * this.audioEnergy;
      const r = baseR + noise;
      const x = cx + Math.cos(angle) * r;
      const y = cy + Math.sin(angle) * r;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.closePath();
    ctx.stroke();
    ctx.restore();
  }

  // ── THINKING STATE: Rotating orbital calculation rings with data dots ──────
  renderThinkingState(ctx, primary, bright) {
    const cx = this.centerX;
    const cy = this.centerY;
    const baseR = 140;

    ctx.save();
    // Fast rotating segmented dial
    this.rotationAngle += 0.03;
    ctx.strokeStyle = bright;
    ctx.lineWidth = 4;
    ctx.globalAlpha = 0.8;

    for (let i = 0; i < 6; i++) {
      const start = (i * Math.PI * 2) / 6 + this.rotationAngle;
      const end = start + Math.PI / 12;
      ctx.beginPath();
      ctx.arc(cx, cy, baseR, start, end);
      ctx.stroke();
    }

    // Counter-rotating inner ring with ticker marks
    ctx.strokeStyle = primary;
    ctx.lineWidth = 2;
    ctx.globalAlpha = 0.5;
    const innerR = baseR - 35;
    const ticks = 36;
    for (let i = 0; i < ticks; i++) {
      const angle = (i * Math.PI * 2) / ticks - this.rotationAngle * 0.8;
      const x1 = cx + Math.cos(angle) * (innerR - 6);
      const y1 = cy + Math.sin(angle) * (innerR - 6);
      const x2 = cx + Math.cos(angle) * (innerR + 6);
      const y2 = cy + Math.sin(angle) * (innerR + 6);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
    }

    // Orbiting particle points
    const pCount = 5;
    for (let p = 0; p < pCount; p++) {
      const pAngle = this.rotationAngle * 1.5 + (p * Math.PI * 2) / pCount;
      const pr = baseR + 25;
      const px = cx + Math.cos(pAngle) * pr;
      const py = cy + Math.sin(pAngle) * pr;
      ctx.fillStyle = bright;
      ctx.globalAlpha = 0.9;
      ctx.beginPath();
      ctx.arc(px, py, 4, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }

  // ── SPEAKING STATE: Radial audio equalizer bars oscillating in rhythm ──────
  renderSpeakingState(ctx, primary, bright) {
    const cx = this.centerX;
    const cy = this.centerY;
    const baseR = 110;
    const bars = 64;

    ctx.save();
    for (let i = 0; i < bars; i++) {
      const angle = (i / bars) * Math.PI * 2 + this.time * 0.1;
      // Synthesize rhythmic speech energy
      const freq = Math.sin(i * 0.6 + this.time * 10) * Math.cos(i * 0.3 - this.time * 6);
      const barLen = 15 + Math.abs(freq) * 70 * this.audioEnergy;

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

    // Pulsing speech core
    const coreR = baseR * 0.7 + Math.sin(this.time * 12) * 6;
    ctx.strokeStyle = bright;
    ctx.lineWidth = 2;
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
