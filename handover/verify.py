"""Code that checks the model's work.

Every proposal is re-read by plain Python before it reaches the approval
queue. The checks here are not "does this look reasonable" - they are
questions with a database answer: does this id exist, is this serial real, is
this field writable, does this change contradict the floor scan.

A proposal that fails a hard check is marked `blocked` and cannot be approved
from the queue. A soft flag still reaches a person, carrying the warning.
"""

import json
import re

from handover import db
from handover.clock import parse, now_iso, business_days_between
from handover.triage import WRITABLE
import config

ID_PATTERNS = {
    "inventory": (re.compile(r"\bAST-\d+\b"), "asset_id"),
    "ticket": (re.compile(r"\bCHG-\d+\b"), "ticket_id"),
    "request": (re.compile(r"\bREQ-\d+\b"), "request_id"),
}
SERIAL_RE = re.compile(r"\bSN\d{9,10}\b")
HOST_RE = re.compile(r"\b[a-z]{2}\d-[a-z]{3}-\d{4}\b")
DURATION_RE = re.compile(r"\b(\d+)\s*(?:business\s*)?(day|days|week|weeks)\b", re.I)

STAGE_I = {s: i for i, s in enumerate(config.STAGES)}


def _known(conn):
    return {
        "asset_id": {r["asset_id"] for r in db.rows(conn, "SELECT asset_id FROM inventory")}
                    | {r["asset_id"] for r in db.rows(conn, "SELECT asset_id FROM scan")},
        "ticket_id": {r["ticket_id"] for r in db.rows(conn, "SELECT ticket_id FROM ticket")},
        "request_id": {r["request_id"] for r in db.rows(conn, "SELECT request_id FROM request")},
        "serial": {r["serial"] for r in db.rows(conn, "SELECT serial FROM inventory")}
                  | {r["serial_seen"] for r in db.rows(conn, "SELECT serial_seen FROM scan")},
        "hostname": {r["hostname"] for r in db.rows(conn, "SELECT hostname FROM inventory")
                     if r["hostname"]},
        "rack_id": {r["rack_id"] for r in db.rows(conn, "SELECT rack_id FROM rack")},
    }


def check_proposal(conn, finding, payload):
    """Return {verdict, hard[], soft[], checks_run} for one triage payload."""
    hard, soft = [], []
    known = _known(conn)
    change = payload.get("proposed_change") or {}
    text = " ".join([payload.get("likely_cause", ""), payload.get("draft_message", ""),
                     change.get("reason", "")])
    evidence = finding.get("evidence")
    evidence = json.loads(evidence) if isinstance(evidence, str) else (evidence or {})

    # 1. Every id the model names must exist.
    for _table, (pat, key) in ID_PATTERNS.items():
        for ref in set(pat.findall(text)):
            if ref not in known[key]:
                hard.append({"check": "unknown_reference", "detail":
                             f"{ref} does not exist in any system of record"})

    # 2. Serials and hostnames are the easiest thing to invent, so they are
    #    checked against the data rather than trusted.
    for sn in set(SERIAL_RE.findall(text)):
        if sn not in known["serial"]:
            hard.append({"check": "fabricated_serial", "detail":
                         f"{sn} appears in the message but in no record"})
    for host in set(HOST_RE.findall(text)):
        if host not in known["hostname"]:
            hard.append({"check": "fabricated_hostname", "detail":
                         f"{host} appears in the message but in no record"})

    # 3. Owner team must be one the organisation actually has.
    if payload.get("owner_team") not in config.TEAMS:
        hard.append({"check": "unknown_team", "detail":
                     f"{payload.get('owner_team')} is not a team"})

    # 4. The write must be inside the allowlist, and aimed at a row that exists.
    table = change.get("target_table")
    if table and table != "none":
        if table not in WRITABLE:
            hard.append({"check": "table_not_writable", "detail":
                         f"{table} is not an allowlisted target"})
        elif change.get("field") not in WRITABLE[table]:
            hard.append({"check": "field_not_writable", "detail":
                         f"{table}.{change.get('field')} is not an allowlisted field"})
        key = {"inventory": "asset_id", "ticket": "ticket_id", "request": "request_id"}[table] \
            if table in WRITABLE else None
        if key:
            row = db.one(conn, f"SELECT * FROM {table} WHERE {key}=?", (change.get("target_id"),))
            if not row:
                hard.append({"check": "target_missing", "detail":
                             f"{table} has no row {change.get('target_id')}"})
            else:
                _check_value(conn, finding, change, row, hard, soft)

    # 5. Numbers in prose, checked against the evidence that produced them.
    claimed_days = evidence.get("business_days_in_stage")
    if claimed_days is not None:
        for n, unit in DURATION_RE.findall(text):
            days = int(n) * (7 if unit.lower().startswith("week") else 1)
            if abs(days - claimed_days) > 3:
                soft.append({"check": "duration_claim", "detail":
                             f"message says {n} {unit} but the evidence says "
                             f"{claimed_days} business days"})

    # 6. A high-severity finding that produces advice and no change is allowed,
    #    but a person should see that it is advice.
    if finding.get("severity") == "high" and (not table or table == "none"):
        soft.append({"check": "advisory_only", "detail":
                     "high severity, no record change proposed"})

    # 7. Confidence has to be a probability.
    conf = payload.get("confidence")
    if conf is None or not (0.0 <= float(conf) <= 1.0):
        hard.append({"check": "confidence_range", "detail": f"confidence {conf} is not 0-1"})
    elif float(conf) >= 0.9 and finding.get("kind") in ("serial_mismatch", "orphan_asset",
                                                        "ghost_asset"):
        soft.append({"check": "overconfident", "detail":
                     f"{finding['kind']} has several plausible causes; "
                     f"confidence {conf} is high for it"})

    # 8. The message has to say something.
    if len(payload.get("draft_message", "").split()) < 8:
        soft.append({"check": "thin_message", "detail": "draft message is too short to send"})

    verdict = "blocked" if hard else ("flagged" if soft else "clean")
    return {"verdict": verdict, "hard": hard, "soft": soft,
            "checked_at": now_iso(), "checks_run": 8}


def _check_value(conn, finding, change, row, hard, soft):
    """Would applying this change make the records contradict the floor?"""
    field, new = change.get("field"), change.get("new_value")
    table = change["target_table"]

    if field in ("status", "stage"):
        if new not in STAGE_I:
            hard.append({"check": "bad_stage", "detail": f"{new} is not a lifecycle stage"})
            return
        asset_id = row.get("asset_id")
        scan = db.one(conn, "SELECT * FROM scan WHERE asset_id=?", (asset_id,)) if asset_id else None
        i = STAGE_I[new]
        if i >= STAGE_I[config.PHYSICALLY_PRESENT_FROM] and new != "decommissioned":
            if not scan:
                hard.append({"check": "contradicts_floor", "detail":
                             f"setting {field}={new} claims the box is racked, but no "
                             f"scan has seen {asset_id}"})
            elif i >= STAGE_I[config.CABLED_FROM] and not scan["cabled"]:
                hard.append({"check": "contradicts_floor", "detail":
                             f"setting {field}={new} claims the box is past cabling, but "
                             f"the scan shows {asset_id} is not cabled"})
        if new == "decommissioned" and scan and scan["powered"]:
            hard.append({"check": "contradicts_floor", "detail":
                         f"setting {field}=decommissioned while the scan shows "
                         f"{asset_id} still powered"})

    if field == "rack_id" and new not in {r["rack_id"] for r in db.rows(conn, "SELECT rack_id FROM rack")}:
        hard.append({"check": "unknown_rack", "detail": f"{new} is not a rack"})

    if field == "ru":
        try:
            ru = int(new)
        except (TypeError, ValueError):
            hard.append({"check": "bad_ru", "detail": f"{new} is not a rack unit"})
            return
        rack_id = change.get("new_value") if field == "rack_id" else row.get("rack_id")
        cap = db.one(conn, "SELECT ru_capacity FROM rack WHERE rack_id=?", (rack_id,))
        if cap and not (1 <= ru <= cap["ru_capacity"]):
            hard.append({"check": "bad_ru", "detail":
                         f"U{ru} is outside {rack_id} (1-{cap['ru_capacity']})"})
        clash = db.one(conn, "SELECT asset_id FROM inventory WHERE rack_id=? AND ru=?"
                             " AND asset_id != ?", (rack_id, ru, row.get("asset_id")))
        if clash:
            soft.append({"check": "would_double_book", "detail":
                         f"{clash['asset_id']} is already recorded at {rack_id} U{ru}"})

    if field == "serial" and new not in {
            r["serial_seen"] for r in db.rows(conn, "SELECT serial_seen FROM scan")}:
        soft.append({"check": "serial_not_scanned", "detail":
                     f"{new} does not match any scanned serial"})

    if table == "inventory" and field == "owner_team" and new not in config.TEAMS:
        hard.append({"check": "unknown_team", "detail": f"{new} is not a team"})

    if str(row.get(field)) == str(new):
        soft.append({"check": "no_op", "detail": f"{table}.{field} is already {new}"})
