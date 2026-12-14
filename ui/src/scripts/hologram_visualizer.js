/**
 * hologram_visualizer.js
 * ──────────────────────
 * Dedicated visual abstraction component for the JARVIS hologram.
 * Bridges runtime PresenceStateManager and VoicePipeline telemetry
 * to the embedded jarvis-core.html Three.js particle hologram.
 *
 * Implements the standard Visualizer contract:
 *  - setState(newState, subtext)
 *  - setAudioEnergy(val)
 *  - setSpectrumBands(bands)
 *  - resize()
 *  - start()
 *  - stop()
 */

export class HologramVisualizer {
  /**
   * @param {string} containerId - Element ID for the hologram container or iframe
   * @param {string} iframeSrc - URL/path to jarvis-core.html
   */
  constructor(containerId = 'hologramFrame', iframeSrc = './jarvis-core.html?embed=1') {
    this.iframe = document.getElementById(containerId);
    this.iframeSrc = iframeSrc;
    this.state = 'idle'; // 'idle' | 'listening' | 'thinking' | 'speaking' | 'follow_up' | 'error'
    this.audioEnergy = 0.08;
    this.spectrumBands = new Array(16).fill(0.0);
    this.isLoaded = false;
    this.pendingCommands = [];

    if (!this.iframe) {
      console.warn(`[HologramVisualizer] Target element #${containerId} not found.`);
      return;
    }

    // Bind frame load event
    this.iframe.addEventListener('load', () => {
      this.isLoaded = true;
      console.log('[HologramVisualizer] jarvis-core.html frame loaded.');
      // Flush queued state
      this.syncStateToHologram(this.state);
      this.syncAmplitudeToHologram(this.audioEnergy);
    });

    // Label references in outer HUD
    this.labelEl = document.getElementById('hudStateLabel');
    this.subtextEl = document.getElementById('hudStateSubtext');

    // Initial resize listener
    window.addEventListener('resize', () => this.resize());
  }

  /**
   * Map outer HUD states to jarvis-core.html internal states:
   *   idle, standby -> 'idle'
   *   listening, follow_up -> 'listening'
   *   thinking -> 'thinking' (dedicated thinking state with subtle low pulse)
   *   speaking -> 'speaking'
   *   error -> 'idle'
   */
  mapToHologramState(state) {
    const s = (state || 'idle').toLowerCase();
    switch (s) {
      case 'speaking':
        return 'speaking';
      case 'listening':
      case 'follow_up':
        return 'listening';
      case 'thinking':
        return 'thinking';
      case 'idle':
      case 'standby':
      case 'error':
      default:
        return 'idle';
    }
  }

  setState(newState, subtext = '') {
    this.state = (newState || 'idle').toLowerCase();

    // Update outer HUD textual labels
    if (this.labelEl) {
      this.labelEl.innerText = this.state.toUpperCase();
      if (this.state === 'error') {
        this.labelEl.style.color = 'var(--theme-danger)';
      } else {
        this.labelEl.style.color = 'var(--theme-primary-bright)';
      }
    }
    if (this.subtextEl && subtext) {
      this.subtextEl.innerText = subtext;
    }

    const holoState = this.mapToHologramState(this.state);
    this.syncStateToHologram(holoState);

    // Apply specific amplitude behavior based on state
    if (holoState === 'thinking') {
      // Dedicated subtle steady low visual pulse ~0.2 (does not look like speech)
      this.syncAmplitudeToHologram(0.2);
    } else if (holoState === 'idle') {
      this.syncAmplitudeToHologram(0.0);
    } else if (holoState === 'listening') {
      this.syncAmplitudeToHologram(0.0);
    } else if (holoState === 'speaking') {
      this.syncAmplitudeToHologram(this.audioEnergy);
    }
  }

  setAudioEnergy(val) {
    this.audioEnergy = Math.max(0.02, Math.min(1.0, val));
    // If speaking, push live audio energy as amplitude to the hologram
    if (this.state === 'speaking') {
      this.syncAmplitudeToHologram(this.audioEnergy);
    } else if (this.state === 'thinking') {
      // Maintain steady low thinking pulse
      this.syncAmplitudeToHologram(0.2);
    } else {
      this.syncAmplitudeToHologram(0.0);
    }
  }

  setSpectrumBands(bands) {
    if (Array.isArray(bands) && bands.length > 0) {
      this.spectrumBands = bands;
      // Derive weighted speech amplitude from vocal frequency bands (bands 2..8)
      if (this.state === 'speaking') {
        let vocalSum = 0;
        const count = Math.min(8, bands.length);
        for (let i = 2; i < count; i++) {
          vocalSum += bands[i] || 0;
        }
        const vocalAmp = Math.max(this.audioEnergy, vocalSum / (count - 2));
        this.syncAmplitudeToHologram(vocalAmp);
      }
    }
  }

  syncStateToHologram(holoState) {
    // 1. Direct window call if same-origin frame window is accessible
    try {
      if (this.iframe && this.iframe.contentWindow && this.iframe.contentWindow.JARVIS) {
        this.iframe.contentWindow.JARVIS.setState(holoState);
        return;
      }
    } catch {
      // Cross-origin fallback
    }

    // 2. postMessage fallback
    if (this.iframe && this.iframe.contentWindow) {
      this.iframe.contentWindow.postMessage({ type: 'JARVIS_STATE', state: holoState }, '*');
    }
  }

  syncAmplitudeToHologram(amp) {
    try {
      if (this.iframe && this.iframe.contentWindow && this.iframe.contentWindow.JARVIS) {
        this.iframe.contentWindow.JARVIS.setAmplitude(amp);
        return;
      }
    } catch {
      // Cross-origin fallback
    }

    if (this.iframe && this.iframe.contentWindow) {
      this.iframe.contentWindow.postMessage({ type: 'JARVIS_AMPLITUDE', amplitude: amp }, '*');
    }
  }

  resize() {
    // Trigger internal resize on hologram window
    try {
      if (this.iframe && this.iframe.contentWindow) {
        this.iframe.contentWindow.dispatchEvent(new Event('resize'));
      }
    } catch {
      // Cross-origin fallback
    }
  }

  start() {
    // Hologram tick runs inside iframe requestAnimationFrame
  }

  stop() {
    this.syncAmplitudeToHologram(0);
    this.syncStateToHologram('idle');
  }
}
