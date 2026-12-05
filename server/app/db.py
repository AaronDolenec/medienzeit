"""SQLite access (stdlib sqlite3, WAL). One short-lived connection per unit of work."""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS intervals (
  device TEXT NOT NULL,
  kind   TEXT NOT NULL CHECK (kind IN ('net','app','poll')),
  app    TEXT NOT NULL DEFAULT '',
  start  INTEGER NOT NULL,   -- unix seconds UTC
  end    INTEGER NOT NULL,
  PRIMARY KEY (device, kind, start)
);
CREATE INDEX IF NOT EXISTS idx_intervals_end ON intervals(end);
CREATE TABLE IF NOT EXISTS apps  (exe TEXT PRIMARY KEY, label TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS devices (
  id         TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  type       TEXT NOT NULL CHECK (type IN ('tv','laptop')),
  macs       TEXT NOT NULL DEFAULT '',
  token_hash TEXT UNIQUE,
  created    INTEGER NOT NULL
);
"""

FRITZ_DEVICE = "_fritz"
SESSION_GAP = 180  # seconds; a gap up to this length continues an interval
PURGE_EVERY = 86400


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=10000")
    return conn


@contextmanager
def transaction(path: Path | str) -> Iterator[sqlite3.Connection]:
    conn = connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    finally:
        conn.close()


def init_db(path: Path | str) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
    finally:
        conn.close()


def extend_interval(
    conn: sqlite3.Connection, device: str, kind: str, now: int, gap: int = SESSION_GAP
) -> None:
    """Extend the latest interval if it ended at most `gap` seconds ago, else start a new one."""
    row = conn.execute(
        "SELECT start, end FROM intervals WHERE device = ? AND kind = ? AND end >= ? "
        "ORDER BY end DESC LIMIT 1",
        (device, kind, now - gap),
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE intervals SET end = MAX(end, ?) WHERE device = ? AND kind = ? AND start = ?",
            (now, device, kind, row[0]),
        )
    else:
        conn.execute(
            "INSERT OR IGNORE INTO intervals (device, kind, start, end) VALUES (?, ?, ?, ?)",
            (device, kind, now, now),
        )


def get_state(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO state (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def purge_if_due(conn: sqlite3.Connection, now: int, retention_days: int) -> int | None:
    """Delete intervals that ended before the retention window, at most once a day.

    Returns the number of deleted rows, or None if no purge was due.
    """
    last = get_state(conn, "last_purge")
    if last is not None and now - int(last) < PURGE_EVERY:
        return None
    cutoff = now - retention_days * 86400
    deleted = conn.execute("DELETE FROM intervals WHERE end < ?", (cutoff,)).rowcount
    set_state(conn, "last_purge", str(now))
    return deleted


# --- reads ------------------------------------------------------------------

def fetch_intervals(
    conn: sqlite3.Connection, device: str, kind: str, lo: int, hi: int
) -> list[tuple[int, int]]:
    """Intervals of (device, kind) touching [lo, hi)."""
    return conn.execute(
        "SELECT start, end FROM intervals WHERE device = ? AND kind = ? AND end >= ? AND start < ? "
        "ORDER BY start",
        (device, kind, lo, hi),
    ).fetchall()


def fetch_app_intervals(
    conn: sqlite3.Connection, device: str, lo: int, hi: int
) -> list[tuple[int, int, str]]:
    return conn.execute(
        "SELECT start, end, app FROM intervals WHERE device = ? AND kind = 'app' AND end >= ? "
        "AND start < ? ORDER BY start",
        (device, lo, hi),
    ).fetchall()


def latest_interval(
    conn: sqlite3.Connection, device: str, kind: str, now: int | None = None
) -> tuple[int, int] | None:
    """Most recent interval; with `now`, intervals starting in the future are ignored."""
    if now is None:
        now = 2**62
    return conn.execute(
        "SELECT start, end FROM intervals WHERE device = ? AND kind = ? AND start <= ? "
        "ORDER BY end DESC LIMIT 1",
        (device, kind, now),
    ).fetchone()


def app_labels(conn: sqlite3.Connection) -> dict[str, str]:
    return dict(conn.execute("SELECT exe, label FROM apps").fetchall())


# --- devices ------------------------------------------------------------------

DEVICE_TYPES = ("tv", "laptop")


@dataclass(frozen=True)
class Device:
    id: str
    name: str
    type: str  # tv = any WLAN-only device, laptop = Windows client
    macs: tuple[str, ...]
    has_token: bool = False


def _device(row) -> Device:
    return Device(row[0], row[1], row[2], tuple(m for m in row[3].split(",") if m), row[4] is not None)


_DEVICE_COLS = "id, name, type, macs, token_hash"


def list_devices(conn: sqlite3.Connection) -> list[Device]:
    rows = conn.execute(f"SELECT {_DEVICE_COLS} FROM devices ORDER BY created, id").fetchall()
    return [_device(r) for r in rows]


def get_device(conn: sqlite3.Connection, device_id: str) -> Device | None:
    row = conn.execute(f"SELECT {_DEVICE_COLS} FROM devices WHERE id = ?", (device_id,)).fetchone()
    return _device(row) if row else None


def create_device(conn: sqlite3.Connection, name: str, type_: str) -> str:
    device_id = secrets.token_hex(6)
    conn.execute(
        "INSERT INTO devices (id, name, type, created) VALUES (?, ?, ?, ?)",
        (device_id, name, type_, int(time.time())),
    )
    return device_id


def update_device(conn: sqlite3.Connection, device_id: str, name: str, macs: list[str]) -> None:
    conn.execute(
        "UPDATE devices SET name = ?, macs = ? WHERE id = ?", (name, ",".join(macs), device_id)
    )


def delete_device(conn: sqlite3.Connection, device_id: str) -> None:
    """Remove the device together with all recorded times."""
    conn.execute("DELETE FROM devices WHERE id = ?", (device_id,))
    conn.execute("DELETE FROM intervals WHERE device = ?", (device_id,))
    conn.execute("DELETE FROM state WHERE key = ?", (f"agent_last_seen:{device_id}",))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token(conn: sqlite3.Connection, device_id: str) -> str:
    """Create a new client key for a laptop; the previous key stops working."""
    token = secrets.token_urlsafe(32)
    conn.execute("UPDATE devices SET token_hash = ? WHERE id = ?", (hash_token(token), device_id))
    return token


def device_by_token(conn: sqlite3.Connection, token: str) -> Device | None:
    row = conn.execute(
        f"SELECT {_DEVICE_COLS} FROM devices WHERE token_hash = ? AND type = 'laptop'",
        (hash_token(token),),
    ).fetchone()
    return _device(row) if row else None
