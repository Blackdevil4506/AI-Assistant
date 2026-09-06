"""
jarvis/core/contacts.py
───────────────────────
Contact & Relationship Graph Subsystem.

Provides relationship and alias resolution for natural language commands:
  "message Appa" -> resolves to Father (WhatsApp priority channel)
  "email the professor" -> resolves to Academic Advisor (email channel)
  "tell him I'm coming home" -> resolves to active conversational subject

Features:
• Canonical Person entity with multiple aliases, roles, and communication channels.
• Priority-ranked channel selection per person (e.g. WhatsApp preferred over SMS).
• Exact and fuzzy alias matching.
• Ambiguity detection: returns multiple candidate matches requiring clarification
  instead of guessing dangerously.
• Atomic disk persistence to data/contacts.json.
"""
from __future__ import annotations

import difflib
import json
import logging
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


class ChannelType(str, Enum):
    WHATSAPP = "whatsapp"
    EMAIL    = "email"
    PHONE    = "phone"
    TELEGRAM = "telegram"
    DISCORD  = "discord"
    TEAMS    = "teams"
    SLACK    = "slack"


@dataclass
class ContactChannel:
    channel_type: ChannelType
    address:      str                  # Phone number, email, telegram handle, discord ID
    priority:     int = 1              # 1 = highest preference
    label:        str = "personal"     # "work", "home", "mobile"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "channel_type": self.channel_type.value if isinstance(self.channel_type, ChannelType) else str(self.channel_type),
            "address":      self.address,
            "priority":     self.priority,
            "label":        self.label,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> ContactChannel:
        ctype = data["channel_type"]
        if isinstance(ctype, str):
            try:
                ctype = ChannelType(ctype)
            except ValueError:
                ctype = ChannelType.PHONE
        return cls(
            channel_type = ctype,
            address      = data["address"],
            priority     = data.get("priority", 1),
            label        = data.get("label", "personal"),
        )


@dataclass
class Person:
    person_id:    str
    display_name: str
    relationship: str                       # e.g. "father", "mother", "advisor", "colleague"
    aliases:      List[str]                 = field(default_factory=list) # e.g. ["Appa", "Dad", "Pops"]
    channels:     List[ContactChannel]      = field(default_factory=list)
    organization: Optional[str]             = None
    notes:        str                       = ""
    created_at:   float                     = field(default_factory=time.time)
    updated_at:   float                     = field(default_factory=time.time)

    def get_preferred_channel(self, channel_type: Optional[ChannelType] = None) -> Optional[ContactChannel]:
        """Returns the highest-priority channel matching channel_type (or overall highest)."""
        valid = self.channels
        if channel_type:
            valid = [c for c in self.channels if c.channel_type == channel_type]
        if not valid:
            return None
        return sorted(valid, key=lambda c: c.priority)[0]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "person_id":    self.person_id,
            "display_name": self.display_name,
            "relationship": self.relationship,
            "aliases":      self.aliases,
            "channels":     [c.to_dict() for c in self.channels],
            "organization": self.organization,
            "notes":        self.notes,
            "created_at":   self.created_at,
            "updated_at":   self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Person:
        return cls(
            person_id    = data["person_id"],
            display_name = data["display_name"],
            relationship = data.get("relationship", "contact"),
            aliases      = data.get("aliases", []),
            channels     = [ContactChannel.from_dict(c) for c in data.get("channels", [])],
            organization = data.get("organization"),
            notes        = data.get("notes", ""),
            created_at   = data.get("created_at", time.time()),
            updated_at   = data.get("updated_at", time.time()),
        )


@dataclass
class ResolutionResult:
    """Outcome of resolving a natural language name/alias to a Person entity."""
    success:      bool
    person:       Optional[Person]         = None
    matched_by:   Optional[str]            = None # "exact_alias", "fuzzy_alias", "name", "relationship"
    candidates:   List[Person]             = field(default_factory=list)
    is_ambiguous: bool                     = False
    error:        Optional[str]            = None


class RelationshipGraph:
    """
    Disk-persisted entity and relationship directory.
    Manages persons, aliases, and channel routing.
    """

    def __init__(self, storage_path: Optional[Path] = None) -> None:
        if storage_path is None:
            base_dir = Path(__file__).resolve().parent.parent.parent
            self._path = base_dir / "data" / "contacts.json"
        else:
            self._path = Path(storage_path)

        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._persons: Dict[str, Person] = {}
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            # Populate default starter VIPs if entirely fresh
            self._populate_defaults()
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            for p_dict in raw:
                person = Person.from_dict(p_dict)
                self._persons[person.person_id] = person
            logger.debug(f"Loaded {len(self._persons)} person(s) into RelationshipGraph.")
        except Exception as exc:
            logger.error(f"Failed loading contacts from {self._path}: {exc}")
            self._populate_defaults()

    def _save(self) -> None:
        data = [p.to_dict() for p in self._persons.values()]
        data_str = json.dumps(data, indent=2)
        fd, tmp_path = tempfile.mkstemp(dir=self._path.parent, prefix="tmp_contacts_", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data_str)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, self._path)

    def _populate_defaults(self) -> None:
        """Initial baseline sample contacts demonstrating canonical alias structure."""
        p_father = Person(
            person_id    = "person_father_01",
            display_name = "Father",
            relationship = "father",
            aliases      = ["Appa", "Dad", "Pops", "Father"],
            channels     = [
                ContactChannel(channel_type=ChannelType.WHATSAPP, address="+919876543210", priority=1),
                ContactChannel(channel_type=ChannelType.PHONE, address="+919876543210", priority=2),
                ContactChannel(channel_type=ChannelType.EMAIL, address="father@example.com", priority=3),
            ],
            notes        = "Primary family contact"
        )
        p_mother = Person(
            person_id    = "person_mother_01",
            display_name = "Mother",
            relationship = "mother",
            aliases      = ["Amma", "Mom", "Mother", "Mum"],
            channels     = [
                ContactChannel(channel_type=ChannelType.WHATSAPP, address="+919876543211", priority=1),
                ContactChannel(channel_type=ChannelType.PHONE, address="+919876543211", priority=2),
                ContactChannel(channel_type=ChannelType.EMAIL, address="mother@example.com", priority=3),
            ],
            notes        = "Primary family contact"
        )
        self.add_person(p_father)
        self.add_person(p_mother)

    # ── CRUD API ──────────────────────────────────────────────────────────────

    def add_person(self, person: Person) -> None:
        person.updated_at = time.time()
        self._persons[person.person_id] = person
        self._save()

    def get_person(self, person_id: str) -> Optional[Person]:
        return self._persons.get(person_id)

    def list_all(self) -> List[Person]:
        return list(self._persons.values())

    def delete_person(self, person_id: str) -> bool:
        if person_id in self._persons:
            del self._persons[person_id]
            self._save()
            return True
        return False

    # ── Resolution Pipeline ───────────────────────────────────────────────────

    def resolve(self, query: str) -> ResolutionResult:
        """
        Resolves a user reference (e.g. 'Appa', 'Dad', 'Mother', 'Father')
        to a canonical Person entity.
        Enforces ambiguity detection when multiple matches occur.
        """
        clean_q = query.strip().lower()
        if not clean_q:
            return ResolutionResult(success=False, error="Empty contact query.")

        # 1. Exact alias or display name match
        exact_matches = []
        for person in self._persons.values():
            if clean_q == person.display_name.lower():
                exact_matches.append((person, "name"))
                continue
            if any(clean_q == a.lower() for a in person.aliases):
                exact_matches.append((person, "exact_alias"))
                continue
            if clean_q == person.relationship.lower():
                exact_matches.append((person, "relationship"))

        if len(exact_matches) == 1:
            p, match_type = exact_matches[0]
            return ResolutionResult(success=True, person=p, matched_by=match_type)
        elif len(exact_matches) > 1:
            candidates = [p for p, _ in exact_matches]
            return ResolutionResult(
                success      = False,
                is_ambiguous = True,
                candidates   = candidates,
                error        = f"Multiple contacts match '{query}': {[c.display_name for c in candidates]}"
            )

        # 2. Fuzzy alias search (cutoff=0.75)
        fuzzy_matches = []
        for person in self._persons.values():
            all_names = [person.display_name] + person.aliases + [person.relationship]
            matches = difflib.get_close_matches(clean_q, [n.lower() for n in all_names], n=1, cutoff=0.75)
            if matches:
                fuzzy_matches.append(person)

        if len(fuzzy_matches) == 1:
            return ResolutionResult(success=True, person=fuzzy_matches[0], matched_by="fuzzy_alias")
        elif len(fuzzy_matches) > 1:
            return ResolutionResult(
                success      = False,
                is_ambiguous = True,
                candidates   = fuzzy_matches,
                error        = f"Ambiguous matches for '{query}': {[c.display_name for c in fuzzy_matches]}"
            )

        return ResolutionResult(success=False, error=f"Could not find any contact matching '{query}', sir.")


# Global singleton
relationship_graph = RelationshipGraph()
