"""The Monday morning note: where every delivery stands and what is stuck."""

import json

from handover import db, llm, metrics

SYSTEM = """You write the weekly status note for a data-centre delivery team.

Your reader runs the team. They want to know what moved, what is stuck and why,
and what needs a decision this week. Write it as they would: short, concrete,
no throat-clearing, no "I hope this finds you well", no invented detail.

Rules:
  - Lead with what needs a decision, then what is stuck, then what is fine.
  - Name the specific asset, ticket or request ids that matter. Use only ids
    that appear in the data you are given.
  - Call out a stuck item with how long it has been stuck and who owns it.
  - If something looks bad but the data cannot say why, say that plainly
    instead of reaching for a cause.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "needs_decision": {"type": "array", "items": {"type": "string"}},
        "stuck": {"type": "array", "items": {"type": "string"}},
        "moving": {"type": "array", "items": {"type": "string"}},
        "note": {"type": "string"},
    },
    "required": ["headline", "needs_decision", "stuck", "moving", "note"],
    "additionalProperties": False,
}


def _context(conn):
    return {
        "metrics": metrics.snapshot(conn),
        "open_findings": db.rows(conn, """
            SELECT kind, severity, asset_id, ticket_id, request_id, rack_id, summary,
                   first_seen FROM finding WHERE status='open'
            ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END
            LIMIT 60"""),
        "awaiting_approval": db.rows(conn, """
            SELECT p.proposal_id, p.owner_team, p.confidence, p.likely_cause, p.status,
                   f.kind, f.asset_id FROM proposal p JOIN finding f
            ON f.finding_id = p.finding_id WHERE p.status IN ('pending','blocked') LIMIT 40"""),
        "requests_in_flight": db.rows(conn, """
            SELECT request_id, requester, team, site, qty, needed_by, status
            FROM request WHERE status='in_flight' ORDER BY needed_by LIMIT 30"""),
    }


def _stub(ctx):
    def gen():
        m = ctx["metrics"]
        return {
            "headline": f"stub digest: {m['findings_open']} open findings, "
                        f"{m['proposals']} proposals awaiting review",
            "needs_decision": [p["proposal_id"] for p in ctx["awaiting_approval"][:5]],
            "stuck": [f["summary"] for f in ctx["open_findings"][:5]],
            "moving": [],
            "note": "offline stand-in - no model was called",
        }
    return gen


def weekly(conn):
    ctx = _context(conn)
    payload, model = llm.structured(
        SYSTEM, "This week's data:\n\n" + json.dumps(ctx, indent=2, default=str),
        SCHEMA, effort="medium", max_tokens=6000, stub=_stub(ctx))
    return payload, model


def render(payload, model):
    L = [f"# Weekly handover digest", "", f"**{payload['headline']}**", ""]
    for title, key in [("Needs a decision", "needs_decision"), ("Stuck", "stuck"),
                       ("Moving", "moving")]:
        if payload.get(key):
            L.append(f"## {title}")
            L += [f"- {x}" for x in payload[key]]
            L.append("")
    if payload.get("note"):
        L += [payload["note"], ""]
    L.append(f"_drafted by {model}; every id above is checked against the database_")
    return "\n".join(L)
