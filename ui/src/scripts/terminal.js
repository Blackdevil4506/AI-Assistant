/**
 * terminal.js
 * ───────────
 * Controls the slide-out Communications Terminal:
 * Handles chat streaming, user directives, command history,
 * tool execution events, and sensitive action confirmation dialogues.
 */

export class HUDTerminal {
  constructor(wsClient) {
    this.wsClient = wsClient;
    this.panel = document.getElementById('terminalPanel');
    this.messagesContainer = document.getElementById('terminalMessages');
    this.form = document.getElementById('terminalForm');
    this.input = document.getElementById('terminalInput');
    this.btnToggle = document.getElementById('btnToggleTerminal');
    this.btnClose = document.getElementById('btnCloseTerminal');

    // Safety Confirmation Elements
    this.confirmBox = document.getElementById('terminalConfirmBox');
    this.confirmDesc = document.getElementById('confirmDesc');
    this.btnApprove = document.getElementById('btnConfirmApprove');
    this.btnDeny = document.getElementById('btnConfirmDeny');
    this.currentActionId = null;

    // Command History
    this.history = [];
    this.historyIndex = -1;

    this.initEventListeners();
  }

  initEventListeners() {
    if (this.btnToggle) {
      this.btnToggle.addEventListener('click', () => this.toggle());
    }
    if (this.btnClose) {
      this.btnClose.addEventListener('click', () => this.close());
    }

    if (this.form) {
      this.form.addEventListener('submit', (e) => {
        e.preventDefault();
        this.submitCommand();
      });
    }

    // Up/Down arrows for command history
    if (this.input) {
      this.input.addEventListener('keydown', (e) => {
        if (e.key === 'ArrowUp') {
          e.preventDefault();
          if (this.history.length > 0) {
            if (this.historyIndex === -1) {
              this.historyIndex = this.history.length - 1;
            } else if (this.historyIndex > 0) {
              this.historyIndex--;
            }
            this.input.value = this.history[this.historyIndex] || '';
          }
        } else if (e.key === 'ArrowDown') {
          e.preventDefault();
          if (this.historyIndex !== -1) {
            if (this.historyIndex < this.history.length - 1) {
              this.historyIndex++;
              this.input.value = this.history[this.historyIndex] || '';
            } else {
              this.historyIndex = -1;
              this.input.value = '';
            }
          }
        }
      });
    }

    // Confirmation Action Buttons
    if (this.btnApprove) {
      this.btnApprove.addEventListener('click', () => this.resolveConfirmation(true));
    }
    if (this.btnDeny) {
      this.btnDeny.addEventListener('click', () => this.resolveConfirmation(false));
    }
  }

  toggle() {
    if (this.panel.classList.contains('active')) {
      this.close();
    } else {
      this.open();
    }
  }

  open() {
    this.panel.classList.add('active');
    this.panel.setAttribute('aria-hidden', 'false');
    if (this.input) {
      setTimeout(() => this.input.focus(), 150);
    }
  }

  close() {
    this.panel.classList.remove('active');
    this.panel.setAttribute('aria-hidden', 'true');
  }

  submitCommand() {
    const text = this.input.value.trim();
    if (!text) return;

    // Append to UI immediately
    this.addMessage('user', text);
    this.history.push(text);
    this.historyIndex = -1;
    this.input.value = '';

    // Dispatch via WebSocket
    const sent = this.wsClient.sendChat(text);
    if (!sent) {
      this.addMessage('system', 'Unable to transmit: WebSocket offline.');
    }
  }

  addMessage(type, text, meta = '') {
    if (!this.messagesContainer) return;

    const msgEl = document.createElement('div');
    msgEl.className = `terminal-msg ${type}`;

    const ts = new Date().toLocaleTimeString([], { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });
    const tsSpan = document.createElement('span');
    tsSpan.className = 'msg-ts';
    tsSpan.innerText = `[${ts}]`;

    msgEl.appendChild(tsSpan);

    if (type === 'user') {
      msgEl.appendChild(document.createTextNode(` ${text}`));
    } else if (type === 'jarvis') {
      msgEl.appendChild(document.createTextNode(` ${text}`));
    } else {
      // System or tool message
      const prefix = meta ? `[${meta}] ` : '';
      msgEl.appendChild(document.createTextNode(` ${prefix}${text}`));
    }

    this.messagesContainer.appendChild(msgEl);
    this.messagesContainer.scrollTop = this.messagesContainer.scrollHeight;
  }

  showConfirmation(actionId, description) {
    this.currentActionId = actionId;
    if (this.confirmDesc) {
      this.confirmDesc.innerText = description || 'Requires administrative approval.';
    }
    if (this.confirmBox) {
      this.confirmBox.style.display = 'block';
    }
    // Make sure terminal is open to show confirmation
    this.open();
  }

  resolveConfirmation(confirmed) {
    if (!this.currentActionId) return;

    this.wsClient.sendConfirm(this.currentActionId, confirmed);
    this.addMessage('system', `Action ${this.currentActionId} ${confirmed ? 'APPROVED' : 'DENIED'} by user.`);

    this.currentActionId = null;
    if (this.confirmBox) {
      this.confirmBox.style.display = 'none';
    }
  }
}
