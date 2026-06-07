from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Optional


class JobStore:
    def __init__(self, db_path: str = "jobs.db"):
        self._db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS jobs (
                        filename   TEXT PRIMARY KEY,
                        status     TEXT NOT NULL DEFAULT '',
                        step       TEXT NOT NULL DEFAULT '',
                        progress   INTEGER NOT NULL DEFAULT 0,
                        metadata   TEXT NOT NULL DEFAULT '{}',
                        updated_at TEXT NOT NULL DEFAULT ''
                    )
                    """
                )
                conn.commit()

    def upsert(
        self,
        filename: str,
        status: Optional[str] = None,
        step: Optional[str] = None,
        progress: Optional[int] = None,
        metadata: Optional[dict] = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO jobs (filename, updated_at) VALUES (?, ?)",
                    (filename, now),
                )
                updates: dict = {"updated_at": now}
                if status is not None:
                    updates["status"] = status
                if step is not None:
                    updates["step"] = step
                if progress is not None:
                    updates["progress"] = progress
                if metadata is not None:
                    updates["metadata"] = json.dumps(metadata)
                set_clause = ", ".join(f"{k} = ?" for k in updates)
                conn.execute(
                    f"UPDATE jobs SET {set_clause} WHERE filename = ?",
                    [*updates.values(), filename],
                )
                conn.commit()

    def get(self, filename: str) -> Optional[dict]:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM jobs WHERE filename = ?", (filename,)
                ).fetchone()
        if row is None:
            return None
        return self._row_to_dict(row)

    def list_all(self) -> list:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY updated_at DESC"
                ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def delete(self, filename: str) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM jobs WHERE filename = ?", (filename,))
                conn.commit()

    def clear(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute("DELETE FROM jobs")
                conn.commit()

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict:
        d = dict(row)
        try:
            d["metadata"] = json.loads(d["metadata"])
        except (json.JSONDecodeError, KeyError):
            d["metadata"] = {}
        return d
