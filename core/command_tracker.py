"""
Remote Command State Machine & Idempotency Tracker for J.A.R.V.I.S.
Guarantees non-re-entrant, idempotent remote command execution across
retries, duplicate packets, network disconnections, and system reboots.

11-State Formal Lifecycle:
- RECEIVED
- AUTHORIZED
- CONFIRMATION_REQUIRED
- CONFIRMED
- EXECUTING
- SUCCEEDED
- FAILED
- CANCELLED
- TIMED_OUT
- ABORTED_SYSTEM_REBOOT
- REJECTED
"""

from __future__ import annotations
import dataclasses
import datetime
import enum
import hashlib
import json
import logging
from pathlib import Path
import sqlite3
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("core.command_tracker")


class CommandState(enum.Enum):
    RECEIVED = "RECEIVED"
    AUTHORIZED = "AUTHORIZED"
    CONFIRMATION_REQUIRED = "CONFIRMATION_REQUIRED"
    CONFIRMED = "CONFIRMED"
    EXECUTING = "EXECUTING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    ABORTED_SYSTEM_REBOOT = "ABORTED_SYSTEM_REBOOT"
    REJECTED = "REJECTED"


TERMINAL_STATES = {
    CommandState.SUCCEEDED,
    CommandState.FAILED,
    CommandState.CANCELLED,
    CommandState.TIMED_OUT,
    CommandState.ABORTED_SYSTEM_REBOOT,
    CommandState.REJECTED,
}


@dataclasses.dataclass
class CommandRecord:
    client_command_id: str
    device_id: str
    correlation_id: str
    command_type: str
    command_hash: str
    state: CommandState
    created_at: str
    updated_at: str
    payload_json: Optional[str] = None
    mission_id: Optional[str] = None
    authorization_decision: Optional[str] = None
    confirmation_id: Optional[str] = None
    result_receipt: Optional[Dict[str, Any]] = None
    error_message: Optional[str] = None

    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    def to_dict(self) -> dict:
        return {
            "client_command_id": self.client_command_id,
            "device_id": self.device_id,
            "correlation_id": self.correlation_id,
            "command_type": self.command_type,
            "command_hash": self.command_hash,
            "state": self.state.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "payload_json": self.payload_json,
            "mission_id": self.mission_id,
            "authorization_decision": self.authorization_decision,
            "confirmation_id": self.confirmation_id,
            "result_receipt": self.result_receipt,
            "error_message": self.error_message,
        }

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> CommandRecord:
        return cls(
            client_command_id=row["client_command_id"],
            device_id=row["device_id"],
            correlation_id=row["correlation_id"],
            command_type=row["command_type"],
            command_hash=row["command_hash"],
            state=CommandState(row["state"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            payload_json=row["payload_json"] if "payload_json" in row.keys() else None,
            mission_id=row["mission_id"],
            authorization_decision=row["authorization_decision"],
            confirmation_id=row["confirmation_id"],
            result_receipt=json.loads(row["result_receipt"]) if row["result_receipt"] else None,
            error_message=row["error_message"],
        )


class CommandTracker:
    """
    SQLite-backed canonical command state machine and idempotency tracker.
    Stored at `data/commands/commands.db`.
    """

    def __init__(self, db_path: str = "data/commands/commands.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._recover_unclean_reboot()

    import contextlib

    @contextlib.contextmanager
    def _get_conn(self):
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._get_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS commands (
                    client_command_id TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    correlation_id TEXT NOT NULL,
                    command_type TEXT NOT NULL,
                    command_hash TEXT NOT NULL,
                    state TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payload_json TEXT,
                    mission_id TEXT,
                    authorization_decision TEXT,
                    confirmation_id TEXT,
                    result_receipt TEXT,
                    error_message TEXT
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_cmd_device_state
                ON commands (device_id, state)
            """)
            conn.commit()

    def _recover_unclean_reboot(self) -> None:
        """
        On daemon initialization, any commands left in EXECUTING or CONFIRMED state
        from a previous crashed process are cleanly marked as ABORTED_SYSTEM_REBOOT.
        """
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with self._get_conn() as conn:
            conn.execute("""
                UPDATE commands
                SET state = ?, updated_at = ?, error_message = ?
                WHERE state IN (?, ?)
            """, (
                CommandState.ABORTED_SYSTEM_REBOOT.value,
                now_iso,
                "Process interrupted by host daemon reboot or restart.",
                CommandState.EXECUTING.value,
                CommandState.CONFIRMED.value
            ))
            conn.commit()

    @staticmethod
    def compute_command_hash(payload_str: str) -> str:
        return hashlib.sha256(payload_str.encode("utf-8")).hexdigest()

    def register_command(
        self,
        client_command_id: str,
        device_id: str,
        correlation_id: str,
        command_type: str,
        command_payload_str: str,
        mission_id: Optional[str] = None
    ) -> Tuple[CommandRecord, bool]:
        """
        Idempotent command registration.
        Returns: (CommandRecord, is_new: bool)
        If the command was ALREADY registered with the same client_command_id:
        - If payload hash matches: returns existing record (is_new = False).
        - If payload hash differs: raises ValueError (illegal reuse of client_command_id).
        """
        cmd_hash = self.compute_command_hash(command_payload_str)
        existing = self.get_command(client_command_id)
        if existing:
            if existing.command_hash != cmd_hash:
                raise ValueError(
                    f"client_command_id {client_command_id} reused with different payload hash."
                )
            logger.info(
                f"Idempotent duplicate command received: {client_command_id} (State: {existing.state.value})"
            )
            return existing, False

        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        record = CommandRecord(
            client_command_id=client_command_id,
            device_id=device_id,
            correlation_id=correlation_id,
            command_type=command_type,
            command_hash=cmd_hash,
            state=CommandState.RECEIVED,
            created_at=now_iso,
            updated_at=now_iso,
            payload_json=command_payload_str,
            mission_id=mission_id
        )

        with self._get_conn() as conn:
            conn.execute("""
                INSERT INTO commands (
                    client_command_id, device_id, correlation_id, command_type,
                    command_hash, state, created_at, updated_at, payload_json, mission_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                record.client_command_id, record.device_id, record.correlation_id,
                record.command_type, record.command_hash, record.state.value,
                record.created_at, record.updated_at, record.payload_json, record.mission_id
            ))
            conn.commit()

        return record, True

    def get_command(self, client_command_id: str) -> Optional[CommandRecord]:
        with self._get_conn() as conn:
            cursor = conn.execute("""
                SELECT * FROM commands WHERE client_command_id = ?
            """, (client_command_id,))
            row = cursor.fetchone()
            return CommandRecord.from_row(row) if row else None

    def transition_state(
        self,
        client_command_id: str,
        new_state: CommandState,
        authorization_decision: Optional[str] = None,
        confirmation_id: Optional[str] = None,
        result_receipt: Optional[Dict[str, Any]] = None,
        error_message: Optional[str] = None
    ) -> CommandRecord:
        """
        Transitions command state according to the formal state machine.
        Validates non-re-entrant transitions.
        """
        existing = self.get_command(client_command_id)
        if not existing:
            raise KeyError(f"Command {client_command_id} not found.")

        if existing.is_terminal():
            logger.warning(
                f"Cannot transition terminal command {client_command_id} "
                f"from {existing.state.value} to {new_state.value}"
            )
            return existing

        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        receipt_json = json.dumps(result_receipt) if result_receipt is not None else None

        with self._get_conn() as conn:
            conn.execute("""
                UPDATE commands
                SET state = ?,
                    updated_at = ?,
                    authorization_decision = COALESCE(?, authorization_decision),
                    confirmation_id = COALESCE(?, confirmation_id),
                    result_receipt = COALESCE(?, result_receipt),
                    error_message = COALESCE(?, error_message)
                WHERE client_command_id = ?
            """, (
                new_state.value,
                now_iso,
                authorization_decision,
                confirmation_id,
                receipt_json,
                error_message,
                client_command_id
            ))
            conn.commit()

        updated = self.get_command(client_command_id)
        assert updated is not None
        logger.info(f"Command {client_command_id} transitioned: {existing.state.value} -> {new_state.value}")
        return updated
