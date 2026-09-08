"""
jarvis/agent/perception/web_inspector.py
────────────────────────────────────────
Semantic Web Perception & Target Resolution Subsystem.

Extracts structured, accessibility-aware WebNode trees from browser DOM:
- role (button, link, textbox, combobox, checkbox, etc.)
- accessible name / visible label
- text content
- tag, href, type, value, checked, disabled
- CSS / XPath selectors
- Bounding client rect
- Stale target detection via versioned perception timestamps
- Human target resolution ("search bar", "submit button", "Sign in")
"""
from __future__ import annotations

import difflib
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WebNode:
    """Immutable snapshot of an interactive or semantic DOM node."""
    node_id: str
    tag: str
    role: str
    name: str
    text: str
    href: str
    input_type: str
    value: str
    is_enabled: bool
    is_checked: bool
    is_visible: bool
    selector: str
    bounds: Dict[str, float] = field(default_factory=dict)
    observed_at: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "node_id": self.node_id,
            "tag": self.tag,
            "role": self.role,
            "name": self.name,
            "text": self.text[:100] if self.text else "",
            "href": self.href,
            "input_type": self.input_type,
            "value": self.value[:100] if self.value else "",
            "is_enabled": self.is_enabled,
            "is_checked": self.is_checked,
            "is_visible": self.is_visible,
            "selector": self.selector,
            "bounds": self.bounds,
            "observed_at": self.observed_at,
        }


# JavaScript snippet executed via CDP Runtime.evaluate to extract interactive DOM snapshot
DOM_EXTRACTION_SCRIPT = """
(() => {
    const isVisible = (el) => {
        if (!el) return false;
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
        const rect = el.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
    };

    const getRole = (el) => {
        const explicit = el.getAttribute('role');
        if (explicit) return explicit.toLowerCase();
        const tag = el.tagName.toLowerCase();
        if (tag === 'a' && el.hasAttribute('href')) return 'link';
        if (tag === 'button') return 'button';
        if (tag === 'input') {
            const type = (el.getAttribute('type') || 'text').toLowerCase();
            if (['button', 'submit', 'reset'].includes(type)) return 'button';
            if (type === 'checkbox') return 'checkbox';
            if (type === 'radio') return 'radio';
            return 'textbox';
        }
        if (tag === 'textarea') return 'textbox';
        if (tag === 'select') return 'combobox';
        if (tag === 'h1' || tag === 'h2' || tag === 'h3' || tag === 'h4' || tag === 'h5' || tag === 'h6') return 'heading';
        return tag;
    };

    const getName = (el) => {
        const ariaLabel = el.getAttribute('aria-label');
        if (ariaLabel) return ariaLabel.trim();
        const ariaLabelledby = el.getAttribute('aria-labelledby');
        if (ariaLabelledby) {
            const ref = document.getElementById(ariaLabelledby);
            if (ref && ref.textContent) return ref.textContent.trim();
        }
        const title = el.getAttribute('title');
        if (title) return title.trim();
        const placeholder = el.getAttribute('placeholder');
        if (placeholder) return placeholder.trim();
        const alt = el.getAttribute('alt');
        if (alt) return alt.trim();
        return (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ');
    };

    const getSelector = (el) => {
        if (el.id) return '#' + CSS.escape(el.id);
        let path = [];
        while (el && el.nodeType === Node.ELEMENT_NODE && el !== document.body && el !== document.documentElement) {
            let selector = el.tagName.toLowerCase();
            if (el.className && typeof el.className === 'string') {
                const classes = el.className.trim().split(/\\s+/).filter(c => c && !c.includes(':'));
                if (classes.length > 0) {
                    selector += '.' + CSS.escape(classes[0]);
                }
            }
            path.unshift(selector);
            el = el.parentElement;
            if (path.length >= 3) break;
        }
        return path.join(' > ');
    };

    const interactiveSelectors = [
        'a[href]', 'button', 'input', 'textarea', 'select', '[tabindex]',
        '[role="button"]', '[role="link"]', '[role="textbox"]', '[role="checkbox"]',
        '[role="menuitem"]', '[role="tab"]', 'h1', 'h2', 'h3'
    ].join(',');

    const elements = Array.from(document.querySelectorAll(interactiveSelectors));
    const results = [];

    for (let i = 0; i < Math.min(elements.length, 250); i++) {
        const el = elements[i];
        if (!isVisible(el)) continue;

        const rect = el.getBoundingClientRect();
        const role = getRole(el);
        const name = getName(el);
        const text = (el.innerText || '').trim();

        results.push({
            node_id: 'node_' + (i + 1),
            tag: el.tagName.toLowerCase(),
            role: role,
            name: name.slice(0, 150),
            text: text.slice(0, 150),
            href: el.getAttribute('href') || '',
            input_type: el.getAttribute('type') || '',
            value: (el.value || '').slice(0, 100),
            is_enabled: !el.disabled,
            is_checked: !!el.checked,
            is_visible: true,
            selector: getSelector(el),
            bounds: {
                x: Math.round(rect.x),
                y: Math.round(rect.y),
                width: Math.round(rect.width),
                height: Math.round(rect.height)
            }
        });
    }

    return results;
})()
"""


class WebInspector:
    """
    Perceives rendered web page structure and resolves human-level target queries.
    """

    def __init__(self, cdp_client: Optional[Any] = None) -> None:
        self.cdp = cdp_client
        self._cached_nodes: List[WebNode] = []
        self._cache_timestamp: float = 0.0

    async def inspect_page(self, force_fresh: bool = True) -> List[WebNode]:
        """Queries the current page DOM and constructs a list of semantic WebNodes."""
        if not self.cdp:
            return []

        if not force_fresh and self._cached_nodes and (time.time() - self._cache_timestamp < 3.0):
            return list(self._cached_nodes)

        try:
            raw_nodes = await self.cdp.evaluate(DOM_EXTRACTION_SCRIPT)
            if not isinstance(raw_nodes, list):
                logger.warning(f"[WebInspector] Unexpected DOM script return type: {type(raw_nodes)}")
                return []

            nodes: List[WebNode] = []
            now = time.time()
            for rn in raw_nodes:
                if not isinstance(rn, dict):
                    continue
                node = WebNode(
                    node_id=rn.get("node_id", ""),
                    tag=rn.get("tag", ""),
                    role=rn.get("role", ""),
                    name=rn.get("name", ""),
                    text=rn.get("text", ""),
                    href=rn.get("href", ""),
                    input_type=rn.get("input_type", ""),
                    value=rn.get("value", ""),
                    is_enabled=bool(rn.get("is_enabled", True)),
                    is_checked=bool(rn.get("is_checked", False)),
                    is_visible=bool(rn.get("is_visible", True)),
                    selector=rn.get("selector", ""),
                    bounds=rn.get("bounds", {}),
                    observed_at=now,
                )
                nodes.append(node)

            self._cached_nodes = nodes
            self._cache_timestamp = now
            return nodes
        except Exception as exc:
            logger.error(f"[WebInspector] Failed to inspect page DOM: {exc}")
            return []

    def resolve_target(
        self,
        nodes: List[WebNode],
        target_query: str,
        expected_role: Optional[str] = None,
    ) -> Tuple[Optional[WebNode], float]:
        """
        Resolves a natural-language query to the best matching WebNode.
        Returns (best_node, confidence_score [0.0..1.0]).
        """
        if not nodes or not target_query:
            return None, 0.0

        q = target_query.strip().lower()
        role_filter = expected_role.lower() if expected_role else None

        # Common synonyms
        is_search_intent = any(w in q for w in ("search", "find", "query box", "search bar"))
        is_submit_intent = any(w in q for w in ("submit", "sign in", "login", "log in", "enter", "send"))

        best_node: Optional[WebNode] = None
        best_score: float = 0.0

        for node in nodes:
            # Check role suitability
            if role_filter and node.role != role_filter:
                continue

            score = 0.0
            name_lower = node.name.lower()
            text_lower = node.text.lower()
            selector_lower = node.selector.lower()

            # 1. Exact match on name or visible text
            if q == name_lower or q == text_lower:
                score = 1.0

            # 2. Substring match
            elif q in name_lower or q in text_lower:
                score = 0.85

            # 3. Tag or role or selector match (e.g. query is 'combobox', 'select', 'dropdown', or matches element id/class)
            elif q == node.role or q == node.tag or (q in ("combobox", "select", "dropdown") and node.role == "combobox"):
                score = 0.90
            elif q in selector_lower:
                score = 0.80

            # 4. Fuzzy string similarity
            else:
                sim_name = difflib.SequenceMatcher(None, q, name_lower).ratio()
                sim_text = difflib.SequenceMatcher(None, q, text_lower).ratio()
                score = max(sim_name, sim_text)

            # 5. Semantic boosts
            if is_search_intent and (node.role == "textbox" or node.input_type == "search"):
                if any(w in name_lower or w in selector_lower for w in ("search", "query", "q")):
                    score = max(score, 0.95)

            if is_submit_intent and node.role in ("button", "link"):
                if any(w in name_lower for w in ("sign in", "log in", "submit", "continue", "login")):
                    score = max(score, 0.92)

            if score > best_score:
                best_score = score
                best_node = node

        if best_score >= 0.5:
            return best_node, best_score
        return None, best_score

    def detect_security_gates(self, nodes: List[WebNode], page_title: str, url: str) -> Optional[str]:
        """
        Detects whether the page requires human intervention:
        - CAPTCHA / Cloudflare challenge
        - MFA / 2FA prompt
        - Login required
        Returns gate description if found, else None.
        """
        t_low = page_title.lower()
        u_low = url.lower()

        # Cloudflare / CAPTCHA
        captcha_indicators = ("captcha", "turnstile", "cf-turnstile", "challenge-running", "verify you are human", "robot check", "hcaptcha")
        if any(c in t_low for c in captcha_indicators):
            return "CAPTCHA_CHALLENGE"

        for n in nodes:
            sel = n.selector.lower()
            name = n.name.lower()
            if any(c in sel or c in name for c in captcha_indicators):
                return "CAPTCHA_CHALLENGE"

        # MFA / 2FA
        mfa_indicators = ("two-factor", "2-step verification", "enter code", "authenticator", "security key", "push notification")
        if any(m in t_low for m in mfa_indicators):
            return "MFA_REQUIRED"

        for n in nodes:
            name = n.name.lower()
            if any(m in name for m in mfa_indicators):
                return "MFA_REQUIRED"

        # Login required
        login_indicators = ("/login", "/signin", "/auth", "log in to", "sign in to")
        if any(li in u_low for li in ("/login", "/signin", "/auth")) and not any("dashboard" in u_low or "home" in u_low for _ in [0]):
            return "LOGIN_REQUIRED"

        return None
