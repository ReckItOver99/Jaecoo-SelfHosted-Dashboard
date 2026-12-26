"""SQLite store for telemetry samples and an activity log."""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    id            INTEGER PRIMARY KEY,
    ts            INTEGER NOT NULL,      -- when we read it (epoch s)
    frame_ts      INTEGER,               -- the car's own frame time (epoch s), if reported
    hv            INTEGER NOT NULL,      -- 1 = high voltage on (values are live, not stale)
    soc           REAL,                  -- battery %
    odometer      REAL,                  -- km
    range_ev      REAL,                  -- km
    range_fuel    REAL,                  -- km (PHEV)
    fuel_l        REAL,                  -- as the car sends it: % on a Jaecoo 7, litres on some
    ev_odometer   REAL,                  -- km driven on electric so far (`electricRange`)
    voltage       REAL,
    current       REAL,
    charge_power  REAL,                  -- kW
    charge_state  TEXT,                  -- 0 idle / 1 charging / 2 complete
    plugged       INTEGER,
    speed         REAL,
    avg_kwh_100   REAL,
    lat           REAL,
    lon           REAL,
    raw           TEXT
);
CREATE INDEX IF NOT EXISTS ix_samples_ts ON samples(ts);

CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY,
    ts      INTEGER NOT NULL,
    kind    TEXT NOT NULL,               -- command | auth | system | car
    name    TEXT,
    ok      INTEGER,
    detail  TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);

-- every change of a state / warning field the car reports (not continuous values like speed)
CREATE TABLE IF NOT EXISTS field_log (
    id      INTEGER PRIMARY KEY,
    ts      INTEGER NOT NULL,
    field   TEXT NOT NULL,
    value   TEXT,
    prev    TEXT,
    source  TEXT                         -- read | push
);
CREATE INDEX IF NOT EXISTS ix_field_log_ts ON field_log(ts);
"""

SAMPLE_COLS = ("ts", "frame_ts", "hv", "soc", "odometer", "range_ev", "range_fuel", "fuel_l", "ev_odometer",
               "voltage", "current", "charge_power", "charge_state", "plugged", "speed",
               "avg_kwh_100", "lat", "lon", "raw")


class DB:
    def __init__(self, path: Path):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.create_function(
            "REGEXP", 2, lambda pat, s: s is not None and re.search(pat, s, re.I) is not None, deterministic=True)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Add columns newer than the database, filling them in from the stored raw frames."""
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(samples)")}
        if "ev_odometer" not in cols:
            self._conn.execute("ALTER TABLE samples ADD COLUMN ev_odometer REAL")
            self._conn.execute(
                "UPDATE samples SET ev_odometer = NULLIF(CAST(json_extract(raw, '$.electricRange') AS REAL), 0) "
                "WHERE CASE WHEN json_valid(raw) THEN json_extract(raw, '$.electricRange') END IS NOT NULL")

    def add_sample(self, s: dict) -> None:
        row = [s.get(c) for c in SAMPLE_COLS]
        with self._lock:
            self._conn.execute(
                f"INSERT INTO samples ({','.join(SAMPLE_COLS)}) VALUES ({','.join('?' * len(SAMPLE_COLS))})",
                row)
            self._conn.commit()

    def last_sample(self) -> dict | None:
        with self._lock:
            r = self._conn.execute("SELECT * FROM samples ORDER BY ts DESC LIMIT 1").fetchone()
        return dict(r) if r else None

    def last_valid_sample(self) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM samples WHERE hv=1 AND soc IS NOT NULL ORDER BY ts DESC LIMIT 1").fetchone()
        return dict(r) if r else None

    def last_valid_raw(self) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT ts, raw FROM samples WHERE hv=1 AND raw IS NOT NULL ORDER BY ts DESC LIMIT 1").fetchone()
        return dict(r) if r else None

    def last_position(self) -> dict | None:
        with self._lock:
            r = self._conn.execute(
                "SELECT ts, lat, lon FROM samples WHERE lat IS NOT NULL AND lon IS NOT NULL "
                "ORDER BY ts DESC LIMIT 1").fetchone()
        return dict(r) if r else None

    def samples(self, since: int, until: int | None = None, with_raw: bool = False) -> list[dict]:
        cols = "*" if with_raw else ",".join(["id"] + [c for c in SAMPLE_COLS if c != "raw"])
        until = until or int(time.time()) + 1
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {cols} FROM samples WHERE ts >= ? AND ts <= ? ORDER BY ts", (since, until)).fetchall()
        return [dict(r) for r in rows]

    def add_event(self, kind: str, name: str, ok: bool | None, detail: str = "") -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO events (ts, kind, name, ok, detail) VALUES (?,?,?,?,?)",
                (int(time.time()), kind, name, None if ok is None else int(ok), detail[:1000]))
            self._conn.commit()

    def events(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events ORDER BY ts DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def events_between(self, since: int, until: int | None = None) -> list[dict]:
        until = until or int(time.time()) + 1
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE ts >= ? AND ts <= ? ORDER BY ts, id", (since, until)).fetchall()
        return [dict(r) for r in rows]

    def failed_commands(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE kind='command' AND ok=0 ORDER BY ts DESC, id DESC LIMIT ?",
                (limit,)).fetchall()
        return [dict(r) for r in rows]

    def count_events(self, kind: str, name: str, since: int) -> int:
        with self._lock:
            r = self._conn.execute("SELECT COUNT(*) FROM events WHERE kind=? AND name=? AND ts>=?",
                                   (kind, name, since)).fetchone()
        return int(r[0])

    def raw_at(self, ts: int) -> dict:
        """The car's raw frame at or just before ts ({} if none)."""
        with self._lock:
            r = self._conn.execute("SELECT raw FROM samples WHERE ts <= ? AND raw IS NOT NULL "
                                   "ORDER BY ts DESC LIMIT 1", (ts,)).fetchone()
        try:
            v = json.loads(r["raw"]) if r else {}
        except ValueError:
            v = {}
        return v if isinstance(v, dict) else {}

    def log_fields(self, ts: int, changes: list[tuple], source: str) -> None:
        """changes: (field, value, prev)."""
        if not changes:
            return
        with self._lock:
            self._conn.executemany(
                "INSERT INTO field_log (ts, field, value, prev, source) VALUES (?,?,?,?,?)",
                [(ts, f, v, p, source) for f, v, p in changes])
            self._conn.commit()

    def field_last_values(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT field, value FROM field_log WHERE id IN (SELECT MAX(id) FROM field_log GROUP BY field)"
            ).fetchall()
        return {r["field"]: r["value"] for r in rows}

    def field_changes(self, limit: int = 300, fields_like: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM field_log", []
        if fields_like:
            q += " WHERE field IN (SELECT DISTINCT field FROM field_log WHERE field REGEXP ?)"
            args.append(fields_like)
        q += " ORDER BY ts DESC, id DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._conn.execute(q, args).fetchall()
        return [dict(r) for r in rows]

    def export_samples_csv_rows(self, since: int, fuel_is_percent: bool = False):
        rows = self.samples(since)
        cols = [c for c in SAMPLE_COLS if c != "raw"]
        yield ",".join("fuel_pct" if c == "fuel_l" and fuel_is_percent else c for c in cols) + "\n"
        for r in rows:
            yield ",".join("" if r.get(c) is None else str(r.get(c)) for c in cols) + "\n"


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)
