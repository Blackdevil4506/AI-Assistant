/**
 * ws_client.js
 * ────────────
 * Resilient WebSocket client for the JARVIS HUD.
 * Connects to ws://localhost:8765/ws with heartbeat, latency metrics,
 * exponential reconnection backoff, and event dispatching.
 */

export class JarvisWSClient {
  constructor(url = 'ws://localhost:8765/ws') {
    this.url = url;
    this.ws = null;
    this.connected = false;
    this.clientId = null;
    this.reconnectAttempts = 0;
    this.maxReconnectAttempts = 30;
    this.reconnectTimer = null;
    this.pingInterval = null;
    this.lastPingTs = 0;

    // Subscribed event callbacks: Map<string, Set<Function>>
    this.listeners = new Map();

    this.connect();
  }

  on(eventType, callback) {
    if (!this.listeners.has(eventType)) {
      this.listeners.set(eventType, new Set());
    }
    this.listeners.get(eventType).add(callback);
  }

  off(eventType, callback) {
    if (this.listeners.has(eventType)) {
      this.listeners.get(eventType).delete(callback);
    }
  }

  emit(eventType, data) {
    const handlers = this.listeners.get(eventType);
    if (handlers) {
      handlers.forEach((fn) => {
        try {
          fn(data);
        } catch (err) {
          console.error(`[WS Error in handler for ${eventType}]:`, err);
        }
      });
    }
  }

  connect() {
    if (this.ws && (this.ws.readyState === WebSocket.CONNECTING || this.ws.readyState === WebSocket.OPEN)) {
      return;
    }

    const connTag = document.getElementById('wsConnTag');
    if (connTag) connTag.innerText = 'LINK: CONNECTING';

    try {
      this.ws = new WebSocket(`${this.url}?label=desktop-hud`);
    } catch (err) {
      this.handleClose();
      return;
    }

    this.ws.onopen = () => {
      this.connected = true;
      this.reconnectAttempts = 0;
      if (connTag) {
        connTag.innerText = 'LINK: ONLINE';
        connTag.style.color = 'var(--theme-primary)';
      }
      this.emit('connection', { status: 'open' });
      this.startHeartbeat();
    };

    this.ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        this.handleMessage(msg);
      } catch (e) {
        console.warn('[WS Malformed message]:', event.data);
      }
    };

    this.ws.onclose = () => {
      this.handleClose();
    };

    this.ws.onerror = (err) => {
      console.warn('[WS Error]:', err);
      // onerror is followed by onclose
    };
  }

  handleClose() {
    this.connected = false;
    this.stopHeartbeat();
    const connTag = document.getElementById('wsConnTag');
    if (connTag) {
      connTag.innerText = 'LINK: OFFLINE';
      connTag.style.color = 'var(--theme-danger)';
    }

    const pingVal = document.getElementById('pingVal');
    if (pingVal) pingVal.innerText = '-- ms';

    this.emit('connection', { status: 'closed' });

    // Schedule reconnect with exponential backoff
    if (this.reconnectAttempts < this.maxReconnectAttempts) {
      this.reconnectAttempts++;
      const delay = Math.min(10000, 1000 * Math.pow(1.5, this.reconnectAttempts - 1));
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = setTimeout(() => this.connect(), delay);
    }
  }

  startHeartbeat() {
    this.stopHeartbeat();
    this.pingInterval = setInterval(() => {
      if (this.connected && this.ws.readyState === WebSocket.OPEN) {
        this.lastPingTs = performance.now();
        this.send('ping', {});
      }
    }, 5000);
  }

  stopHeartbeat() {
    if (this.pingInterval) {
      clearInterval(this.pingInterval);
      this.pingInterval = null;
    }
  }

  handleMessage(msg) {
    if (msg.type === 'pong') {
      if (this.lastPingTs > 0) {
        const rtt = Math.round(performance.now() - this.lastPingTs);
        const pingVal = document.getElementById('pingVal');
        if (pingVal) pingVal.innerText = `${rtt} ms`;
      }
      return;
    }

    if (msg.type === 'welcome') {
      this.clientId = msg.data.client_id;
      this.emit('welcome', msg.data);
      return;
    }

    // Emit event by its specific type and to wildcard
    this.emit(msg.type, msg.data || {});
    this.emit('*', msg);
  }

  send(type, data = {}) {
    if (!this.connected || !this.ws || this.ws.readyState !== WebSocket.OPEN) {
      return false;
    }
    const payload = JSON.stringify({
      type,
      data,
      ts: Date.now() / 1000
    });
    this.ws.send(payload);
    return true;
  }

  sendChat(text) {
    return this.send('chat', { text });
  }

  sendConfirm(actionId, confirmed) {
    return this.send('confirm', { action_id: actionId, confirmed: Boolean(confirmed) });
  }

  sendInterrupt() {
    return this.send('interrupt', {});
  }
}
