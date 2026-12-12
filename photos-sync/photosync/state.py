"""Small SQLite store: what has been uploaded, API requests used per day, exports fetched."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# Google resets the Photos API daily quota at midnight Pacific Time.
QUOTA_TZ = ZoneInfo("America/Los_Angeles")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS uploaded (
    path TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    album TEXT NOT NULL,
    uploaded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quota (
    day TEXT PRIMARY KEY,
    requests INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS exports (
    name TEXT PRIMARY KEY,
    size INTEGER NOT NULL,
    status TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    detail TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class State:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    # uploads
    def is_uploaded(self, path: str, size: int, album: str) -> bool:
        row = self.db.execute("SELECT size, album FROM uploaded WHERE path = ?", (path,)).fetchone()
        return bool(row) and row[0] == size and row[1] == album

    def mark_uploaded(self, items: list[tuple[str, int, str]]) -> None:
        now = _now()
        self.db.executemany(
            "INSERT OR REPLACE INTO uploaded(path, size, album, uploaded_at) VALUES (?, ?, ?, ?)",
            [(p, s, a, now) for p, s, a in items],
        )
        self.db.commit()

    def uploaded_count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM uploaded").fetchone()[0]

    # quota
    @staticmethod
    def quota_day(now: datetime | None = None) -> str:
        return (now or datetime.now(timezone.utc)).astimezone(QUOTA_TZ).date().isoformat()

    def requests_used(self, now: datetime | None = None) -> int:
        row = self.db.execute("SELECT requests FROM quota WHERE day = ?", (self.quota_day(now),)).fetchone()
        return row[0] if row else 0

    def add_requests(self, n: int, now: datetime | None = None) -> None:
        day = self.quota_day(now)
        self.db.execute(
            "INSERT INTO quota(day, requests) VALUES (?, ?) "
            "ON CONFLICT(day) DO UPDATE SET requests = requests + excluded.requests",
            (day, n),
        )
        self.db.commit()

    # meta
    def get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
        self.db.commit()

    # exports
    def export_status(self, name: str) -> str | None:
        row = self.db.execute("SELECT status FROM exports WHERE name = ?", (name,)).fetchone()
        return row[0] if row else None

    def set_export(self, name: str, size: int, status: str, detail: str = "") -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO exports(name, size, status, updated_at, detail) VALUES (?, ?, ?, ?, ?)",
            (name, size, status, _now(), detail),
        )
        self.db.commit()

    def exports(self) -> list[tuple]:
        return self.db.execute("SELECT name, size, status, updated_at, detail FROM exports ORDER BY name").fetchall()
