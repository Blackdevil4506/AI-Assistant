"""
jarvis/memory/profile_projector.py
───────────────────────────────────
Read-only dynamic projection of user profile from canonical stores:
  • Identity: runtime configuration
  • Relationships & Contacts: core.contacts.RelationshipGraph
  • Preferences: memory.manager active preferences

No hardcoded names, roles, relationships, preferences, or project data.
The projector maintains NO independent state or database.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from jarvis.memory.manager import MemoryManager
    from jarvis.core.contacts import RelationshipGraph

logger = logging.getLogger(__name__)


class UserProfileProjector:
    """
    Dynamically projects canonical contacts, preferences, and identity into a unified view.
    Maintains zero independent persistent state.
    """

    def __init__(
        self,
        memory: "Optional[MemoryManager]" = None,
        contacts: "Optional[RelationshipGraph]" = None,
        config: Any = None,
    ) -> None:
        self._memory = memory
        self._contacts = contacts
        self._config = config

    def set_memory(self, memory: "MemoryManager") -> None:
        self._memory = memory

    def set_contacts(self, contacts: "RelationshipGraph") -> None:
        self._contacts = contacts

    def set_config(self, config: Any) -> None:
        self._config = config

    async def get_projected_profile(self) -> Dict[str, Any]:
        """
        Produce dynamic read-only view.
        Returns dict formatted as:
          {
            "identity": {"name": ..., "domain": ...},
            "preferences": {...},
            "relationships": {...}
          }
        """
        # Sourced strictly from configuration (if available)
        user_name = ""
        user_domain = ""
        if self._config:
            user_name = getattr(self._config, "user_name", "") or ""
            user_domain = getattr(self._config, "user_domain", "") or ""

        # Sourced dynamically from canonical memory store
        preferences: Dict[str, Any] = {}
        if self._memory:
            try:
                preferences = await self._memory.get_active_preferences()
            except Exception as exc:
                logger.debug(f"[UserProfileProjector] Failed to query active preferences: {exc}")

        # Sourced dynamically from canonical RelationshipGraph
        relationships: Dict[str, str] = {}
        if self._contacts:
            try:
                # Query all persons with non-empty relationships
                all_persons = self._contacts.list_all()
                for p in all_persons:
                    rel = getattr(p, "relationship", None)
                    dname = getattr(p, "display_name", None)
                    if rel and dname and rel not in relationships:
                        relationships[rel] = dname
            except Exception as exc:
                logger.debug(f"[UserProfileProjector] Failed to query contacts: {exc}")

        profile = {
            "identity": {
                "name": user_name,
                "domain": user_domain,
            },
            "preferences": preferences,
            "relationships": relationships,
        }
        return profile
