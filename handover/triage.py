"""Turns one finding into a proposal: what probably happened, who owns it,
the message to send them, and the single-field change that would fix the
record - which nobody applies until a person says so.
"""

import json

from handover import db, llm
from handover.clock import now_iso
import config

# The model may only ever propose a change to one of these fields. Anything
# else is rejected by handover.verify before a human ever sees it.
WRITABLE = {
    "inventory": ["status", "rack_id", "ru", "serial", "owner_team", "hostname"],
    "ticket": ["stage", "assignee_team", "notes"],
    "request": ["status", "qty", "needed_by"],
}

SYSTEM = f"""You triage data-centre record mismatches for an infrastructure team.

A checker has already compared three systems of record and found a concrete
disagreement. Your job is not to find the problem - it is to say what most
likely caused it, who owns the fix, and what single record change would make
the data honest again.

The three sources:
  inventory - the asset database. What the records claim.
  ticket    - the workflow tool. What the process claims.
  scan      - a technician's floor walk. What is physically in the rack.

Lifecycle stages, in order: {', '.join(config.STAGES)}

Teams and what they own:
  procurement       - orders, vendor dates, anything before the box arrives
  datacenter-ops    - receiving, racking, asset tags, serials, physical location
  network           - cabling, switch ports, link-up
  linux-eng         - imaging, provisioning, host validation
  capacity-planning - rack space, power budgets, double-booked units
  app-owner         - handover, acceptance, the requesting team's side

Rules you must follow:
  - Use only the evidence given. Never invent an asset id, ticket id, serial
    number, hostname, rack or date that does not appear in the evidence.
  - The scan is the most reliable source about physical reality. Records get
    corrected to match the floor, not the other way round, unless the evidence
    says the scan itself is suspect.
  - Propose at most one field change. If no record change is right - because
    the fix is physical work, or because a person has to go look - set
    target_table to "none" and say so in the draft message.
  - The draft message is addressed to the owning team. Keep it under 80 words,
    state the discrepancy and the specific ask, and do not apologise or pad.
  - Confidence is your own estimate that your stated cause is the real one.
    A serial mismatch has several plausible causes; say so with a lower number
    rather than picking one confidently.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "likely_cause": {"type": "string"},
        "owner_team": llm.enum(config.TEAMS),
        "confidence": {"type": "number"},
        "draft_message": {"type": "string"},
        "proposed_change": {
            "type": "object",
            "properties": {
                "target_table": llm.enum(["inventory", "ticket", "request", "none"]),
                "target_id": {"type": "string"},
                "field": {"type": "string"},
                "new_value": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["target_table", "target_id", "field", "new_value", "reason"],
            "additionalProperties": False,
        },
    },
    "required": ["likely_cause", "owner_team", "confidence", "draft_message",
                 "proposed_change"],
    "additionalProperties": False,
}


def context(conn, finding):
    """Everything the model is allowed to know about this finding."""
    ctx = {
        "finding_kind": finding["kind"],
        "severity": finding["severity"],
        "summary": finding["summary"],
        "evidence": json.loads(finding["evidence"]) if isinstance(finding["evidence"], str)
        else finding["evidence"],
        "first_seen": finding["first_seen"],
    }
    if finding.get("asset_id"):
        ctx["inventory_record"] = db.one(
            conn, "SELECT * FROM inventory WHERE asset_id=?", (finding["asset_id"],))
        ctx["ticket_record"] = db.one(
            conn, "SELECT * FROM ticket WHERE asset_id=?", (finding["asset_id"],))
        ctx["scan_records"] = db.rows(
            conn, "SELECT * FROM scan WHERE asset_id=?", (finding["asset_id"],))
        ctx["stage_history"] = db.rows(
            conn, "SELECT stage, at FROM ticket_event WHERE ticket_id="
                  "(SELECT ticket_id FROM ticket WHERE asset_id=?) ORDER BY at",
            (finding["asset_id"],))
    if finding.get("request_id"):
        ctx["request_record"] = db.one(
            conn, "SELECT request_id, requester, team, site, qty, model, needed_by,"
                  " status, created_at FROM request WHERE request_id=?",
            (finding["request_id"],))
        ctx["request_assets"] = db.rows(
            conn, "SELECT asset_id, status, rack_id FROM inventory WHERE request_id=?",
            (finding["request_id"],))
    if finding.get("rack_id"):
        ctx["rack_record"] = db.one(
            conn, "SELECT * FROM rack WHERE rack_id=?", (finding["rack_id"],))
    return ctx


def _stub(finding):
    """Offline stand-in. Rule-based, deliberately crude, labelled `stub`."""
    kind = finding["kind"]
    owner = {
        "serial_mismatch": "datacenter-ops", "location_mismatch": "datacenter-ops",
        "status_mismatch": "datacenter-ops", "not_cabled": "network",
        "ghost_asset": "datacenter-ops", "orphan_asset": "datacenter-ops",
        "zombie_decom": "datacenter-ops", "stale_ticket": "datacenter-ops",
        "stage_regression": "datacenter-ops", "stage_skip": "datacenter-ops",
        "double_booked_ru": "capacity-planning", "missing_ticket": "datacenter-ops",
        "request_undelivered": "procurement", "power_overcommit": "capacity-planning",
    }.get(kind, "datacenter-ops")
    ev = finding["evidence"]
    ev = json.loads(ev) if isinstance(ev, str) else ev
    change = {"target_table": "none", "target_id": finding.get("asset_id") or "",
              "field": "", "new_value": "", "reason": "stub proposes no record change"}
    if kind == "status_mismatch":
        change = {"target_table": "inventory", "target_id": finding["asset_id"],
                  "field": "status", "new_value": ev.get("ticket_stage", ""),
                  "reason": "align inventory with the ticket"}
    elif kind == "location_mismatch":
        change = {"target_table": "inventory", "target_id": finding["asset_id"],
                  "field": "ru", "new_value": str(ev.get("scanned_location", "")).split("U")[-1],
                  "reason": "align inventory with the floor scan"}

    def gen():
        return {
            "likely_cause": f"stub: {kind} between the records and the floor",
            "owner_team": owner,
            "confidence": 0.5,
            "draft_message": finding["summary"],
            "proposed_change": change,
        }
    return gen


def triage_one(conn, finding):
    ctx = context(conn, finding)
    payload, model = llm.structured(
        SYSTEM,
        "Triage this finding.\n\n" + json.dumps(ctx, indent=2, default=str),
        SCHEMA,
        effort="medium",
        stub=_stub(finding),
    )
    return payload, model


def propose(conn, finding, actor="triage"):
    """Triage a finding and park the result in the approval queue."""
    from handover import verify
    payload, model = triage_one(conn, finding)
    report = verify.check_proposal(conn, finding, payload)
    change = payload["proposed_change"]
    proposal_id = "P-" + finding["finding_id"][2:] 
    conn.execute(
        "INSERT OR REPLACE INTO proposal (proposal_id, finding_id, created_at, model,"
        " likely_cause, owner_team, confidence, draft_message, target_table, target_id,"
        " diff, verify, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (proposal_id, finding["finding_id"], now_iso(), model,
         payload["likely_cause"], payload["owner_team"], payload["confidence"],
         payload["draft_message"], change["target_table"], change["target_id"],
         json.dumps(change), json.dumps(report),
         "blocked" if report["verdict"] == "blocked" else "pending"))
    db.audit(conn, actor, "proposal_created", "proposal", proposal_id,
             after={"model": model, "verdict": report["verdict"],
                    "owner_team": payload["owner_team"]})
    conn.commit()
    return proposal_id, payload, report


def propose_open(conn, limit=None, kinds=None):
    """Triage every open finding that has no proposal yet."""
    sql = ("SELECT f.* FROM finding f LEFT JOIN proposal p ON p.finding_id = f.finding_id"
           " WHERE f.status='open' AND p.proposal_id IS NULL")
    args = []
    if kinds:
        sql += f" AND f.kind IN ({','.join('?' * len(kinds))})"
        args += list(kinds)
    sql += " ORDER BY CASE f.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END"
    if limit:
        sql += f" LIMIT {int(limit)}"
    out = []
    for f in db.rows(conn, sql, args):
        out.append(propose(conn, f))
    return out
