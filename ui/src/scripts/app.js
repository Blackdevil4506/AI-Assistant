/**
 * app.js
 * ──────
 * Main coordinator for J.A.R.V.I.S. Desktop HUD.
 * Bridges WebSocket stream to Visualizer, Terminal, Settings,
 * Hardware Status Bar, and Fullscreen Overlay.
 */

import { HUDVisualizer } from './visualizer.js';
import { JarvisWSClient } from './ws_client.js';
import { HUDTerminal } from './terminal.js';
import { HUDSettings } from './settings.js';

document.addEventListener('DOMContentLoaded', () => {
  // Determine API and WS hosts
  const isLocal = window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1';
  const apiHost = isLocal ? window.location.hostname : 'localhost';
  const apiBase = `http://${apiHost}:8765`;
  const wsUrl = `ws://${apiHost}:8765/ws`;

  // 1. Initialize Subsystems
  const visualizer = new HUDVisualizer('visualizerCanvas');
  const wsClient = new JarvisWSClient(wsUrl);
  const terminal = new HUDTerminal(wsClient);
  const settings = new HUDSettings(apiBase);

  // Status Bar Elements
  const ramVal = document.getElementById('ramVal');
  const ramFill = document.getElementById('ramFill');
  const batteryVal = document.getElementById('batteryVal');
  const batteryFill = document.getElementById('batteryFill');
  const modeVal = document.getElementById('pipelineModeVal');
  const btnFullscreen = document.getElementById('btnToggleFullscreen');

  // 2. Wire WebSocket Events to Visualizer & Terminal
  wsClient.on('welcome', (data) => {
    const initialState = data.state || 'idle';
    visualizer.setState(initialState, 'Neural uplink established.');
    if (modeVal) modeVal.innerText = initialState.toUpperCase();
    terminal.addMessage('system', `Connected to JARVIS Core (ID: ${data.client_id || 'LOCAL'}).`);
  });

  // Pipeline state changes: listening, thinking, speaking, idle
  wsClient.on('pipeline.state', (data) => {
    const state = data.state || 'idle';
    visualizer.setState(state);
    if (modeVal) modeVal.innerText = state.toUpperCase();
  });

  // Live transcript
  wsClient.on('pipeline.transcript', (data) => {
    if (data.text) {
      visualizer.setState('listening', `STT: "${data.text}"`);
    }
  });

  // Agent thinking
  wsClient.on('agent.thinking', (data) => {
    visualizer.setState('thinking', data.action || 'Analyzing directive...');
    if (modeVal) modeVal.innerText = 'THINKING';
  });

  // Agent response
  wsClient.on('agent.response', (data) => {
    if (data.text) {
      visualizer.setState('speaking', 'Vocalizing response.');
      visualizer.setAudioEnergy(0.85);
      terminal.addMessage('jarvis', data.text);
      if (modeVal) modeVal.innerText = 'SPEAKING';
    }
  });

  // Tool executions
  wsClient.on('agent.tool_calls', (data) => {
    const calls = data.tools || [];
    const names = calls.map((c) => (typeof c === 'string' ? c : c.name || 'tool')).join(', ');
    terminal.addMessage('system', `Executing tool: ${names}`, 'TOOL');
  });

  // Safety confirmation required
  wsClient.on('agent.confirm_required', (data) => {
    visualizer.setState('thinking', 'Awaiting safety confirmation.');
    terminal.showConfirmation(data.action_id, data.description);
  });

  // TTS End -> transition to follow-up or idle handled by pipeline.state / follow_up
  wsClient.on('pipeline.tts_end', () => {
    // If follow_up not active, visualizer will receive pipeline.state event
    // Keep fallback in case no state arrives
  });

  // Phase 10.2.18: Live audio spectrum bands from VoicePipeline (max 30 FPS)
  wsClient.on('pipeline.audio_spectrum', (data) => {
    if (data && Array.isArray(data.bands)) {
      visualizer.setSpectrumBands(data.bands);
    }
    if (data && typeof data.rms === 'number') {
      visualizer.setAudioEnergy(data.rms);
    }
  });

  // Phase 10.2.18: Live audio energy telemetry
  wsClient.on('pipeline.audio_energy', (data) => {
    if (data && typeof data.energy === 'number') {
      visualizer.setAudioEnergy(data.energy);
    }
  });

  // Phase 10.2.18: Conversational follow-up dwell events
  wsClient.on('pipeline.follow_up_start', (data) => {
    visualizer.setState('follow_up', 'Listening for follow-up...');
    if (modeVal) modeVal.innerText = 'FOLLOW_UP';
  });

  wsClient.on('pipeline.follow_up_end', () => {
    visualizer.setState('idle', 'Monitoring environment.');
    if (modeVal) modeVal.innerText = 'IDLE';
  });

  // Phase 10.2.18: Barge-in interruption feedback
  wsClient.on('pipeline.barge_in', (data) => {
    visualizer.setState('listening', `Interrupted (${data.reason || 'barge-in'}).`);
    if (modeVal) modeVal.innerText = 'LISTENING';
  });

  // System alerts / errors
  wsClient.on('system.alert', (data) => {
    if (data.level === 'error') {
      visualizer.setState('error', data.message || 'System fault detected.');
    }
    terminal.addMessage('system', data.message || 'System alert', 'ALERT');
  });

  // Phase 7: Proactivity alerts
  wsClient.on('proactivity.alert', (data) => {
    const alert = data.alert || {};
    const imp = alert.importance || data.importance || 'NORMAL';
    if (imp === 'CRITICAL') {
      visualizer.setState('error', data.message || alert.message || 'Critical alert');
    }
    terminal.addMessage('jarvis', `[${imp}] ${data.message || alert.message || data.title}`, 'PROACTIVE');
  });

  // Phase 7: Security co-pilot findings
  wsClient.on('security.finding', (data) => {
    const finding = data.finding || {};
    const lvl = data.threat_level || finding.threat_level || 'LOW';
    terminal.addMessage('system', `[SECURITY ${lvl}] ${data.title || finding.title}: ${finding.description || ''}`, 'SECURITY');
  });

  // Phase 7: Personal Activity notifications
  wsClient.on('activity.event', (data) => {
    terminal.addMessage('system', `[${(data.provider || 'ACTIVITY').toUpperCase()}] ${data.title}: ${data.content || ''}`, 'ACTIVITY');
  });

  // Real-time hardware telemetry
  wsClient.on('system.stats', (data) => {
    updateSystemStats(data);
  });

  function updateSystemStats(stats) {
    if (!stats) return;

    // RAM stats
    if (stats.ram) {
      const { used_gb, total_gb, percent } = stats.ram;
      if (ramVal) ramVal.innerText = `${used_gb} GB / ${total_gb} GB (${percent}%)`;
      if (ramFill) ramFill.style.width = `${Math.min(100, Math.max(0, percent))}%`;
    }

    // Battery stats
    if (stats.battery) {
      const { percent, power_plugged, has_battery } = stats.battery;
      if (batteryVal) {
        if (!has_battery) {
          batteryVal.innerText = 'A/C POWER';
        } else {
          batteryVal.innerText = `${Math.round(percent)}% ${power_plugged ? '(CHARGING)' : ''}`;
        }
      }
      if (batteryFill) {
        const fillP = has_battery && percent !== null ? percent : 100;
        batteryFill.style.width = `${Math.min(100, Math.max(0, fillP))}%`;
      }
    }

    // Mode
    if (stats.mode && modeVal) {
      modeVal.innerText = String(stats.mode).toUpperCase();
    }
  }

  // 3. Fallback Periodic REST Polling for telemetry if WS is disconnected
  setInterval(async () => {
    if (!wsClient.connected) {
      try {
        const res = await fetch(`${apiBase}/api/system/metrics`);
        if (res.ok) {
          const metrics = await res.json();
          updateSystemStats(metrics);
        }
      } catch {
        // Offline
      }
    }
  }, 6000);

  // 4. Fullscreen Overlay Mode (F11 & ESC)
  function toggleFullscreenOverlay() {
    if (!document.fullscreenElement) {
      document.documentElement.requestFullscreen().catch(() => {});
      document.body.classList.add('overlay-active');
    } else {
      if (document.exitFullscreen) {
        document.exitFullscreen().catch(() => {});
      }
      document.body.classList.remove('overlay-active');
    }
  }

  if (btnFullscreen) {
    btnFullscreen.addEventListener('click', toggleFullscreenOverlay);
  }

  document.addEventListener('fullscreenchange', () => {
    if (!document.fullscreenElement) {
      document.body.classList.remove('overlay-active');
    } else {
      document.body.classList.add('overlay-active');
    }
  });

  // 5. Global Hotkeys: Ctrl+K / Escape / F11
  document.addEventListener('keydown', (e) => {
    // Ctrl+K: Toggle terminal
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      terminal.toggle();
    }
    // Escape: Close panels or exit overlay
    if (e.key === 'Escape') {
      let closedPanel = false;
      if (terminal.panel.classList.contains('active')) {
        terminal.close();
        closedPanel = true;
      }
      if (settings.panel.classList.contains('active')) {
        settings.close();
        closedPanel = true;
      }
      if (!closedPanel && document.fullscreenElement) {
        document.exitFullscreen().catch(() => {});
      }
    }
  });
});
