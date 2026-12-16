/**
 * app.js
 * ──────
 * Main coordinator for J.A.R.V.I.S. Desktop HUD.
 * Bridges WebSocket stream to Visualizer, Terminal, Settings,
 * Hardware Status Bar, and Fullscreen Overlay.
 */

import { HologramVisualizer } from './hologram_visualizer.js';
import { JarvisWSClient } from './ws_client.js';
import { HUDTerminal } from './terminal.js';
import { HUDSettings } from './settings.js';

document.addEventListener('DOMContentLoaded', () => {
  // Determine API and WS hosts
  const isLocal = window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1';
  const apiHost = isLocal ? window.location.hostname : 'localhost';
  const apiBase = `http://${apiHost}:8765`;
  const wsUrl = `ws://${apiHost}:8765/ws`;

  // 1. Initialize Subsystems (Phase 10.2.21 Hologram Visualizer)
  const visualizer = new HologramVisualizer();
  window.__JARVIS_VISUALIZER__ = visualizer;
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
  let lastTranscribedText = '';
  wsClient.on('pipeline.state', (data) => {
    const state = data.state || 'idle';
    visualizer.setState(state);
    if (modeVal) modeVal.innerText = state.toUpperCase();
    // Scope transcript deduplication to turn/state lifecycle
    if (state === 'idle' || state === 'speaking' || state === 'follow_up') {
      lastTranscribedText = '';
    }
  });

  // Live transcript: sync to hologram subtext and push spoken input to terminal history
  wsClient.on('pipeline.transcript', (data) => {
    if (data.text) {
      const cleanText = data.text.trim();
      visualizer.setState('listening', `STT: "${cleanText}"`);
      // Only append if not a duplicate of immediate previous transcript in current turn
      if (cleanText && cleanText !== lastTranscribedText) {
        lastTranscribedText = cleanText;
        terminal.addMessage('user', cleanText);
      }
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

  // Tool executions telemetry
  wsClient.on('agent.tool_calls', (data) => {
    const rawCalls = data.tools || data.calls || [];
    const calls = Array.isArray(rawCalls) ? rawCalls : [rawCalls];
    const names = calls.map((c) => {
      if (typeof c === 'string') return c;
      if (c && typeof c.name === 'string') return c.name;
      if (c && c.function && typeof c.function.name === 'string') return c.function.name;
      return 'tool';
    });
    const toolSummary = names.length > 0 ? names.join(', ') : 'runtime_tool';
    
    // Update HUD subtext concisely
    const subtextEl = document.getElementById('hudStateSubtext');
    if (subtextEl) {
      subtextEl.innerText = `EXECUTING: ${toolSummary}`;
    }
    terminal.addMessage('system', `EXECUTING: ${toolSummary}`, 'TOOL');
  });

  // Safety confirmation required
  wsClient.on('agent.confirm_required', (data) => {
    visualizer.setState('thinking', 'Awaiting safety confirmation.');
    terminal.showConfirmation(data.action_id, data.description);
  });

  // TTS End -> transition to follow-up or idle immediately without lag
  wsClient.on('pipeline.tts_end', () => {
    visualizer.setAudioEnergy(0.0);
  });

  // Pipeline on-hold state
  wsClient.on('pipeline.on_hold', (data) => {
    visualizer.setState('on_hold', data?.reason || 'System on hold.');
    if (modeVal) modeVal.innerText = 'ON_HOLD';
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

  // Conversational follow-up dwell events
  wsClient.on('pipeline.follow_up_start', (data) => {
    visualizer.setState('follow_up', 'AWAITING FOLLOW-UP...');
    if (modeVal) modeVal.innerText = 'FOLLOW_UP';
  });

  wsClient.on('pipeline.follow_up_end', () => {
    visualizer.setState('idle', 'Monitoring environment.');
    if (modeVal) modeVal.innerText = 'IDLE';
  });

  // Full-duplex barge-in interruption feedback
  wsClient.on('pipeline.barge_in', (data) => {
    visualizer.setState('listening', `Interrupted (${data.reason || 'barge-in'}).`);
    visualizer.setAudioEnergy(0.0);
    terminal.addMessage('system', `[Interrupted (${data.reason || 'barge-in'})]`, 'INTERRUPT');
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

  // Phase 10.2.20: Dual-Mode Presence Events
  const workspaceBadge = document.getElementById('hudWorkspaceBadge');
  const workspaceLabel = document.getElementById('hudWorkspaceLabel');
  const missionTracker = document.getElementById('hudMissionTracker');
  const missionId = document.getElementById('hudMissionId');
  const missionObjective = document.getElementById('hudMissionObjective');
  const missionStep = document.getElementById('hudMissionStep');
  const missionProgressFill = document.getElementById('hudMissionProgressFill');

  wsClient.on('presence.mode_changed', (data) => {
    const toMode = data.to_mode || data.mode;
    if (toMode === 'full_presence') {
      applyFullscreenOverlay(true);
      visualizer.setState('idle', 'Immersive full presence engaged.');
      if (modeVal) modeVal.innerText = 'FULL_PRESENCE';
    } else if (toMode === 'normal_presence') {
      applyFullscreenOverlay(false);
      visualizer.setState('idle', 'Normal desktop presence active.');
      if (modeVal) modeVal.innerText = 'NORMAL_PRESENCE';
    }
  });

  wsClient.on('presence.state', (data) => {
    if (data.mode === 'full_presence') {
      applyFullscreenOverlay(true);
    } else if (data.mode === 'normal_presence') {
      applyFullscreenOverlay(false);
    }
  });

  // Phase 10.2.20: Situational Workspace Co-Pilot Telemetry
  wsClient.on('situational.delta', (data) => {
    if (data && (data.focused_app || data.window_title)) {
      const app = data.focused_app || 'WORKSPACE';
      const win = data.window_title ? ` : ${data.window_title.substring(0, 30)}` : '';
      if (workspaceLabel) workspaceLabel.innerText = `${app}${win}`.toUpperCase();
      if (workspaceBadge) {
        workspaceBadge.style.display = 'flex';
        clearTimeout(workspaceBadge._hideTimeout);
        workspaceBadge._hideTimeout = setTimeout(() => {
          workspaceBadge.style.display = 'none';
        }, 8000);
      }
    }
  });

  // Phase 10.2.20: Autonomous Mission Visual Telemetry
  wsClient.on('mission.started', (data) => {
    if (missionTracker) {
      missionTracker.style.display = 'block';
      if (missionId) missionId.innerText = `MISSION: ${(data.mission_id || 'ACTIVE').toUpperCase().substring(0, 15)}`;
      if (missionObjective) missionObjective.innerText = data.objective || 'Executing autonomous mission...';
      if (missionStep) missionStep.innerText = `Total Steps: ${data.total_steps || 1}`;
      if (missionProgressFill) missionProgressFill.style.width = '5%';
    }
    terminal.addMessage('system', `Mission started: ${data.objective || data.mission_id}`, 'MISSION');
  });

  wsClient.on('mission.step.start', (data) => {
    if (missionTracker) {
      missionTracker.style.display = 'block';
      if (missionStep) missionStep.innerText = `Step ${data.step_index || 1}/${data.total_steps || '?'}: ${data.tool_name || 'Running'}`;
      const total = data.total_steps || 1;
      const idx = data.step_index || 1;
      const pct = Math.min(95, Math.round(((idx - 0.5) / total) * 100));
      if (missionProgressFill) missionProgressFill.style.width = `${pct}%`;
    }
  });

  wsClient.on('mission.step.complete', (data) => {
    if (missionTracker) {
      const total = data.total_steps || 1;
      const idx = data.step_index || 1;
      const pct = Math.min(100, Math.round((idx / total) * 100));
      if (missionProgressFill) missionProgressFill.style.width = `${pct}%`;
    }
  });

  wsClient.on('mission.completed', (data) => {
    if (missionTracker) {
      if (missionStep) missionStep.innerText = 'Mission Completed Successfully.';
      if (missionProgressFill) missionProgressFill.style.width = '100%';
      setTimeout(() => {
        missionTracker.style.display = 'none';
      }, 5000);
    }
    terminal.addMessage('system', `Mission complete: ${data.mission_id || ''}`, 'MISSION');
  });

  wsClient.on('mission.failed', (data) => {
    if (missionTracker) {
      if (missionStep) missionStep.innerText = `Failed: ${data.error || 'Unknown error'}`;
      setTimeout(() => {
        missionTracker.style.display = 'none';
      }, 7000);
    }
    terminal.addMessage('system', `Mission failed: ${data.error || ''}`, 'ALERT');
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

    // CPU (shown only when the backend reports it)
    const cpuRaw = typeof stats.cpu === 'number' ? stats.cpu : (stats.cpu?.percent ?? stats.cpu_percent);
    if (typeof cpuRaw === 'number') {
      const cpuMetric = document.getElementById('cpuMetric');
      if (cpuMetric) cpuMetric.style.display = 'flex';
      const cpuVal = document.getElementById('cpuVal');
      const cpuFill = document.getElementById('cpuFill');
      if (cpuVal) cpuVal.innerText = `${Math.round(cpuRaw)}%`;
      if (cpuFill) cpuFill.style.width = `${Math.min(100, Math.max(0, cpuRaw))}%`;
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

  // 4. Fullscreen Overlay Mode (F11 & ESC & Presence State)
  async function applyFullscreenOverlay(active) {
    // Check if running inside Tauri v2 desktop shell
    let tauriHandled = false;
    try {
      if (window.__TAURI_INTERNALS__ || window.__TAURI__) {
        const { getCurrentWindow } = await import('@tauri-apps/api/window');
        const win = getCurrentWindow();
        if (win && typeof win.setFullscreen === 'function') {
          await win.setFullscreen(active);
          tauriHandled = true;
        }
      }
    } catch (err) {
      console.debug('[HUD] Tauri window setFullscreen fallback:', err);
    }

    if (active) {
      if (!tauriHandled && !document.fullscreenElement && document.documentElement.requestFullscreen) {
        document.documentElement.requestFullscreen().catch(() => {});
      }
      document.body.classList.add('overlay-active');
    } else {
      if (!tauriHandled && document.fullscreenElement && document.exitFullscreen) {
        document.exitFullscreen().catch(() => {});
      }
      document.body.classList.remove('overlay-active');
    }
  }

  function toggleFullscreenOverlay() {
    if (!document.fullscreenElement) {
      applyFullscreenOverlay(true);
    } else {
      applyFullscreenOverlay(false);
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

  // 4b. Orb controls: hand gestures, view, zoom, standalone app window
  const byId = (id) => document.getElementById(id);
  byId('btnGestures')?.addEventListener('click', () => void visualizer.toggleGestures());
  byId('btnResetView')?.addEventListener('click', () => visualizer.resetView());
  byId('btnZoomIn')?.addEventListener('click', () => visualizer.zoomIn());
  byId('btnZoomOut')?.addEventListener('click', () => visualizer.zoomOut());

  // Popovers (Themes / Orb states): one open at a time, close on outside click / Esc
  const popovers = [['btnThemes', 'themesPopover'], ['btnOrbMenu', 'orbPopover']]
    .map(([b, p]) => [byId(b), byId(p)]).filter(([b, p]) => b && p);
  const closePopovers = (except) => popovers.forEach(([, p]) => {
    if (p !== except) { p.classList.remove('open'); p.setAttribute('aria-hidden', 'true'); }
  });
  popovers.forEach(([btn, pop]) => btn.addEventListener('click', (e) => {
    e.stopPropagation();
    closePopovers(pop);
    const open = pop.classList.toggle('open');
    pop.setAttribute('aria-hidden', String(!open));
  }));
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.popover')) closePopovers();
  });
  document.querySelectorAll('.theme-btn').forEach((b) => b.addEventListener('click', closePopovers.bind(null, null)));
  document.querySelectorAll('[data-orb-state]').forEach((b) => b.addEventListener('click', () => {
    visualizer.setState(b.dataset.orbState, 'Manual orb preview.');
    if (modeVal) modeVal.innerText = b.dataset.orbState.toUpperCase();
  }));

  // Immersive overlay: chrome fades out and wakes briefly on mouse movement
  let awakeTimer = 0;
  document.addEventListener('mousemove', () => {
    if (!document.body.classList.contains('overlay-active')) return;
    document.body.classList.add('ui-awake');
    clearTimeout(awakeTimer);
    awakeTimer = setTimeout(() => document.body.classList.remove('ui-awake'), 2800);
  });

  // 5. Global Hotkeys: Ctrl+K / Escape / F11 / G R + -
  document.addEventListener('keydown', (e) => {
    const t = e.target;
    const typing = t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable);
    if (!typing && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const k = e.key.toLowerCase();
      if (k === 'g') void visualizer.toggleGestures();
      else if (k === 'r') visualizer.resetView();
      else if (k === '+' || k === '=') visualizer.zoomIn();
      else if (k === '-' || k === '_') visualizer.zoomOut();
    }
    // Ctrl+K: Toggle terminal
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      terminal.toggle();
    }
    // Escape: Close panels or exit overlay
    if (e.key === 'Escape') {
      closePopovers();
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
        applyFullscreenOverlay(false);
      }
    }
  });
});
