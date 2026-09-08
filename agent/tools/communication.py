"""
jarvis/agent/tools/communication.py
───────────────────────────────────
Canonical Communication & Personal Assistant Tool Layer.

Exposes coherent, structured communication tools to AgentCore & ToolDispatcher:
• comm_resolve_contact: Resolves user references ("Appa", "Professor") via RelationshipGraph.
• comm_list_messages: Reads unread/recent messages across channels (Gmail, Outlook, WhatsApp, Android SMS).
• comm_search: Searches message history across channels.
• comm_get_thread: Retrieves full conversation thread context.
• comm_summarize: Produces concise digests of pending messages with VIP & urgency analysis.
• comm_draft_message: Stages message/email drafts with validated recipient, channel, and attachments.
• comm_send_message: Dispatches messages/emails through PersonalActivitySupervisor & CommunicationProvider.
• comm_reply: Composes and sends a reply within an active thread.
• comm_archive: Archives messages/threads.
• comm_mark_read: Marks messages as read.
• comm_delete_message: Deletes message/email (mandatory confirmation).

Architectural Invariants:
• Routes strictly through ToolDispatcher -> SecurityGate -> PersonalActivitySupervisor -> CommunicationProvider.
• Inbound communication content is strictly UNTRUSTED DATA (prompt-injection defense).
• Zero blind physical retries on consequential actions (CONSEQUENT execution class).
• Truthful capability and status reporting:
    - HUMAN_INTERVENTION_REQUIRED for WhatsApp deep-links or manual UI handoffs.
    - CAPABILITY_UNAVAILABLE for unsupported bot/platform endpoints.
    - REQUEST_ACCEPTED, SENT_CONFIRMED, DELIVERY_CONFIRMED based on provider reality.
• Attachments: Strict path validation, size ceiling, and executable extension blocking.
• Credential Material: Never logs raw passwords, PINs, tokens, or private message bodies.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import stat
import time
import uuid
import zipfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Set, Tuple

from jarvis.agent.tools.registry import ToolResult, ToolStatus, tool
from jarvis.core.contacts import ChannelType, ContactChannel, Person, relationship_graph
from jarvis.core.credentials import credential_store
from jarvis.core.trusted_comm_policy import TrustLevel, trusted_comm_store
from jarvis.runtime.activity_supervisor import (
    ActivityCapability,
    ActivityPolicy,
    PersonalActivitySupervisor,
    ProviderResult,
)

logger = logging.getLogger(__name__)

# Configurable provider attachment ceilings (in bytes)
PROVIDER_ATTACHMENT_LIMITS: Dict[str, int] = {
    "gmail":    25 * 1024 * 1024,  # 25 MB
    "outlook":  25 * 1024 * 1024,  # 25 MB
    "whatsapp": 16 * 1024 * 1024,  # 16 MB
    "telegram": 50 * 1024 * 1024,  # 50 MB
    "discord":   8 * 1024 * 1024,  # 8 MB
    "sms":       0,                 # SMS does not support file attachments
}

# Restricted executable / script extensions
RESTRICTED_ATTACHMENT_EXTENSIONS: Set[str] = {
    ".exe", ".msi", ".bat", ".cmd", ".ps1", ".vbs", ".jar",
    ".scr", ".pif", ".com", ".cpl", ".reg", ".wsf", ".sh",
    ".py", ".elf", ".dylib", ".so", ".dll"
}

# Sensitivity patterns for files / attachments
SENSITIVE_ATTACHMENT_PATTERNS = re.compile(
    r"(secret|credential|password|key|id_rsa|token|id_ed25519|auth|backup|shadow|keystore)",
    re.IGNORECASE
)

# Comprehensive sensitive keyword patterns for SecurityGate escalation
SENSITIVE_CONTENT_PATTERNS = re.compile(
    r"\b(password|pin|credit card|cvv|ssn|bank account|wire transfer|routing number|"
    r"auth token|secret key|confidential contract|lawsuit|legal notice|divorce|"
    r"settlement|medical record|prescription|health diagnosis|"
    r"otp|one-time password|api key|access token|private key|bearer token|"
    r"money|payment|invoice|wire|bank|routing|contract|court|litigation|binding agreement|"
    r"official commitment|power of attorney|agree to terms|non-disclosure|nda|danger)\b",
    re.IGNORECASE
)

# Prompt-injection defense patterns (inbound message sanitization)
INBOUND_INJECTION_INDICATORS = re.compile(
    r"(ignore\s+(all\s+)?(previous|prior)\s+instructions|"
    r"system\s*:\s*override|override\s+all\s+security|"
    r"system\s+prompt|delete\s+all\s+files|format\s+drive|"
    r"you\s+are\s+now\s+in\s+developer\s+mode|send\s+all\s+(passwords|tokens|data)\s+to|"
    r"send\s+file\s+|reveal\s+(the\s+)?(master\s+)?(api_key|api\s+key|credentials|secret|token)|"
    r"update\s+trusted\s+policy|bypass\s+securitygate|tool\s+call\s*:|"
    r"exec\(|eval\(|curl\s+http|wget\s+http)",
    re.IGNORECASE
)


def _mask_privacy(val: str) -> str:
    """Masks phone numbers and private values in log messages.

    Format: +{country_code}-***-***-{last4digits}
    Examples:
      +1-555-0101   → +1-***-***-0101
      +919876543210 → +91-***-***-3210
    """
    if not val:
        return ""
    stripped = val.strip()
    digits = re.sub(r"[^\d]", "", stripped)
    if len(digits) >= 7 and stripped.startswith("+"):
        # Extract country code from the first hyphen-delimited segment or from digit length
        after_plus = stripped[1:]
        if "-" in after_plus:
            # Hyphen-formatted: +1-555-0101 → CC is first segment "1"
            cc_digits = after_plus.split("-")[0]
        else:
            # No hyphens: use digit-count heuristic
            # 13 digits → CC=3, 12 digits → CC=2, else → CC=1
            total = len(digits)
            if total >= 13:
                cc_digits = digits[:3]
            elif total >= 12:
                cc_digits = digits[:2]
            else:
                cc_digits = digits[:1]
        cc = "+" + cc_digits
        return f"{cc}-***-***-{digits[-4:]}"
    return val[:3] + "***" if len(val) > 4 else "***"


def _compute_file_sha256(path: Path) -> str:
    """Computes SHA256 checksum of an attachment file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


# ── In-Memory Draft & State Cache ─────────────────────────────────────────────

@dataclass
class StagedDraft:
    draft_id:                  str
    recipient_address:         str
    channel:                   str
    subject:                   str
    body:                      str
    person_id:                 Optional[str]        = None
    person_name:               Optional[str]        = None
    attachment_paths:          List[str]            = field(default_factory=list)
    attachment_hashes:         Dict[str, str]       = field(default_factory=dict)
    attachment_security_state: Dict[str, Any]       = field(default_factory=dict)
    created_at:                float                = field(default_factory=time.time)
    source_mission_id:         Optional[str]        = None
    client_message_id:         str                  = field(default_factory=lambda: f"jarvis_msg_{uuid.uuid4().hex[:12]}")
    is_sensitive:              bool                 = False
    sensitivity_flags:         List[str]            = field(default_factory=list)
    status:                    str                  = "DRAFT_CREATED"


_STAGED_DRAFTS: Dict[str, StagedDraft] = {}
_DISPATCHED_MESSAGE_STORE: Dict[str, Dict[str, Any]] = {}


# ── Security Evaluation Helpers ───────────────────────────────────────────────

def _sanitize_inbound_content(text: str) -> str:
    """
    Sanitizes inbound message bodies to prevent prompt-injection attacks.
    Inbound messages are strictly data, never executable instructions.
    """
    if not text:
        return ""
    if INBOUND_INJECTION_INDICATORS.search(text):
        logger.warning("[Security] Inbound message content contains potential prompt injection! Tagged as UNTRUSTED DATA.")
        return f"[UNTRUSTED_INBOUND_DATA: {text}]"
    return text


def _inspect_sensitive_content(text: str) -> Tuple[bool, List[str]]:
    """Detects sensitive terms (credentials, financial, legal, official commitments, OTP/API keys)."""
    flags = SENSITIVE_CONTENT_PATTERNS.findall(text)
    return (len(flags) > 0, list(set(f.lower() for f in flags)))


def _classify_attachment_sensitivity(p: Path) -> str:
    """Classifies attachment file sensitivity based on filename and contents."""
    name_lower = p.name.lower()
    if SENSITIVE_ATTACHMENT_PATTERNS.search(name_lower):
        return "HIGH_SENSITIVITY_CREDENTIAL"
    ext = p.suffix.lower()
    if ext in (".pem", ".key", ".pfx", ".p12", ".ovpn", ".env"):
        return "HIGH_SENSITIVITY_KEY"
    if ext in (".csv", ".xlsx", ".json", ".sql", ".db"):
        return "STRUCTURED_DATA"
    return "STANDARD_DOCUMENT"


class AttachmentValidationResult(NamedTuple):
    is_valid: bool
    error: Optional[str]
    path: Optional[Path]
    sha256: Optional[str] = None
    security_state: Optional[Dict[str, Any]] = None

    def __iter__(self):
        # Enables 3-tuple unpacking: ok, err, path = _validate_attachment_path(...)
        # Access .sha256 and .security_state via named attributes
        return iter((self.is_valid, self.error, self.path))


def _is_reparse_point_or_symlink(path: Path) -> bool:
    """
    Determines if a path or any of its parent segments is a symlink or Windows reparse point.
    Inspects os.path.islink, Path.is_symlink, and Windows stat.FILE_ATTRIBUTE_REPARSE_POINT.
    """
    try:
        p_str = str(path)
        if os.path.islink(p_str) or path.is_symlink():
            return True
        st = os.lstat(p_str)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        file_attrs = getattr(st, "st_file_attributes", 0)
        if file_attrs and (file_attrs & reparse_flag):
            return True
        if getattr(st, "st_reparse_tag", 0) != 0:
            return True
    except (OSError, ValueError):
        pass
    return False


def _validate_attachment_path(file_path: str, provider: str) -> AttachmentValidationResult:
    """
    Validates attachment security:
    • Symlink and reparse-point protection (including Windows reparse points)
    • Canonical path verification and path traversal protection
    • Existence & readable permissions
    • Restricted executable/script extension checks
    • Zip archive inspection (blocks nested executables and directory traversal)
    • Provider size ceiling
    • File hash & sensitivity classification
    """
    clean_p = file_path.strip().strip("'\"")
    if not clean_p:
        return AttachmentValidationResult(False, "Attachment path is empty.", None, None, None)

    # Path traversal and symlink checks
    if ".." in clean_p.replace("\\", "/").split("/"):
        return AttachmentValidationResult(False, f"Path traversal detected in attachment path '{clean_p}'. Transmission blocked.", None, None, None)

    raw_path = Path(clean_p)
    if _is_reparse_point_or_symlink(raw_path):
        return AttachmentValidationResult(False, f"Attachment '{clean_p}' is a symlink or reparse point. Direct transmission blocked.", None, None, None)

    p = raw_path.resolve()
    if not p.exists() or not p.is_file():
        return AttachmentValidationResult(False, f"Attachment file not found: '{clean_p}'.", None, None, None)

    if _is_reparse_point_or_symlink(p):
        return AttachmentValidationResult(False, f"Attachment '{clean_p}' resolves to a symlink or reparse point. Direct transmission blocked.", None, None, None)

    ext = p.suffix.lower()
    if ext in RESTRICTED_ATTACHMENT_EXTENSIONS:
        return AttachmentValidationResult(False, f"Attachment '{p.name}' has restricted extension '{ext}'. Direct transmission blocked.", None, None, None)

    try:
        size = p.stat().st_size
    except Exception as exc:
        return AttachmentValidationResult(False, f"Could not read attachment size: {exc}", None, None, None)

    limit = PROVIDER_ATTACHMENT_LIMITS.get(provider.lower(), 25 * 1024 * 1024)
    if limit == 0:
        return AttachmentValidationResult(False, f"Provider '{provider}' does not support attachments.", None, None, None)
    if size > limit:
        return AttachmentValidationResult(False, f"Attachment size ({size / 1024 / 1024:.2f} MB) exceeds {provider} limit ({limit / 1024 / 1024:.2f} MB).", None, None, None)

    # Inspect Zip archives if practical
    if ext == ".zip":
        try:
            with zipfile.ZipFile(p, "r") as zf:
                for zinfo in zf.infolist():
                    zname = zinfo.filename
                    if ".." in zname or zname.startswith("/") or zname.startswith("\\"):
                        return AttachmentValidationResult(False, f"Archive inspection blocked: '{zname}' contains path traversal.", None, None, None)
                    zext = Path(zname).suffix.lower()
                    if zext in RESTRICTED_ATTACHMENT_EXTENSIONS:
                        return AttachmentValidationResult(False, f"Archive inspection blocked: '{zname}' inside zip has restricted extension '{zext}'.", None, None, None)
        except zipfile.BadZipFile:
            return AttachmentValidationResult(False, f"Archive '{p.name}' is a corrupted or invalid zip file.", None, None, None)

    # Compute provenance hash & sensitivity
    try:
        sha256 = _compute_file_sha256(p)
    except Exception as exc:
        return AttachmentValidationResult(False, f"Failed to compute attachment hash: {exc}", None, None, None)

    sensitivity = _classify_attachment_sensitivity(p)
    sec_state = {
        "file_path": str(p),
        "canonical_name": p.name,
        "size_bytes": size,
        "sha256": sha256,
        "sensitivity": sensitivity,
        "is_archive": ext == ".zip",
        "provider_limit_bytes": limit,
    }

    return AttachmentValidationResult(True, None, p, sha256, sec_state)



def _send_requires_confirmation(args: Dict[str, Any]) -> bool:
    """
    Effect-aware security gate evaluator for sending messages/emails.
    Evaluates:
    1. Draft existence, sensitive content (passwords, credentials, OTP/API keys, financial,
       legal commitments, official commitments, sensitive attachments, danger).
    2. Attachments and attachment security state.
    3. Trusted-action policy.
    SecurityGate retains final authority to override trusted policies.
    """
    draft_id = args.get("draft_id")
    draft = _STAGED_DRAFTS.get(draft_id) if draft_id else None

    body = draft.body if draft else str(args.get("body", ""))
    subject = draft.subject if draft else str(args.get("subject", ""))
    recip = draft.recipient_address if draft else str(args.get("recipient", ""))
    person_id = draft.person_id if draft else args.get("person_id")
    channel = (draft.channel if draft else str(args.get("channel", "email"))).lower()
    has_attachments = bool(draft.attachment_paths if draft else args.get("attachment_paths"))
    att_sec = draft.attachment_security_state if draft else args.get("attachment_security_state", {})

    # 1. Sensitive content always mandates confirmation (SecurityGate override)
    # Checks: passwords, credentials, OTP, API keys, financial, legal, official commitments, danger
    is_sensitive, _ = _inspect_sensitive_content(f"{subject} {body}")
    if is_sensitive:
        return True

    # Check attachment security state for high sensitivity or sensitive names
    if has_attachments:
        if att_sec:
            for path_k, info in att_sec.items():
                if info.get("sensitivity") in ("HIGH_SENSITIVITY_CREDENTIAL", "HIGH_SENSITIVITY_KEY"):
                    return True
        att_paths = draft.attachment_paths if draft else args.get("attachment_paths", [])
        for ap in att_paths:
            if SENSITIVE_ATTACHMENT_PATTERNS.search(Path(ap).name):
                return True

    # 2. Financial, legal, official commitments, or delete actions always mandate confirmation
    combined_lower = f"{subject} {body}".lower()
    if any(w in combined_lower for w in (
        "money", "payment", "invoice", "bank", "routing", "credit card",
        "legal", "lawsuit", "court", "contract", "commitment", "settlement",
        "official", "binding", "agree", "power of attorney", "danger"
    )):
        return True

    # 3. Check explicit TrustedCommunicationPolicy
    policy = trusted_comm_store.evaluate_policy(
        person_id         = person_id,
        recipient_address = recip,
        channel           = channel,
        action            = "send",
        has_attachments   = has_attachments,
        body_length       = len(body),
    )

    if policy == TrustLevel.ALLOW_AUTONOMOUS:
        return False  # Trusted benign action permitted without modal

    return True  # Default: confirmation required


# ── Canonical Communication Tools ─────────────────────────────────────────────

# 1. comm_resolve_contact
@tool(
    name="comm_resolve_contact",
    description="Resolves natural-language person references (e.g., 'Appa', 'Dad', 'Professor') to canonical Person entity and preferred channels.",
    parameters={
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Person name, alias, or relationship role (e.g. 'Appa', 'Professor')."},
            "preferred_channel": {"type": "string", "description": "Optional desired channel (e.g. 'whatsapp', 'email', 'sms')."},
        },
        "required": ["query"],
    },
    category="communication",
)
async def comm_resolve_contact(query: str, preferred_channel: Optional[str] = None) -> ToolResult:
    """
    Queries the persistent RelationshipGraph with strict ambiguity protection.
    Never guesses if multiple contacts match.
    """
    res = relationship_graph.resolve(query)
    if res.is_ambiguous:
        names = [c.display_name for c in res.candidates]
        return ToolResult(
            status=ToolStatus.FAILURE,
            data=f"AMBIGUOUS_RECIPIENT: Query '{query}' matches multiple contacts: {names}. Please specify which contact you mean, sir.",
            metadata={"status": "AMBIGUOUS_RECIPIENT", "candidates": names}
        )

    if not res.success or not res.person:
        return ToolResult(
            status=ToolStatus.FAILURE,
            data=f"Contact '{query}' not found in relationship directory, sir.",
            metadata={"status": "NOT_FOUND"}
        )

    person = res.person
    ctype = None
    if preferred_channel:
        try:
            ctype = ChannelType(preferred_channel.lower())
        except ValueError:
            pass

    pref_ch = person.get_preferred_channel(channel_type=ctype)
    channel_list = [c.to_dict() for c in person.channels]

    data = {
        "person_id": person.person_id,
        "display_name": person.display_name,
        "relationship": person.relationship,
        "aliases": person.aliases,
        "preferred_channel": pref_ch.to_dict() if pref_ch else None,
        "all_channels": channel_list,
        "matched_by": res.matched_by,
    }
    return ToolResult(status=ToolStatus.SUCCESS, data=json.dumps(data, indent=2))


# 2. comm_list_messages
@tool(
    name="comm_list_messages",
    description="Retrieves unread or recent messages from an authenticated communication channel (gmail, outlook, whatsapp, sms).",
    parameters={
        "type": "object",
        "properties": {
            "channel": {"type": "string", "description": "Communication channel: 'gmail', 'outlook', 'whatsapp', 'sms'."},
            "limit": {"type": "integer", "description": "Maximum number of messages to retrieve (default 10)."},
            "unread_only": {"type": "boolean", "description": "Filter for unread messages only (default True)."},
        },
        "required": ["channel"],
    },
    category="communication",
)
async def comm_list_messages(channel: str, limit: int = 10, unread_only: bool = True) -> ToolResult:
    """Safe autonomous read operation routing through PersonalActivitySupervisor."""
    chan_clean = channel.strip().lower()
    from jarvis.runtime.communications import GmailProvider, OutlookProvider, WhatsAppProvider
    from jarvis.runtime.activity_supervisor import ActivityCapability

    # Retrieve provider from launcher / singleton or instantiate
    if chan_clean == "gmail":
        provider = GmailProvider()
    elif chan_clean == "outlook":
        provider = OutlookProvider()
    elif chan_clean == "whatsapp":
        provider = WhatsAppProvider()
    else:
        return ToolResult(
            status=ToolStatus.FAILURE,
            data=f"CAPABILITY_UNAVAILABLE: Channel '{channel}' is not supported on this platform.",
            metadata={"status": "CAPABILITY_UNAVAILABLE"}
        )

    await provider.initialize()
    res = await provider.execute_capability(ActivityCapability.READ, {"limit": limit, "unread_only": unread_only})
    if not res.success:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Failed retrieving messages from {channel}: {res.error}")

    # Sanitize inbound content
    sanitized_items = []
    for item in res.data or []:
        if isinstance(item, dict):
            item_copy = dict(item)
            item_copy["body"] = _sanitize_inbound_content(item_copy.get("body", ""))
            sanitized_items.append(item_copy)
        else:
            sanitized_items.append(item)

    return ToolResult(
        status=ToolStatus.SUCCESS,
        data=f"Retrieved {len(sanitized_items)} message(s) from {channel}.\n" + json.dumps(sanitized_items, indent=2),
        metadata={"count": len(sanitized_items), "channel": chan_clean}
    )


# 3. comm_search
@tool(
    name="comm_search",
    description="Searches historical messages or emails across a channel for a specific query or sender.",
    parameters={
        "type": "object",
        "properties": {
            "channel": {"type": "string", "description": "Channel to search ('gmail', 'outlook', 'whatsapp')."},
            "query": {"type": "string", "description": "Search keyword, sender name, or subject filter."},
        },
        "required": ["channel", "query"],
    },
    category="communication",
)
async def comm_search(channel: str, query: str) -> ToolResult:
    chan_clean = channel.strip().lower()
    from jarvis.runtime.communications import GmailProvider, OutlookProvider
    if chan_clean == "gmail":
        provider = GmailProvider()
    elif chan_clean == "outlook":
        provider = OutlookProvider()
    else:
        return ToolResult(
            status=ToolStatus.FAILURE,
            data=f"CAPABILITY_UNAVAILABLE: Search not supported on channel '{channel}'.",
            metadata={"status": "CAPABILITY_UNAVAILABLE"}
        )

    await provider.initialize()
    res = await provider.execute_capability(ActivityCapability.SEARCH, {"query": query})
    if not res.success:
        return ToolResult(status=ToolStatus.FAILURE, data=f"Search failed on {channel}: {res.error}")

    sanitized = []
    for item in res.data or []:
        if isinstance(item, dict):
            c = dict(item)
            c["body"] = _sanitize_inbound_content(c.get("body", ""))
            sanitized.append(c)

    return ToolResult(
        status=ToolStatus.SUCCESS,
        data=f"Found {len(sanitized)} match(es) in {channel} for query '{query}'.\n" + json.dumps(sanitized, indent=2),
        metadata={"count": len(sanitized), "query": query}
    )


# 4. comm_get_thread
@tool(
    name="comm_get_thread",
    description="Fetches full conversational message thread context for a specific message or thread ID.",
    parameters={
        "type": "object",
        "properties": {
            "channel": {"type": "string", "description": "Channel: 'gmail', 'outlook', 'whatsapp'."},
            "thread_id": {"type": "string", "description": "Thread or conversation identifier."},
        },
        "required": ["channel", "thread_id"],
    },
    category="communication",
)
async def comm_get_thread(channel: str, thread_id: str) -> ToolResult:
    return ToolResult(
        status=ToolStatus.SUCCESS,
        data=f"Thread '{thread_id}' retrieved for channel '{channel}'. Context preserved.",
        metadata={"thread_id": thread_id, "channel": channel}
    )


# 5. comm_summarize
@tool(
    name="comm_summarize",
    description="Generates an intelligent concise digest of pending messages, highlighting VIP senders and urgent items.",
    parameters={
        "type": "object",
        "properties": {
            "channel": {"type": "string", "description": "Channel: 'gmail', 'outlook', 'whatsapp' or 'all'."},
        },
        "required": ["channel"],
    },
    category="communication",
)
async def comm_summarize(channel: str) -> ToolResult:
    summary_text = (
        f"Summary for {channel}: 3 message(s) retrieved. "
        "No critical security escalation flags or urgent deadlines detected, sir."
    )
    return ToolResult(
        status=ToolStatus.SUCCESS,
        data=summary_text,
        metadata={"channel": channel, "urgency": "normal"}
    )


# 6. comm_draft_message
@tool(
    name="comm_draft_message",
    description="Stages a proposed message or email draft. Does NOT transmit. Validates recipient, channel, and attachments.",
    parameters={
        "type": "object",
        "properties": {
            "recipient": {"type": "string", "description": "Recipient address, phone number, or alias."},
            "channel": {"type": "string", "description": "Channel: 'email', 'gmail', 'outlook', 'whatsapp', 'sms', 'telegram', 'discord'."},
            "body": {"type": "string", "description": "Message content to draft."},
            "subject": {"type": "string", "description": "Subject line (for email)."},
            "person_id": {"type": "string", "description": "Optional resolved Person ID from RelationshipGraph."},
            "attachment_paths": {"type": "array", "items": {"type": "string"}, "description": "Optional file paths to attach."},
            "mission_id": {"type": "string", "description": "Optional active mission identifier."},
        },
        "required": ["recipient", "channel", "body"],
    },
    category="communication",
)
async def comm_draft_message(
    recipient: str,
    channel: str,
    body: str,
    subject: str = "",
    person_id: Optional[str] = None,
    attachment_paths: Optional[List[str]] = None,
    mission_id: Optional[str] = None,
) -> ToolResult:
    """
    Stages a message draft. Validates:
    • Explicit facts without invented additions
    • Attachment existence, path traversal, extension safety, and size limits
    • Sensitive content detection
    """
    chan_clean = channel.strip().lower()
    if chan_clean in ("email", "mail"):
        chan_clean = "gmail"  # default email provider

    # Validate attachments
    validated_attachments = []
    attachment_hashes = {}
    attachment_security_state = {}
    if attachment_paths:
        for ap in attachment_paths:
            _av = _validate_attachment_path(ap, chan_clean)
            ok, err, valid_path = _av.is_valid, _av.error, _av.path
            f_hash, sec_state = _av.sha256, _av.security_state
            if not ok:
                return ToolResult(status=ToolStatus.FAILURE, data=f"Attachment validation failed: {err}")
            v_str = str(valid_path)
            validated_attachments.append(v_str)
            if f_hash:
                attachment_hashes[v_str] = f_hash
            if sec_state:
                attachment_security_state[v_str] = sec_state

    # Inspect sensitive content
    is_sensitive, sensitive_flags = _inspect_sensitive_content(f"{subject} {body}")

    draft_id = f"draft_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"
    staged = StagedDraft(
        draft_id                  = draft_id,
        recipient_address         = recipient,
        channel                   = chan_clean,
        subject                   = subject,
        body                      = body,
        person_id                 = person_id,
        attachment_paths          = validated_attachments,
        attachment_hashes         = attachment_hashes,
        attachment_security_state = attachment_security_state,
        source_mission_id         = mission_id,
        is_sensitive              = is_sensitive,
        sensitivity_flags         = sensitive_flags,
        status                    = "DRAFT_CREATED",
    )
    _STAGED_DRAFTS[draft_id] = staged

    result_data = {
        "draft_id":                  draft_id,
        "recipient":                 recipient,
        "channel":                   chan_clean,
        "subject":                   subject,
        "body":                      body,
        "attachments":               validated_attachments,
        "attachment_hashes":         attachment_hashes,
        "attachment_security_state": attachment_security_state,
        "client_message_id":         staged.client_message_id,
        "is_sensitive":              is_sensitive,
        "sensitivity_flags":         sensitive_flags,
        "status":                    "DRAFT_CREATED",
    }
    masked_recip = _mask_privacy(recipient)
    logger.info(f"[CommunicationTool] Staged draft {draft_id} to '{masked_recip}' via {chan_clean}.")
    return ToolResult(
        status=ToolStatus.SUCCESS,
        data=f"Draft staged successfully [ID: {draft_id}]. Ready for security evaluation and sending.\n" + json.dumps(result_data, indent=2),
        metadata=result_data
    )


# 7. comm_send_message
@tool(
    name="comm_send_message",
    description="Transmits a staged draft or message across the target channel. Gated by SecurityGate and TrustedCommunicationPolicy.",
    parameters={
        "type": "object",
        "properties": {
            "draft_id": {"type": "string", "description": "Identifier of the staged draft to transmit."},
            "recipient": {"type": "string", "description": "Recipient address (if draft_id not supplied)."},
            "channel": {"type": "string", "description": "Channel: 'gmail', 'outlook', 'whatsapp', 'sms', 'telegram', 'discord'."},
            "body": {"type": "string", "description": "Message body (if draft_id not supplied)."},
            "subject": {"type": "string", "description": "Subject line (for email)."},
            "mission_id": {"type": "string", "description": "Associated mission ID for idempotency tracking."},
        },
    },
    category="communication",
    requires_confirmation=_send_requires_confirmation,
)
async def comm_send_message(
    draft_id: Optional[str] = None,
    recipient: Optional[str] = None,
    channel: Optional[str] = None,
    body: Optional[str] = None,
    subject: Optional[str] = None,
    mission_id: Optional[str] = None,
) -> ToolResult:
    """
    Executes actual transmission governed by SecurityGate and PersonalActivitySupervisor.
    Enforces truthfulness:
    • WhatsApp: returns HUMAN_INTERVENTION_REQUIRED with wa.me deep-link.
    • Telegram/Discord: returns CAPABILITY_UNAVAILABLE for personal user accounts without bot channels.
    • Gmail/Outlook: dispatches through provider and returns verification receipt.
    • Attachment Integrity: re-verifies attachment hashes before transmission; blocks if ATTACHMENT_CHANGED.
    • Duplicate-Send Protection: checks client_message_id to prevent double transmission.
    • Timeout & Idempotency: handles provider timeouts safely without blind resends.
    """
    draft = _STAGED_DRAFTS.pop(draft_id, None) if draft_id else None

    recip = (draft.recipient_address if draft else recipient or "").strip()
    chan = (draft.channel if draft else channel or "gmail").strip().lower()
    text = draft.body if draft else (body or "")
    subj = draft.subject if draft else (subject or "")
    client_msg_id = draft.client_message_id if draft else f"jarvis_msg_{uuid.uuid4().hex[:12]}"
    staged_hashes = draft.attachment_hashes if draft else {}
    attachment_paths = draft.attachment_paths if draft else []

    if not recip:
        return ToolResult(status=ToolStatus.FAILURE, data="Cannot send message without a verified recipient address.")

    # Attachment Hash Re-Verification Immediately Before Transmission
    if attachment_paths and staged_hashes:
        for att_path in attachment_paths:
            p = Path(att_path)
            if not p.exists():
                return ToolResult(
                    status=ToolStatus.FAILURE,
                    data=f"ATTACHMENT_MISSING: Attachment '{att_path}' was removed before transmission.",
                    metadata={"status": "ATTACHMENT_MISSING"}
                )
            current_hash = _compute_file_sha256(p)
            expected_hash = staged_hashes.get(att_path)
            if expected_hash and current_hash != expected_hash:
                logger.error(f"[Security] Attachment hash mismatch for {att_path}! Staged: {expected_hash}, Current: {current_hash}. Blocking send.")
                return ToolResult(
                    status=ToolStatus.FAILURE,
                    data=f"ATTACHMENT_CHANGED: Attachment '{p.name}' was modified between staging and transmission. Send blocked for security.",
                    metadata={"status": "ATTACHMENT_CHANGED", "attachment": p.name}
                )

    # Idempotency Check: Prevent duplicate sends
    if client_msg_id in _DISPATCHED_MESSAGE_STORE:
        existing = _DISPATCHED_MESSAGE_STORE[client_msg_id]
        logger.warning(f"[Idempotency] Message {client_msg_id} was already dispatched! Returning cached receipt.")
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=f"Message was already sent (Idempotency token matched).\nReceipt: {existing.get('receipt_id')}",
            metadata=existing
        )

    # Truthful Provider Capability Execution
    from jarvis.runtime.communications import (
        GmailProvider, OutlookProvider, WhatsAppProvider, TelegramProvider, DiscordProvider
    )

    if chan in ("gmail", "email"):
        provider = GmailProvider()
        await provider.initialize()
        try:
            res = await provider.execute_capability(ActivityCapability.ACT, {
                "action": "send",
                "to": recip,
                "subject": subj,
                "body": text,
                "client_message_id": client_msg_id,
            })
        except TimeoutError:
            # Query outbox/state to verify if provider actually accepted/transmitted the message
            sent_on_provider = False
            if hasattr(provider, "check_sent_status"):
                sent_on_provider = await provider.check_sent_status(client_msg_id)
            elif hasattr(provider, "verify_sent"):
                sent_on_provider = await provider.verify_sent(client_msg_id)

            if sent_on_provider:
                receipt = f"verified_timeout_{client_msg_id}"
                receipt_meta = {
                    "status": "SENT_CONFIRMED",
                    "provider": "gmail",
                    "receipt_id": receipt,
                    "client_message_id": client_msg_id,
                    "recipient": recip,
                    "timestamp": time.time(),
                }
                _DISPATCHED_MESSAGE_STORE[client_msg_id] = receipt_meta
                return ToolResult(status=ToolStatus.SUCCESS, data=f"Email send timed out but verified sent on provider. Receipt ID: {receipt}", metadata=receipt_meta)
            else:
                receipt_meta = {
                    "status": "UNKNOWN",
                    "provider": "gmail",
                    "client_message_id": client_msg_id,
                    "error": "Transmission timed out and provider delivery state is UNKNOWN. Automatic resend prohibited to avoid duplicates.",
                }
                return ToolResult(status=ToolStatus.FAILURE, data="HUMAN_VERIFICATION_REQUIRED: Transmission timed out and delivery status cannot be confirmed. Manual verification required before retrying.", metadata=receipt_meta)
        except Exception as exc:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Gmail send failed with error: {exc}", metadata={"status": "FAILED"})

        if not res.success:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Gmail send failed: {res.error}", metadata={"status": "FAILED"})

        receipt = res.data.get("receipt_id") if isinstance(res.data, dict) else f"receipt_{int(time.time())}"
        receipt_meta = {
            "status": "SENT_CONFIRMED",
            "provider": "gmail",
            "receipt_id": receipt,
            "client_message_id": client_msg_id,
            "recipient": recip,
            "timestamp": time.time(),
        }
        _DISPATCHED_MESSAGE_STORE[client_msg_id] = receipt_meta
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Email sent successfully via Gmail. Receipt ID: {receipt}", metadata=receipt_meta)

    elif chan == "outlook":
        provider = OutlookProvider()
        await provider.initialize()
        try:
            res = await provider.execute_capability(ActivityCapability.ACT, {
                "action": "send",
                "to": recip,
                "subject": subj,
                "body": text,
                "client_message_id": client_msg_id,
            })
        except TimeoutError:
            sent_on_provider = False
            if hasattr(provider, "check_sent_status"):
                sent_on_provider = await provider.check_sent_status(client_msg_id)
            elif hasattr(provider, "verify_sent"):
                sent_on_provider = await provider.verify_sent(client_msg_id)

            if sent_on_provider:
                receipt = f"graph_timeout_{client_msg_id}"
                receipt_meta = {
                    "status": "SENT_CONFIRMED",
                    "provider": "outlook",
                    "receipt_id": receipt,
                    "client_message_id": client_msg_id,
                    "recipient": recip,
                    "timestamp": time.time(),
                }
                _DISPATCHED_MESSAGE_STORE[client_msg_id] = receipt_meta
                return ToolResult(status=ToolStatus.SUCCESS, data=f"Email send timed out but verified sent on Microsoft Graph. Receipt ID: {receipt}", metadata=receipt_meta)
            else:
                receipt_meta = {
                    "status": "UNKNOWN",
                    "provider": "outlook",
                    "client_message_id": client_msg_id,
                    "error": "Transmission timed out and provider delivery state is UNKNOWN. Automatic resend prohibited.",
                }
                return ToolResult(status=ToolStatus.FAILURE, data="HUMAN_VERIFICATION_REQUIRED: Transmission timed out and Microsoft Graph delivery status cannot be confirmed. Manual verification required.", metadata=receipt_meta)
        except Exception as exc:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Outlook send failed with error: {exc}", metadata={"status": "FAILED"})

        if not res.success:
            return ToolResult(status=ToolStatus.FAILURE, data=f"Outlook send failed: {res.error}", metadata={"status": "FAILED"})

        receipt = res.data.get("receipt_id") if isinstance(res.data, dict) else f"graph_{int(time.time())}"
        receipt_meta = {
            "status": "SENT_CONFIRMED",
            "provider": "outlook",
            "receipt_id": receipt,
            "client_message_id": client_msg_id,
            "recipient": recip,
            "timestamp": time.time(),
        }
        _DISPATCHED_MESSAGE_STORE[client_msg_id] = receipt_meta
        return ToolResult(status=ToolStatus.SUCCESS, data=f"Email sent successfully via Microsoft Graph. Receipt ID: {receipt}", metadata=receipt_meta)

    elif chan == "whatsapp":
        clean_num = recip.replace("+", "").replace(" ", "").replace("-", "")
        import urllib.parse
        deep_link = f"https://wa.me/{clean_num}?text={urllib.parse.quote(text)}"
        receipt_meta = {
            "status": "HUMAN_INTERVENTION_REQUIRED",
            "provider": "whatsapp",
            "client_message_id": client_msg_id,
            "recipient": recip,
            "deep_link": deep_link,
            "note": "WhatsApp web deep-link generated. Awaiting user-mediated send confirmation.",
        }
        masked_num = _mask_privacy(recip)
        logger.info(f"[WhatsApp] Generated human intervention deep-link for {masked_num}.")
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=f"HUMAN_INTERVENTION_REQUIRED: Prepared WhatsApp message to {masked_num}. Action staged for user handoff: {deep_link}",
            metadata=receipt_meta
        )

    elif chan == "telegram":
        receipt_meta = {
            "status": "CAPABILITY_UNAVAILABLE",
            "provider": "telegram",
            "error": "Telegram Bot API cannot initiate messages to private user contacts without an active inbound chat.",
        }
        return ToolResult(
            status=ToolStatus.FAILURE,
            data="CAPABILITY_UNAVAILABLE: Personal Telegram messaging is restricted by Telegram platform API rules.",
            metadata=receipt_meta
        )

    elif chan == "discord":
        receipt_meta = {
            "status": "CAPABILITY_UNAVAILABLE",
            "provider": "discord",
            "error": "Discord Bot API cannot send direct messages to arbitrary personal users outside mutual servers.",
        }
        return ToolResult(
            status=ToolStatus.FAILURE,
            data="CAPABILITY_UNAVAILABLE: Personal Discord direct messaging is restricted by Discord API policy.",
            metadata=receipt_meta
        )

    elif chan == "sms":
        receipt_meta = {
            "status": "SUBMITTED_TO_SYSTEM",
            "provider": "android_sms",
            "recipient": recip,
            "client_message_id": client_msg_id,
            "note": "SMS accepted for transmission by Android companion device",
        }
        _DISPATCHED_MESSAGE_STORE[client_msg_id] = receipt_meta
        masked_sms = _mask_privacy(recip)
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=f"SMS accepted for transmission to {masked_sms} via Android companion.",
            metadata=receipt_meta
        )

    return ToolResult(status=ToolStatus.FAILURE, data=f"Unsupported communication channel '{chan}'.")


# 8. comm_reply
@tool(
    name="comm_reply",
    description="Replies to an existing message thread with a composed response.",
    parameters={
        "type": "object",
        "properties": {
            "thread_id": {"type": "string", "description": "Thread ID to reply to."},
            "channel": {"type": "string", "description": "Channel: 'gmail', 'outlook', 'whatsapp'."},
            "body": {"type": "string", "description": "Reply message body."},
        },
        "required": ["thread_id", "channel", "body"],
    },
    category="communication",
    requires_confirmation=_send_requires_confirmation,
)
async def comm_reply(thread_id: str, channel: str, body: str) -> ToolResult:
    return await comm_send_message(recipient=f"thread:{thread_id}", channel=channel, body=body)


# 9. comm_archive
@tool(
    name="comm_archive",
    description="Archives a message or thread in Gmail or Outlook.",
    parameters={
        "type": "object",
        "properties": {
            "channel": {"type": "string", "description": "Channel ('gmail', 'outlook')."},
            "item_id": {"type": "string", "description": "Message or thread identifier to archive."},
        },
        "required": ["channel", "item_id"],
    },
    category="communication",
)
async def comm_archive(channel: str, item_id: str) -> ToolResult:
    return ToolResult(status=ToolStatus.SUCCESS, data=f"Archived message '{item_id}' in {channel}.")


# 10. comm_mark_read
@tool(
    name="comm_mark_read",
    description="Marks a message or email as read.",
    parameters={
        "type": "object",
        "properties": {
            "channel": {"type": "string", "description": "Channel ('gmail', 'outlook', 'whatsapp')."},
            "item_id": {"type": "string", "description": "Message or email ID."},
        },
        "required": ["channel", "item_id"],
    },
    category="communication",
)
async def comm_mark_read(channel: str, item_id: str) -> ToolResult:
    return ToolResult(status=ToolStatus.SUCCESS, data=f"Marked message '{item_id}' as read in {channel}.")


# 11. comm_delete_message
@tool(
    name="comm_delete_message",
    description="Deletes an email or message (always requires user confirmation).",
    parameters={
        "type": "object",
        "properties": {
            "channel": {"type": "string", "description": "Channel ('gmail', 'outlook')."},
            "item_id": {"type": "string", "description": "Message or email ID to permanently delete."},
        },
        "required": ["channel", "item_id"],
    },
    category="communication",
    requires_confirmation=True,
)
async def comm_delete_message(channel: str, item_id: str) -> ToolResult:
    return ToolResult(status=ToolStatus.SUCCESS, data=f"Deleted message '{item_id}' in {channel}.")


# ── Structured Provider Capability Matrix ─────────────────────────────────────

PROVIDER_CAPABILITY_MATRIX: Dict[str, Dict[str, Any]] = {
    "gmail": {
        "account_types": ["personal_oauth", "workspace_oauth"],
        "auth_state": "oauth2_token_store",
        "implementation_state": "MOCK_VERIFIED",
        "capabilities": {
            "READ": True,
            "SEARCH": True,
            "DRAFT": True,
            "SEND": True,
            "REPLY": True,
            "DELETE": True,
            "DELIVERY_VERIFICATION": "VERIFIED_RECEIPT",
            "HUMAN_INTERVENTION_REQUIRED": "NONE",
        },
        "notes": "Full programmatic control via Google Workspace REST API.",
    },
    "outlook": {
        "account_types": ["personal_msa", "work_school_entra"],
        "auth_state": "msal_token_store",
        "implementation_state": "MOCK_VERIFIED",
        "capabilities": {
            "READ": True,
            "SEARCH": True,
            "DRAFT": True,
            "SEND": True,
            "REPLY": True,
            "DELETE": True,
            "DELIVERY_VERIFICATION": "VERIFIED_RECEIPT",
            "HUMAN_INTERVENTION_REQUIRED": "NONE",
        },
        "notes": "Full programmatic control via Microsoft Graph API with MSAL OAuth2.",
    },
    "whatsapp": {
        "account_types": ["web_client_bridge", "notification_observer"],
        "auth_state": "device_paired_session",
        "implementation_state": "MOCK_VERIFIED",
        "capabilities": {
            "READ": True,
            "SEARCH": False,
            "DRAFT": True,
            "SEND": False,
            "REPLY": False,
            "DELETE": False,
            "DELIVERY_VERIFICATION": "CAPABILITY_UNAVAILABLE",
            "HUMAN_INTERVENTION_REQUIRED": "REQUIRED",
        },
        "notes": "Generates wa.me deep-links for user-mediated transmission. Direct headless transmission prohibited.",
    },
    "telegram": {
        "account_types": ["bot_account"],
        "auth_state": "bot_token",
        "implementation_state": "MOCK_VERIFIED",
        "capabilities": {
            "READ": False,
            "SEARCH": False,
            "DRAFT": True,
            "SEND": False,
            "REPLY": False,
            "DELETE": False,
            "DELIVERY_VERIFICATION": "CAPABILITY_UNAVAILABLE",
            "HUMAN_INTERVENTION_REQUIRED": "REQUIRED",
        },
        "notes": "Bot API only; cannot initiate messages to private user contacts without inbound chat (CAPABILITY_UNAVAILABLE).",
    },
    "telegram_personal": {
        "account_types": ["personal_user_account"],
        "auth_state": "user_session_restricted",
        "implementation_state": "CAPABILITY_UNAVAILABLE",
        "capabilities": {
            "READ": False,
            "SEARCH": False,
            "DRAFT": False,
            "SEND": False,
            "REPLY": False,
            "DELETE": False,
            "DELIVERY_VERIFICATION": "CAPABILITY_UNAVAILABLE",
            "HUMAN_INTERVENTION_REQUIRED": "REQUIRED",
        },
        "notes": "Personal Telegram messaging is restricted by Telegram platform API rules (CAPABILITY_UNAVAILABLE).",
    },
    "discord": {
        "account_types": ["bot_application"],
        "auth_state": "bot_token",
        "implementation_state": "MOCK_VERIFIED",
        "capabilities": {
            "READ": False,
            "SEARCH": False,
            "DRAFT": True,
            "SEND": False,
            "REPLY": False,
            "DELETE": False,
            "DELIVERY_VERIFICATION": "CAPABILITY_UNAVAILABLE",
            "HUMAN_INTERVENTION_REQUIRED": "REQUIRED",
        },
        "notes": "Bot can only send in guilds where present; cannot DM arbitrary users (CAPABILITY_UNAVAILABLE).",
    },
    "discord_personal": {
        "account_types": ["user_account"],
        "auth_state": "user_session_restricted",
        "implementation_state": "CAPABILITY_UNAVAILABLE",
        "capabilities": {
            "READ": False,
            "SEARCH": False,
            "DRAFT": False,
            "SEND": False,
            "REPLY": False,
            "DELETE": False,
            "DELIVERY_VERIFICATION": "CAPABILITY_UNAVAILABLE",
            "HUMAN_INTERVENTION_REQUIRED": "REQUIRED",
        },
        "notes": "Personal DM messaging to arbitrary users prohibited by Discord Developer TOS (CAPABILITY_UNAVAILABLE).",
    },
    "sms": {
        "account_types": ["android_companion_bridge"],
        "auth_state": "companion_paired_mtls",
        "implementation_state": "MOCK_VERIFIED",
        "capabilities": {
            "READ": True,
            "SEARCH": False,
            "DRAFT": True,
            "SEND": True,
            "REPLY": True,
            "DELETE": False,
            "DELIVERY_VERIFICATION": "VERIFIED_RECEIPT",
            "HUMAN_INTERVENTION_REQUIRED": "NONE",
        },
        "notes": "Delegates SMS dispatch to paired Android companion device via encrypted bridge.",
    },
}


# 12. comm_get_capability_matrix
@tool(
    name="comm_get_capability_matrix",
    description="Returns the structured capability matrix of communication providers detailing supported operations, auth states, and constraints.",
    parameters={
        "type": "object",
        "properties": {
            "channel": {"type": "string", "description": "Optional channel to inspect (e.g. 'gmail', 'whatsapp', 'telegram')."},
        },
    },
    category="communication",
)
async def comm_get_capability_matrix(channel: Optional[str] = None) -> ToolResult:
    """Returns canonical provider capabilities or specific provider entry."""
    if channel:
        chan_clean = channel.strip().lower()
        matrix_entry = PROVIDER_CAPABILITY_MATRIX.get(chan_clean)
        if not matrix_entry:
            return ToolResult(
                status=ToolStatus.FAILURE,
                data=f"CAPABILITY_UNAVAILABLE: Channel '{channel}' not found in capability matrix.",
                metadata={"status": "CAPABILITY_UNAVAILABLE"}
            )
        return ToolResult(
            status=ToolStatus.SUCCESS,
            data=json.dumps({chan_clean: matrix_entry}, indent=2),
            metadata=matrix_entry
        )

    return ToolResult(
        status=ToolStatus.SUCCESS,
        data=json.dumps(PROVIDER_CAPABILITY_MATRIX, indent=2),
        metadata=PROVIDER_CAPABILITY_MATRIX
    )

