"""SQLite persistence for cutting orders, measurements and actual reports."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Iterator

DB_PATH = os.environ.get("DB_PATH", "data/cutting.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS material_lots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'raw',          -- raw | cut_piece
    width_mm REAL NOT NULL,
    depth_mm REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'available',  -- available | consumed
    source_order_id INTEGER,
    geometry_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    parent_id INTEGER REFERENCES orders(id),
    chain_root_id INTEGER,
    status TEXT NOT NULL,                      -- planned | infeasible | reported
    source TEXT NOT NULL DEFAULT 'direct',     -- direct | derived_remnant | derived_new_slab
    strategy TEXT,
    switched_material INTEGER NOT NULL DEFAULT 0,
    raw_width_mm REAL NOT NULL,
    raw_depth_mm REAL NOT NULL,
    gap_min_mm REAL NOT NULL DEFAULT 0,
    gap_max_mm REAL NOT NULL,
    material_lot_id INTEGER REFERENCES material_lots(id),
    plan_json TEXT NOT NULL,
    latest_version INTEGER NOT NULL DEFAULT 1,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS measurement_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    source TEXT NOT NULL,                      -- initial | remeasure | report
    note TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(order_id, version)
);

CREATE TABLE IF NOT EXISTS measurement_points (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id INTEGER NOT NULL REFERENCES measurement_versions(id) ON DELETE CASCADE,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    y_mm REAL NOT NULL,
    left_x_mm REAL NOT NULL,
    right_x_mm REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS actual_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id) ON DELETE CASCADE,
    reporter TEXT,
    note TEXT,
    payload_json TEXT NOT NULL,
    actual_lines_json TEXT NOT NULL,
    remnant_json TEXT NOT NULL,
    report_hash TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS installation_certificates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id) ON DELETE CASCADE,
    code TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'issued',     -- issued | needs_recheck
    measurement_version INTEGER NOT NULL,       -- 签发依据的测量版号
    left_limit_mm_per_mm REAL NOT NULL,         -- 签发时左侧每毫米横移上限
    right_limit_mm_per_mm REAL NOT NULL,        -- 签发时右侧每毫米横移上限
    verification_json TEXT NOT NULL,            -- 签发时完整核验依据（快照）
    reporter TEXT,
    note TEXT,
    issued_at TEXT NOT NULL,
    recheck_reason TEXT,
    recheck_marked_at TEXT
);

CREATE TABLE IF NOT EXISTS order_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    event_type TEXT NOT NULL,
    detail_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_parent ON orders(parent_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_points_order ON measurement_points(order_id);
CREATE INDEX IF NOT EXISTS idx_events_order ON order_events(order_id);
CREATE INDEX IF NOT EXISTS idx_cert_order ON installation_certificates(order_id);
"""

# A few same-spec stock slabs so the "switch to another same-spec blank"
# path has concrete inventory to allocate.  The derive endpoint also
# auto-provisions a matching lot when the requested spec is not seeded.
SEED_LOTS = [
    ("RAW-1000x180-SEED1", 1000.0, 180.0),
    ("RAW-1000x180-SEED2", 1000.0, 180.0),
    ("RAW-1200x300-SEED1", 1200.0, 300.0),
    ("RAW-900x160-SEED1", 900.0, 160.0),
]


def connect(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or DB_PATH
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def get_db() -> Iterator[sqlite3.Connection]:
    """Request-scoped connection.

    Write operations commit explicitly inside the service/route BEFORE the
    response is produced (see services.py).  This keeps commit visibility
    deterministic for clients that immediately issue the next request.  The
    connection is always closed here; closing rolls back any leftover
    transaction.
    """
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def init_db(db_path: str | None = None) -> None:
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA journal_mode = WAL")
        now = _now()
        for code, w, d in SEED_LOTS:
            exists = conn.execute(
                "SELECT 1 FROM material_lots WHERE code = ?", (code,)
            ).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO material_lots(code, kind, width_mm, depth_mm, status, created_at)"
                    " VALUES (?, 'raw', ?, ?, 'available', ?)",
                    (code, w, d, now),
                )
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="seconds")
