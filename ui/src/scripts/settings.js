/**
 * settings.js
 * ───────────
 * Settings panel management:
 * 1. Memory Subsystem Viewer (summary cards, semantic search, health).
 * 2. Wake-word configuration & sensitivity tuning.
 * 3. Theme matrix selection (Stark Cyan, Arc Amber, Stealth Crimson).
 */

export class HUDSettings {
  constructor(apiBase = 'http://localhost:8765') {
    this.apiBase = apiBase;
    this.panel = document.getElementById('settingsPanel');
    this.btnToggle = document.getElementById('btnToggleSettings');
    this.btnClose = document.getElementById('btnCloseSettings');

    // Memory elements
    this.memWorkingKeys = document.getElementById('memWorkingKeys');
    this.memShortTurns = document.getElementById('memShortTurns');
    this.memEpisodes = document.getElementById('memEpisodes');
    this.memBackend = document.getElementById('memBackend');
    this.memSearchInput = document.getElementById('memorySearchInput');
    this.btnMemorySearch = document.getElementById('btnMemorySearch');
    this.memResultsList = document.getElementById('memoryResultsList');

    // Wake words elements
    this.wakeBadges = document.getElementById('wakeWordsBadges');
    this.wakeSlider = document.getElementById('wakeSensitivitySlider');
    this.wakeSensVal = document.getElementById('wakeSensVal');

    // Theme buttons
    this.themeBtns = document.querySelectorAll('.theme-btn');

    this.initEventListeners();
    this.loadSavedTheme();
  }

  initEventListeners() {
    if (this.btnToggle) {
      this.btnToggle.addEventListener('click', () => this.toggle());
    }
    if (this.btnClose) {
      this.btnClose.addEventListener('click', () => this.close());
    }

    // Memory search
    if (this.btnMemorySearch) {
      this.btnMemorySearch.addEventListener('click', () => this.searchMemory());
    }
    if (this.memSearchInput) {
      this.memSearchInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          this.searchMemory();
        }
      });
    }

    // Wake sensitivity slider
    if (this.wakeSlider) {
      this.wakeSlider.addEventListener('input', (e) => {
        const val = parseFloat(e.target.value).toFixed(2);
        if (this.wakeSensVal) this.wakeSensVal.innerText = val;
      });
      this.wakeSlider.addEventListener('change', (e) => {
        this.updateWakeSensitivity(parseFloat(e.target.value));
      });
    }

    // Theme selector buttons
    this.themeBtns.forEach((btn) => {
      btn.addEventListener('click', () => {
        const theme = btn.getAttribute('data-theme');
        this.setTheme(theme);
      });
    });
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
    this.refreshSettings();
  }

  close() {
    this.panel.classList.remove('active');
    this.panel.setAttribute('aria-hidden', 'true');
  }

  async refreshSettings() {
    await Promise.all([
      this.fetchMemorySummary(),
      this.fetchWakeConfig()
    ]);
  }

  async fetchMemorySummary() {
    try {
      const res = await fetch(`${this.apiBase}/api/memory/summary`);
      if (!res.ok) return;
      const data = await res.json();

      if (this.memWorkingKeys) this.memWorkingKeys.innerText = data.working_keys ?? 0;
      if (this.memShortTurns) this.memShortTurns.innerText = data.short_term_turns ?? 0;
      if (this.memEpisodes) this.memEpisodes.innerText = data.episodes_stored ?? 0;
      if (this.memBackend) this.memBackend.innerText = data.long_term_backend ?? 'Chroma';
    } catch (err) {
      console.debug('Memory summary fetch error:', err);
    }
  }

  async searchMemory() {
    const query = this.memSearchInput ? this.memSearchInput.value.trim() : '';
    if (!query) return;

    if (this.memResultsList) {
      this.memResultsList.innerHTML = '<div class="memory-empty">Recalling semantic records...</div>';
    }

    try {
      const res = await fetch(`${this.apiBase}/api/memory/search?query=${encodeURIComponent(query)}&top_k=5`);
      if (!res.ok) throw new Error('Search failed');
      const data = await res.json();

      if (!this.memResultsList) return;

      if (!data.results || data.results.length === 0) {
        this.memResultsList.innerHTML = '<div class="memory-empty">No matching memories found.</div>';
        return;
      }

      this.memResultsList.innerHTML = '';
      data.results.forEach((item) => {
        const div = document.createElement('div');
        div.className = 'memory-item';
        div.innerHTML = `
          <div class="memory-item-layer">[${(item.layer || 'LONG_TERM').toUpperCase()}] (score: ${(item.score || 0).toFixed(2)})</div>
          <div class="memory-item-content">${escapeHtml(item.content)}</div>
        `;
        this.memResultsList.appendChild(div);
      });
    } catch (err) {
      if (this.memResultsList) {
        this.memResultsList.innerHTML = `<div class="memory-empty">Error searching memory: ${escapeHtml(String(err))}</div>`;
      }
    }
  }

  async fetchWakeConfig() {
    try {
      const res = await fetch(`${this.apiBase}/api/wake-words`);
      if (!res.ok) return;
      const data = await res.json();

      if (this.wakeBadges && Array.isArray(data.words)) {
        this.wakeBadges.innerHTML = '';
        data.words.forEach((word) => {
          const badge = document.createElement('span');
          badge.className = 'hud-badge';
          badge.innerText = word;
          this.wakeBadges.appendChild(badge);
        });
      }

      if (data.sensitivity !== undefined && this.wakeSlider) {
        this.wakeSlider.value = data.sensitivity;
        if (this.wakeSensVal) this.wakeSensVal.innerText = parseFloat(data.sensitivity).toFixed(2);
      }
    } catch (err) {
      console.debug('Wake config fetch error:', err);
    }
  }

  async updateWakeSensitivity(val) {
    try {
      await fetch(`${this.apiBase}/api/settings`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ wake_sensitivity: val })
      });
    } catch (err) {
      console.warn('Failed to patch wake sensitivity:', err);
    }
  }

  setTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('jarvis_hud_theme_v2', theme);

    this.themeBtns.forEach((btn) => {
      if (btn.getAttribute('data-theme') === theme) {
        btn.classList.add('active');
      } else {
        btn.classList.remove('active');
      }
    });
  }

  loadSavedTheme() {
    const saved = localStorage.getItem('jarvis_hud_theme_v2') || 'amber';
    this.setTheme(saved);
  }
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
