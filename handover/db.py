"""SQLite schema and helpers.

Three systems of record are modelled separately on purpose, because that
separation is the whole point: inventory, tickets and the physical world
disagree, and nobody notices until someone walks the row.

  inventory  - what the asset database thinks (a NetBox stand-in)
  ticket     - what the workflow tool thinks (a ServiceNow stand-in)
  scan       - what is actually in the rack (a tech's barcode walk)
"""

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS rack (
    rack_id       TEXT PRIMARY KEY,
    site          TEXT NOT NULL,
    row_label     TEXT NOT NULL,
    ru_capacity   INTEGER NOT NULL,
    power_kw_cap  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS request (
    request_id    TEXT PRIMARY KEY,
    requester     TEXT NOT NULL,
    team          TEXT NOT NULL,
    site          TEXT NOT NULL,
    qty           INTEGER NOT NULL,
    model         TEXT NOT NULL,
    needed_by     TEXT,
    justification TEXT,
    status        TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    raw_email     TEXT
);

-- The asset database's view of the world.
CREATE TABLE IF NOT EXISTS inventory (
    asset_id      TEXT PRIMARY KEY,
    request_id    TEXT,
    serial        TEXT,
    model         TEXT,
    hostname      TEXT,
    rack_id       TEXT,
    ru            INTEGER,
    status        TEXT NOT NULL,
    owner_team    TEXT,
    power_kw      REAL DEFAULT 0.45,
    updated_at    TEXT
);

-- The workflow tool's view of the world.
CREATE TABLE IF NOT EXISTS ticket (
    ticket_id     TEXT PRIMARY KEY,
    asset_id      TEXT,
    request_id    TEXT,
    stage         TEXT NOT NULL,
    assignee_team TEXT,
    opened_at     TEXT NOT NULL,
    stage_since   TEXT NOT NULL,
    closed_at     TEXT,
    notes         TEXT
);

-- Every stage transition that was actually recorded, in order.
CREATE TABLE IF NOT EXISTS ticket_event (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id     TEXT NOT NULL,
    stage         TEXT NOT NULL,
    at            TEXT NOT NULL
);

-- The floor walk. One row per asset actually seen in a rack.
CREATE TABLE IF NOT EXISTS scan (
    scan_id       TEXT PRIMARY KEY,
    asset_id      TEXT,
    serial_seen   TEXT,
    rack_id       TEXT,
    ru            INTEGER,
    cabled        INTEGER NOT NULL DEFAULT 0,
    powered       INTEGER NOT NULL DEFAULT 0,
    scanned_at    TEXT NOT NULL
);

-- Ground truth for the eval set: what the seeder deliberately broke.
CREATE TABLE IF NOT EXISTS planted (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL,
    asset_id      TEXT,
    ticket_id     TEXT,
    request_id    TEXT,
    rack_id       TEXT,
    expect_team   TEXT,
    note          TEXT
);

CREATE TABLE IF NOT EXISTS run (
    run_id        TEXT PRIMARY KEY,
    started_at    TEXT NOT NULL,
    records       INTEGER NOT NULL,
    findings      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS finding (
    finding_id    TEXT PRIMARY KEY,
    run_id        TEXT NOT NULL,
    kind          TEXT NOT NULL,
    severity      TEXT NOT NULL,
    asset_id      TEXT,
    ticket_id     TEXT,
    request_id    TEXT,
    rack_id       TEXT,
    summary       TEXT NOT NULL,
    evidence      TEXT NOT NULL,
    first_seen    TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'open',
    caught_by     TEXT NOT NULL DEFAULT 'checker'
);

-- Nothing the model produces is applied until a person approves this row.
CREATE TABLE IF NOT EXISTS proposal (
    proposal_id   TEXT PRIMARY KEY,
    finding_id    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    model         TEXT,
    likely_cause  TEXT,
    owner_team    TEXT,
    confidence    REAL,
    draft_message TEXT,
    target_table  TEXT,
    target_id     TEXT,
    diff          TEXT NOT NULL,
    verify        TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending',
    decided_at    TEXT,
    decided_by    TEXT,
    decision_note TEXT
);

CREATE TABLE IF NOT EXISTS audit (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            TEXT NOT NULL,
    actor         TEXT NOT NULL,
    action        TEXT NOT NULL,
    object_type   TEXT,
    object_id     TEXT,
    before        TEXT,
    after         TEXT
);

CREATE INDEX IF NOT EXISTS idx_finding_run ON finding(run_id);
CREATE INDEX IF NOT EXISTS idx_ticket_asset ON ticket(asset_id);
CREATE INDEX IF NOT EXISTS idx_scan_asset ON scan(asset_id);
"""


def connect(path=None):
    conn = sqlite3.connect(path or config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init(path=None, reset=False):
    target = path or config.DB_PATH
    if reset and os.path.exists(target):
        os.remove(target)
    conn = connect(target)
    conn.executescript(SCHEMA)
    conn.commit()
    return conn


def audit(conn, actor, action, object_type=None, object_id=None,
          before=None, after=None, at=None):
    from handover.clock import now_iso
    conn.execute(
        "INSERT INTO audit (at, actor, action, object_type, object_id, before, after)"
        " VALUES (?,?,?,?,?,?,?)",
        (at or now_iso(), actor, action, object_type, object_id,
         json.dumps(before) if before is not None else None,
         json.dumps(after) if after is not None else None),
    )


def rows(conn, sql, args=()):
    return [dict(r) for r in conn.execute(sql, args).fetchall()]


def one(conn, sql, args=()):
    r = conn.execute(sql, args).fetchone()
    return dict(r) if r else None
