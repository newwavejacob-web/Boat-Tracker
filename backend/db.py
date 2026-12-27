"""SQLite (WAL mode) persistence for AIS milestone events and vessel position snapshots."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "tracker.db"
RETENTION_SECONDS = 24 * 3600  # 24 hours


def _iso_to_epoch(iso_str: str | None) -> float:
    if not iso_str:
        return time.time()
    try:
        return datetime.fromisoformat(iso_str).timestamp()
    except ValueError:
        return time.time()


class TrackerDB:
    """Thread-safe SQLite WAL persistence for vessel snapshots and milestone events."""

    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH) -> None:
        self.db_path = Path(db_path)
        self._write_lock = threading.Lock()
        self._write_conn: sqlite3.Connection | None = None

    def init(self) -> None:
        """Create database directory, enable WAL mode, and ensure schema/indexes exist."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            check_same_thread=False,
        )
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")

        with conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS milestone_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    event_type TEXT NOT NULL,
                    mmsi TEXT NOT NULL,
                    bol_number TEXT NOT NULL,
                    zone TEXT NOT NULL,
                    payload_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_milestone_events_timestamp
                    ON milestone_events (timestamp DESC);

                CREATE TABLE IF NOT EXISTS vessel_snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp REAL NOT NULL,
                    mmsi TEXT NOT NULL,
                    lat REAL NOT NULL,
                    lon REAL NOT NULL,
                    sog REAL NOT NULL,
                    heading REAL,
                    zone TEXT NOT NULL,
                    dwell_minutes REAL NOT NULL,
                    delay_risk INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_vessel_snapshots_timestamp
                    ON vessel_snapshots (timestamp);
                """
            )

        self._write_conn = conn

    def close(self) -> None:
        """Close the persistent writer connection cleanly."""
        with self._write_lock:
            if self._write_conn is not None:
                self._write_conn.close()
                self._write_conn = None

    def _connect_reader(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=10.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA query_only=ON;")
        return conn

    def insert_milestone_events(self, events: list[dict[str, Any]]) -> None:
        """Persist one or more milestone events inside a single transaction."""
        if not events or self._write_conn is None:
            return

        rows = [
            (
                _iso_to_epoch(ev.get("timestamp")),
                str(ev.get("event_type") or ""),
                str(ev.get("mmsi") or ""),
                str(ev.get("bol_number") or ""),
                str(ev.get("zone") or ""),
                json.dumps(ev),
            )
            for ev in events
        ]

        with self._write_lock:
            if self._write_conn is None:
                return
            with self._write_conn:
                self._write_conn.executemany(
                    """
                    INSERT INTO milestone_events (
                        timestamp, event_type, mmsi, bol_number, zone, payload_json
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )

    def insert_vessel_snapshots(
        self,
        snapshot_ts: float,
        vessels: list[dict[str, Any]],
    ) -> int:
        """Batch-insert all vessel positions for ``snapshot_ts`` in a single transaction."""
        if not vessels or self._write_conn is None:
            return 0

        rows = [
            (
                snapshot_ts,
                str(v["mmsi"]),
                float(v["lat"]),
                float(v["lon"]),
                float(v.get("sog") or 0.0),
                float(v["course"]) if v.get("course") is not None else (
                    float(v["heading"]) if v.get("heading") is not None else None
                ),
                str(v.get("zone") or "IN_TRANSIT"),
                float(v.get("dwell_minutes") or 0.0),
                1 if v.get("delay_risk") else 0,
            )
            for v in vessels
        ]

        with self._write_lock:
            if self._write_conn is None:
                return 0
            with self._write_conn:
                self._write_conn.executemany(
                    """
                    INSERT INTO vessel_snapshots (
                        timestamp, mmsi, lat, lon, sog, heading, zone, dwell_minutes, delay_risk
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
        return len(rows)

    def cleanup_old_records(self, max_age_seconds: float = RETENTION_SECONDS) -> tuple[int, int]:
        """Delete milestone events and vessel snapshots older than ``max_age_seconds``."""
        if self._write_conn is None:
            return 0, 0

        cutoff = time.time() - max_age_seconds
        with self._write_lock:
            if self._write_conn is None:
                return 0, 0
            with self._write_conn:
                cur_events = self._write_conn.execute(
                    "DELETE FROM milestone_events WHERE timestamp < ?",
                    (cutoff,),
                )
                cur_snaps = self._write_conn.execute(
                    "DELETE FROM vessel_snapshots WHERE timestamp < ?",
                    (cutoff,),
                )
                return cur_events.rowcount, cur_snaps.rowcount

    def get_recent_events(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return up to ``limit`` most recent persisted milestone events (newest first)."""
        if not self.db_path.exists():
            return []

        capped = max(1, min(int(limit), 200))
        conn = self._connect_reader()
        try:
            rows = conn.execute(
                """
                SELECT payload_json
                FROM milestone_events
                ORDER BY timestamp DESC, id DESC
                LIMIT ?
                """,
                (capped,),
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                try:
                    result.append(json.loads(row["payload_json"]))
                except (TypeError, ValueError):
                    continue
            return result
        finally:
            conn.close()

    def get_history_range(self) -> dict[str, Any]:
        """Return min/max snapshot Unix timestamps and distinct snapshot count."""
        if not self.db_path.exists():
            return {"min_ts": 0.0, "max_ts": 0.0, "snapshot_count": 0}

        conn = self._connect_reader()
        try:
            row = conn.execute(
                """
                SELECT
                    MIN(timestamp) AS min_ts,
                    MAX(timestamp) AS max_ts,
                    COUNT(DISTINCT timestamp) AS snapshot_count
                FROM vessel_snapshots
                """
            ).fetchone()
            if row is None or not row["snapshot_count"]:
                return {"min_ts": 0.0, "max_ts": 0.0, "snapshot_count": 0}
            return {
                "min_ts": float(row["min_ts"]),
                "max_ts": float(row["max_ts"]),
                "snapshot_count": int(row["snapshot_count"]),
            }
        finally:
            conn.close()

    def get_nearest_snapshot(self, target_ts: float | None = None) -> dict[str, Any] | None:
        """Return all vessel rows at the snapshot timestamp nearest ``target_ts``."""
        if not self.db_path.exists():
            return None

        conn = self._connect_reader()
        try:
            if target_ts is None:
                ts_row = conn.execute(
                    """
                    SELECT timestamp
                    FROM vessel_snapshots
                    ORDER BY timestamp DESC
                    LIMIT 1
                    """
                ).fetchone()
            else:
                ts_row = conn.execute(
                    """
                    SELECT timestamp
                    FROM vessel_snapshots
                    ORDER BY ABS(timestamp - ?) ASC
                    LIMIT 1
                    """,
                    (float(target_ts),),
                ).fetchone()

            if ts_row is None:
                return None

            nearest_ts = float(ts_row["timestamp"])
            rows = conn.execute(
                """
                SELECT mmsi, lat, lon, sog, heading, zone, dwell_minutes, delay_risk
                FROM vessel_snapshots
                WHERE timestamp = ?
                """,
                (nearest_ts,),
            ).fetchall()

            return {
                "ts": nearest_ts,
                "rows": [dict(r) for r in rows],
            }
        finally:
            conn.close()
