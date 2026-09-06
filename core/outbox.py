"""
Durable Outbox Subsystem for J.A.R.V.I.S.
Provides persistent SQLite-backed storage for durable distributed events:
- Guarantees at-least-once delivery to disconnected endpoints
- Tracks per-device highest contiguous acknowledged sequence number
- Supports reconnect synchronization and replay
- Prunes acknowledged and expired events
"""

from __future__ import annotations
import datetime
import json
import logging
import sqlite3
from pathlib import Path
from typing import List, Optional

from core.distributed_events import JARVISEventEnvelope

logger = logging.getLogger("core.outbox")


class DurableOutboxStore:
    """
    SQLite-backed transactional durable outbox for peer device events.
    Stored at `data/events/outbox.db`.
    """

    def __init__(self, db_path: str = "data/events/outbox.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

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
                CREATE TABLE IF NOT EXISTS durable_events (
                    event_id TEXT PRIMARY KEY,
                    destination_device TEXT NOT NULL,
                    sequence_num INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    timestamp_utc TEXT NOT NULL,
                    expiry_utc TEXT,
                    is_acknowledged INTEGER DEFAULT 0,
                    acknowledged_at TEXT,
                    envelope_json TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_outbox_dest_seq 
                ON durable_events (destination_device, sequence_num)
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS device_ack_state (
                    device_id TEXT PRIMARY KEY,
                    highest_acked_seq INTEGER DEFAULT 0,
                    last_synced_at TEXT NOT NULL
                )
            """)
            conn.commit()

    def enqueue(self, envelope: JARVISEventEnvelope) -> bool:
        """Stores a durable event in the outbox for the destination device."""
        if not envelope.durable:
            raise ValueError("Only durable events may be enqueued into DurableOutboxStore.")

        try:
            with self._get_conn() as conn:
                conn.execute("""
                    INSERT OR REPLACE INTO durable_events (
                        event_id, destination_device, sequence_num, event_type,
                        priority, timestamp_utc, expiry_utc, envelope_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    envelope.event_id,
                    envelope.destination_device,
                    envelope.sequence_num,
                    envelope.event_type,
                    envelope.priority.value,
                    envelope.timestamp_utc,
                    envelope.expiry_utc,
                    envelope.to_json()
                ))
                conn.commit()
            return True
        except Exception as e:
            logger.error(f"Failed to enqueue event {envelope.event_id} into outbox: {e}")
            return False

    def get_unacknowledged(
        self,
        device_id: str,
        since_seq: int = 0,
        limit: int = 100
    ) -> List[JARVISEventEnvelope]:
        """
        Retrieves unacknowledged events for a device where sequence_num > since_seq.
        Filters out expired events.
        """
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        results: List[JARVISEventEnvelope] = []

        with self._get_conn() as conn:
            cursor = conn.execute("""
                SELECT envelope_json FROM durable_events
                WHERE destination_device = ?
                  AND sequence_num > ?
                  AND is_acknowledged = 0
                  AND (expiry_utc IS NULL OR expiry_utc > ?)
                ORDER BY sequence_num ASC
                LIMIT ?
            """, (device_id, since_seq, now_iso, limit))

            for row in cursor.fetchall():
                try:
                    envelope = JARVISEventEnvelope.from_json(row["envelope_json"])
                    results.append(envelope)
                except Exception as e:
                    logger.error(f"Corrupted event in outbox: {e}")

        return results

    def acknowledge(self, device_id: str, ack_sequence_num: int) -> int:
        """
        Marks all events up to ack_sequence_num as acknowledged for this device.
        Updates device_ack_state with the highest contiguous ack.
        """
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with self._get_conn() as conn:
            # Update events
            cursor = conn.execute("""
                UPDATE durable_events
                SET is_acknowledged = 1, acknowledged_at = ?
                WHERE destination_device = ?
                  AND sequence_num <= ?
                  AND is_acknowledged = 0
            """, (now_iso, device_id, ack_sequence_num))
            updated_count = cursor.rowcount

            # Update device ack state
            conn.execute("""
                INSERT INTO device_ack_state (device_id, highest_acked_seq, last_synced_at)
                VALUES (?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    highest_acked_seq = MAX(highest_acked_seq, excluded.highest_acked_seq),
                    last_synced_at = excluded.last_synced_at
            """, (device_id, ack_sequence_num, now_iso))
            conn.commit()

        logger.debug(f"Acknowledged {updated_count} events for device {device_id} up to seq {ack_sequence_num}")
        return updated_count

    def get_highest_acked_seq(self, device_id: str) -> int:
        with self._get_conn() as conn:
            cursor = conn.execute("""
                SELECT highest_acked_seq FROM device_ack_state WHERE device_id = ?
            """, (device_id,))
            row = cursor.fetchone()
            return int(row["highest_acked_seq"]) if row else 0

    def prune_acknowledged_and_expired(self, retain_acked_seconds: int = 86400) -> int:
        """
        Deletes events that were acknowledged more than retain_acked_seconds ago,
        or events whose expiry_utc has passed.
        """
        now_dt = datetime.datetime.now(datetime.timezone.utc)
        cutoff_acked = (now_dt - datetime.timedelta(seconds=retain_acked_seconds)).isoformat()
        now_iso = now_dt.isoformat()

        with self._get_conn() as conn:
            cursor = conn.execute("""
                DELETE FROM durable_events
                WHERE (is_acknowledged = 1 AND acknowledged_at < ?)
                   OR (expiry_utc IS NOT NULL AND expiry_utc < ?)
            """, (cutoff_acked, now_iso))
            deleted = cursor.rowcount
            conn.commit()

        return deleted
