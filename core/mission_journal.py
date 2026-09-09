"""
core/mission_journal.py
───────────────────────
Durable Append-Only Write-Ahead Execution Journal (WAL) for JARVIS Missions.

Provides:
- Monotonic sequence numbering and SHA-256 record hash chaining
- Atomic pre-action write & fsync before any external tool/network dispatch
- Startup crash consistency: detects truncated lines, corrupt records, missing sequences
- Safe quarantine of malformed trailing records to .corrupt files without silent data loss
- Fast read/replay for forensic recovery and post-reboot reconciliation
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


# ── Journal Event Types ──────────────────────────────────────────────────────

class JournalEventType(str, Enum):
    MISSION_CREATED       = "MISSION_CREATED"
    PRE_ACTION_DISPATCH   = "PRE_ACTION_DISPATCH"     # Written & fsynced BEFORE tool call
    DISPATCHED            = "DISPATCHED"              # Tool call dispatched
    EXECUTED              = "EXECUTED"                # Tool function returned
    VERIFICATION_STARTED  = "VERIFICATION_STARTED"    # Verification probe initiated
    POST_ACTION_VERIFIED  = "POST_ACTION_VERIFIED"    # Real-world outcome confirmed
    RECOVERY_REQUIRED     = "RECOVERY_REQUIRED"       # Interrupted step discovered
    RECONCILING           = "RECONCILING"             # Step actively being probed post-reboot
    RECONCILIATION_RESULT = "RECONCILIATION_RESULT"   # Reconciliation verdict
    PLAN_REVISED          = "PLAN_REVISED"            # Plan DAG updated by TaskPlanner
    STEP_FAILED           = "STEP_FAILED"
    STEP_BLOCKED          = "STEP_BLOCKED"
    MISSION_TERMINAL      = "MISSION_TERMINAL"        # COMPLETED / FAILED / CANCELLED


# ── Journal Record Dataclass ─────────────────────────────────────────────────

@dataclass
class JournalRecord:
    seq:              int
    prev_hash:        str
    timestamp:        float
    mission_id:       str
    step_id:          str
    event_type:       JournalEventType
    tool_name:        Optional[str]       = None
    idempotency_key:  Optional[str]       = None
    normalized_args:  Dict[str, Any]      = field(default_factory=dict)
    metadata:         Dict[str, Any]      = field(default_factory=dict)
    record_hash:      str                 = ""

    def compute_hash(self) -> str:
        """Computes deterministic SHA-256 over record content excluding record_hash."""
        payload = {
            "seq":             self.seq,
            "prev_hash":       self.prev_hash,
            "timestamp":       round(self.timestamp, 4),
            "mission_id":      self.mission_id,
            "step_id":         self.step_id,
            "event_type":      self.event_type.value if hasattr(self.event_type, "value") else str(self.event_type),
            "tool_name":       self.tool_name,
            "idempotency_key": self.idempotency_key,
            "normalized_args": self.normalized_args,
            "metadata":        self.metadata,
        }
        serialized = json.dumps(payload, sort_keys=True, separators=(',', ':'))
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "seq":             self.seq,
            "prev_hash":       self.prev_hash,
            "timestamp":       self.timestamp,
            "mission_id":      self.mission_id,
            "step_id":         self.step_id,
            "event_type":      self.event_type.value if hasattr(self.event_type, "value") else str(self.event_type),
            "tool_name":       self.tool_name,
            "idempotency_key": self.idempotency_key,
            "normalized_args": self.normalized_args,
            "metadata":        self.metadata,
            "record_hash":     self.record_hash,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict())

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> JournalRecord:
        ev_str = data.get("event_type", "EXECUTED")
        try:
            ev_type = JournalEventType(ev_str)
        except ValueError:
            ev_type = JournalEventType.EXECUTED

        rec = cls(
            seq              = int(data["seq"]),
            prev_hash        = data.get("prev_hash", "0" * 64),
            timestamp        = float(data.get("timestamp", time.time())),
            mission_id       = data["mission_id"],
            step_id          = data["step_id"],
            event_type       = ev_type,
            tool_name        = data.get("tool_name"),
            idempotency_key  = data.get("idempotency_key"),
            normalized_args  = data.get("normalized_args", {}),
            metadata         = data.get("metadata", {}),
            record_hash      = data.get("record_hash", ""),
        )
        return rec


# ── Mission Journal Manager ──────────────────────────────────────────────────

class MissionJournal:
    """
    Manages append-only JSONL files under data/missions/journals/{mission_id}.journal.jsonl.
    Guarantees WAL semantics with atomic disk flush and monotonic validation.
    """

    GENESIS_HASH = "0" * 64

    def __init__(self, mission_id: str, journal_dir: Optional[Path] = None, journals_dir: Optional[Path] = None) -> None:
        self.mission_id = mission_id
        target_dir = journal_dir or journals_dir
        if target_dir is None:
            base_dir = Path(__file__).resolve().parent.parent.parent
            self._dir = base_dir / "data" / "missions" / "journals"
        else:
            self._dir = Path(target_dir)

        self._dir.mkdir(parents=True, exist_ok=True)
        self.filepath = self._dir / f"{mission_id}.journal.jsonl"
        self._last_seq = 0
        self._last_hash = self.GENESIS_HASH
        self._initialized = False

    def _init_from_disk(self) -> List[JournalRecord]:
        """Reads and validates existing records on disk, establishing sequence and hash."""
        records, valid_lines, has_corruption = self.read_and_validate()
        if records:
            self._last_seq = records[-1].seq
            self._last_hash = records[-1].record_hash
        else:
            self._last_seq = 0
            self._last_hash = self.GENESIS_HASH
        self._initialized = True
        return records

    def _sync_append(
        self,
        step_id: Optional[str] = None,
        event_type: Optional[Any] = None,
        tool_name: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        normalized_args: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        tool_args: Optional[Dict[str, Any]] = None,
        payload: Optional[Dict[str, Any]] = None,
        fsync_now: bool = True,
        *args,
        **kwargs,
    ) -> JournalRecord:
        if not self._initialized:
            self._init_from_disk()

        # Handle positional args if passed like append(event_type, step_id, tool_name)
        # or append(step_id, event_type, ...)
        actual_event = event_type
        actual_step = step_id

        if args:
            all_pos = [step_id, event_type] + list(args)
            # Find JournalEventType or string event
            for p in all_pos:
                if isinstance(p, JournalEventType) or (isinstance(p, str) and hasattr(JournalEventType, p)):
                    actual_event = p
                elif isinstance(p, str) and not actual_step:
                    actual_step = p
                elif isinstance(p, str) and actual_step and not tool_name:
                    tool_name = p

        if isinstance(actual_event, str):
            try:
                actual_event = JournalEventType(actual_event)
            except ValueError:
                actual_event = JournalEventType.EXECUTED
        elif actual_event is None:
            actual_event = JournalEventType.EXECUTED

        meta = dict(metadata or {})
        if payload:
            meta.update(payload)
        nargs = dict(normalized_args or {})
        if tool_args:
            nargs.update(tool_args)

        self._last_seq += 1
        record = JournalRecord(
            seq              = self._last_seq,
            prev_hash        = self._last_hash,
            timestamp        = time.time(),
            mission_id       = self.mission_id,
            step_id          = actual_step or "unknown",
            event_type       = actual_event,
            tool_name        = tool_name,
            idempotency_key  = idempotency_key,
            normalized_args  = nargs,
            metadata         = meta,
        )
        record.record_hash = record.compute_hash()
        self._last_hash = record.record_hash

        line_str = json.dumps(record.to_dict()) + "\n"
        with open(self.filepath, "a", encoding="utf-8") as f:
            f.write(line_str)
            f.flush()
            if fsync_now:
                os.fsync(f.fileno())

        return record

    def append(self, *args, **kwargs) -> Any:
        """
        Appends a record to the mission WAL.
        Supports both direct synchronous call and awaitable coroutine usage.
        """
        record = self._sync_append(*args, **kwargs)
        
        # Return an object that is both a JournalRecord and awaitable
        class _AwaitableRecord(JournalRecord):
            def __await__(self):
                async def _inner():
                    return self
                return _inner().__await__()

        # Copy fields to awaitable subclass
        aw_rec = _AwaitableRecord(**record.__dict__)
        return aw_rec

    async def validate_integrity(self) -> Tuple[bool, str, List[str]]:
        """
        Validates the journal file integrity asynchronously.
        Returns: (is_valid, reason, corrupted_lines)
        """
        return await asyncio.to_thread(self._sync_validate_integrity)

    def _sync_validate_integrity(self) -> Tuple[bool, str, List[str]]:
        """Synchronously validates journal file integrity."""
        if not self.filepath.exists():
            return True, "Journal file does not exist (empty genesis)", []

        corrupted_lines: List[str] = []
        expected_seq = 1
        expected_prev_hash = self.GENESIS_HASH

        try:
            with open(self.filepath, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except Exception as exc:
            return False, f"Could not read journal file: {exc}", [str(exc)]

        for idx, line in enumerate(lines):
            line_clean = line.strip()
            if not line_clean:
                continue

            try:
                data = json.loads(line_clean)
                rec = JournalRecord.from_dict(data)

                if rec.seq != expected_seq:
                    return False, f"Sequence violation at line {idx+1}: got {rec.seq}, expected {expected_seq}", lines[idx:]

                if rec.prev_hash != expected_prev_hash:
                    return False, f"Hash chain violation at line {idx+1}: prev_hash {rec.prev_hash} != {expected_prev_hash}", lines[idx:]

                computed = rec.compute_hash()
                if rec.record_hash != computed:
                    return False, f"Hash mismatch at line {idx+1}: record_hash {rec.record_hash} != computed {computed}", lines[idx:]

                expected_seq = rec.seq + 1
                expected_prev_hash = rec.record_hash

            except Exception as exc:
                return False, f"Corrupted journal record at line {idx+1}: {exc}", lines[idx:]

        return True, "Journal integrity fully verified", []

    def read_and_validate(self) -> Tuple[List[JournalRecord], int, bool]:
        """
        Reads journal line by line, validating monotonic seq and hash chains.
        If a trailing corrupted/partial line is found, quarantines it.
        Returns: (valid_records, valid_line_count, had_corruption)
        """
        if not self.filepath.exists():
            return [], 0, False

        valid_records: List[JournalRecord] = []
        corrupted_lines: List[str] = []
        expected_seq = 1
        expected_prev_hash = self.GENESIS_HASH
        had_corruption = False

        with open(self.filepath, "r", encoding="utf-8") as f:
            lines = f.readlines()

        valid_byte_offset = 0
        valid_lines_count = 0

        for idx, line in enumerate(lines):
            line_clean = line.strip()
            if not line_clean:
                continue

            try:
                data = json.loads(line_clean)
                rec = JournalRecord.from_dict(data)

                # Validate sequence
                if rec.seq != expected_seq:
                    logger.error(
                        f"[Journal:{self.mission_id}] Sequence gap/duplicate at line {idx+1}: "
                        f"got {rec.seq}, expected {expected_seq}."
                    )
                    had_corruption = True
                    corrupted_lines.append(line)
                    break

                # Validate previous hash chain
                if rec.prev_hash != expected_prev_hash:
                    logger.error(
                        f"[Journal:{self.mission_id}] Hash chain violation at line {idx+1}: "
                        f"prev_hash {rec.prev_hash} != {expected_prev_hash}."
                    )
                    had_corruption = True
                    corrupted_lines.append(line)
                    break

                # Validate record self-hash
                computed = rec.compute_hash()
                if rec.record_hash != computed:
                    logger.error(
                        f"[Journal:{self.mission_id}] Record integrity mismatch at line {idx+1}: "
                        f"hash {rec.record_hash} != computed {computed}."
                    )
                    had_corruption = True
                    corrupted_lines.append(line)
                    break

                # Line is completely valid
                valid_records.append(rec)
                expected_seq = rec.seq + 1
                expected_prev_hash = rec.record_hash
                valid_lines_count += 1
                valid_byte_offset += len(line.encode("utf-8"))

            except Exception as exc:
                # Truncated or malformed JSON (power loss mid-write)
                logger.warning(
                    f"[Journal:{self.mission_id}] Trailing malformed record at line {idx+1}: {exc}."
                )
                had_corruption = True
                corrupted_lines.extend(lines[idx:])
                break

        # Quarantine trailing corrupted content if detected
        if had_corruption and corrupted_lines:
            self._quarantine_corrupted_data(corrupted_lines, valid_records)

        return valid_records, valid_lines_count, had_corruption

    def _quarantine_corrupted_data(
        self,
        corrupted_lines: List[str],
        valid_records: List[JournalRecord],
    ) -> None:
        """Saves corrupted bytes to .corrupt file and truncates journal to last valid record."""
        timestamp = int(time.time())
        corrupt_file = self._dir / f"{self.mission_id}.corrupt.{timestamp}.txt"
        try:
            with open(corrupt_file, "w", encoding="utf-8") as cf:
                cf.writelines(corrupted_lines)
            logger.info(f"[Journal:{self.mission_id}] Quarantined {len(corrupted_lines)} corrupt line(s) to {corrupt_file.name}")

            # Rewrite clean journal with valid records only
            with open(self.filepath, "w", encoding="utf-8") as jf:
                for r in valid_records:
                    jf.write(json.dumps(r.to_dict()) + "\n")
                jf.flush()
                os.fsync(jf.fileno())

        except Exception as q_exc:
            logger.error(f"[Journal:{self.mission_id}] Failed quarantining corrupt lines: {q_exc}")

    def get_latest_record(self) -> Optional[JournalRecord]:
        records, _, _ = self.read_and_validate()
        return records[-1] if records else None

    def get_records_for_step(self, step_id: str) -> List[JournalRecord]:
        records, _, _ = self.read_and_validate()
        return [r for r in records if r.step_id == step_id]
