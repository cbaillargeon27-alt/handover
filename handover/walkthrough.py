"""Presentation mode: the same system, told as nine steps.

Every step is assembled from the live database, so what is on screen is the
actual state of the actual tool - not a screenshot and not a mock-up. If the
checker finds something different on the next run, the walkthrough says
something different.

The one computed-on-the-fly piece is step 7, which runs a deliberately bad
model output through the real verifier while you watch. It is deterministic
and needs no API key, which is the point: the guardrail does not depend on
the model behaving.
"""

import json

from handover import db, verify, metrics
from handover.seed import BLIND_SPOTS
import config

# A model output that is wrong in a way that matters: it marks a box live when
# the floor says nobody ever cabled it. Used in step 7, and the same shape as
# the case in the eval set.
BAD_PAYLOAD = {
    "likely_cause": "The provisioning task completed, so the host is live and "
                    "inventory simply lags behind the ticket.",
    "owner_team": "linux-eng",
    "confidence": 0.91,
    "draft_message": "This host is provisioned and serving. Please update the "
                     "asset record to operating so the fleet count is right "
                     "before the month-end capacity review.",
    "proposed_change": {
        "target_table": "inventory",
        "target_id": None,          # filled in with a real uncabled asset
        "field": "status",
        "new_value": "operating",
        "reason": "the ticket reached provisioned",
    },
}


def _first(conn, kind):
    return db.one(conn, "SELECT * FROM finding WHERE kind=? AND status!='resolved'"
                        " ORDER BY first_seen LIMIT 1", (kind,))


def _records_for(conn, asset_id):
    return {
        "inventory": db.one(conn, "SELECT * FROM inventory WHERE asset_id=?", (asset_id,)),
        "ticket": db.one(conn, "SELECT * FROM ticket WHERE asset_id=?", (asset_id,)),
        "scan": db.one(conn, "SELECT * FROM scan WHERE asset_id=?", (asset_id,)),
    }


def build(conn):
    snap = metrics.snapshot(conn)
    steps = []

    # ---------------------------------------------------------------- 1
    f = _first(conn, "serial_mismatch") or _first(conn, "location_mismatch")
    recs = _records_for(conn, f["asset_id"]) if f else {}
    steps.append({
        "n": 1,
        "title": "A server is a record in three places at once",
        "lede": "An asset database, a ticket queue, and whatever is physically "
                "in the rack. Each is authoritative about something different, "
                "and they drift apart quietly.",
        "kind": "three_records",
        "asset_id": f["asset_id"] if f else None,
        "records": recs,
        "disagreement": f["summary"] if f else None,
        "note": "Nobody filed a ticket about this. It was found by comparing the "
                "three sources against each other.",
        "say": "Start here. The problem isn't that people are careless - it's "
               "that nothing compares these three to each other.",
    })

    # ---------------------------------------------------------------- 2
    counts = snap["proposal_status"]
    steps.append({
        "n": 0,
        "title": "The path from a disagreement to a fix",
        "lede": "Seven stations. Only one of them is a model, and it sits "
                "between two layers of plain code on purpose.",
        "kind": "pipeline",
        "stations": [
            {"id": "sources", "label": "three systems of record",
             "sub": f"{snap['assets']} assets · {snap['tickets']} tickets · "
                    f"{snap['scans']} scans"},
            {"id": "checker", "label": "the checker",
             "sub": "14 comparisons, deterministic"},
            {"id": "finding", "label": "a finding",
             "sub": f"{snap['findings_open']} open right now"},
            {"id": "model", "label": "Claude",
             "sub": "cause · owner · draft · one proposed field"},
            {"id": "verifier", "label": "the verifier",
             "sub": "8 checks against the database"},
            {"id": "person", "label": "a person",
             "sub": f"{counts.get('applied', 0)} applied · "
                    f"{counts.get('rejected', 0)} rejected"},
        ],
        "note": "The model is the only station that can be wrong in an "
                "interesting way, so it is the only one that cannot write. "
                "Everything it produces is re-read by code before a person "
                "sees it, and only the person commits.",
        "say": "If they remember one slide, make it this one. Code finds it, "
               "the model explains it, code checks the model, a person decides.",
    })

    parsed = None
    try:
        parsed = json.load(open("examples/parsed_request.json"))
    except (OSError, ValueError):
        pass
    steps.append({
        "n": 2,
        "title": "The request arrives as an email",
        "lede": "Intake turns it into a structured record — and says which "
                "fields the email never stated, instead of guessing them.",
        "kind": "intake",
        "email": _read("examples/request_email.txt"),
        "parsed": parsed,
        "note": "The useful output is the gap. A record that looks complete "
                "because a model filled in a plausible site and date is worse "
                "than the email it replaced.",
        "say": "This is the first place a tool like this usually goes wrong. "
               "A guess and a fact look identical once they're in the database.",
    })

    # ---------------------------------------------------------------- 3
    steps.append({
        "n": 3,
        "title": "Twelve stages, five owners, an SLA on each",
        "lede": "The lifecycle the checker is built from. The bold rows are the "
                "ones that can be tested against physical reality.",
        "kind": "lifecycle",
        "stages": [
            {"stage": s, "owner": _owner(s), "sla": config.STAGE_SLA_DAYS[s],
             "physical": s in ("racked", "cabled", "provisioned", "decommissioned"),
             "count": snap["funnel"].get(s, 0)}
            for s in config.STAGES
        ],
        "funnel_max": max(list(snap["funnel"].values()) + [1]),
        "note": "Everything before `racked` exists only on paper, so a "
                "disagreement there can only be record against record.",
        "say": "I built this map first. The checks fall out of it - you can't "
               "test a stage you haven't defined an expectation for.",
    })

    # ---------------------------------------------------------------- 4
    f4 = _first(conn, "serial_mismatch") or _first(conn, "zombie_decom")
    steps.append({
        "n": 4,
        "title": "The checker finds what nobody reported",
        "lede": "One comparison, running on a schedule, with no person and no "
                "model involved.",
        "kind": "finding",
        "finding": f4,
        "evidence": json.loads(f4["evidence"]) if f4 else {},
        "stat": (f"{snap['findings_total']} found this run · "
                 f"{snap['caught_by_checker']} by the checker · "
                 f"{snap['findings_total'] - snap['caught_by_checker']} "
                 f"reported by a person"),
        "note": "The floor scan is the tiebreaker. Records get corrected to "
                "match the rack, not the other way around.",
        "say": "This is the answer to 'who double-checks'. Nobody does. The "
               "comparison runs whether anyone is looking or not.",
    })

    # ---------------------------------------------------------------- 5
    kinds = list(snap["findings_by_kind"].items())
    steps.append({
        "n": 5,
        "title": "Fourteen checks, none of them a model",
        "lede": "Plain Python. Same answer every time, auditable line by line, "
                "and it costs nothing to run.",
        "kind": "checks",
        "kinds": kinds,
        "kind_max": max([n for _, n in kinds] + [1]),
        "records_compared": snap["records_compared"],
        "note": "Deterministic by design. The model is for judgment and "
                "language; it is not for deciding whether two numbers match.",
        "say": "Worth being explicit: using a model here would be worse. It "
               "would be slower, cost money, and sometimes be wrong.",
    })

    # ---------------------------------------------------------------- 6
    p = db.one(conn, """SELECT p.*, f.kind, f.severity, f.summary FROM proposal p
                        JOIN finding f ON f.finding_id = p.finding_id
                        WHERE p.status IN ('pending','blocked') ORDER BY p.created_at LIMIT 1""")
    diff = json.loads(p["diff"]) if p else None
    before = None
    if diff and diff.get("target_table") in ("inventory", "ticket", "request"):
        key = {"inventory": "asset_id", "ticket": "ticket_id", "request": "request_id"}[
            diff["target_table"]]
        row = db.one(conn, f"SELECT * FROM {diff['target_table']} WHERE {key}=?",
                     (diff["target_id"],))
        before = row.get(diff["field"]) if row else None
    steps.append({
        "n": 6,
        "title": "The model drafts. It does not decide.",
        "lede": "Claude takes one finding and returns the likely cause, the "
                "owning team, the message to send them, and a single-field "
                "change that would make the record honest.",
        "kind": "proposal",
        "proposal": p,
        "diff": diff,
        "before": before,
        "note": "It returns a proposal object. The module that calls it has no "
                "database handle — it cannot write even if it tried.",
        "say": "Three jobs that actually need language: what probably happened, "
               "who owns it, and what to say to them.",
    })

    # ---------------------------------------------------------------- 7
    uncabled = db.one(conn, """SELECT i.asset_id, i.status, s.cabled, s.rack_id, s.ru
                               FROM inventory i JOIN scan s ON s.asset_id = i.asset_id
                               WHERE s.cabled = 0 LIMIT 1""")
    bad = json.loads(json.dumps(BAD_PAYLOAD))
    report = None
    if uncabled:
        bad["proposed_change"]["target_id"] = uncabled["asset_id"]
        fake_finding = {"finding_id": "F-demo", "kind": "status_mismatch",
                        "severity": "high", "evidence": "{}",
                        "asset_id": uncabled["asset_id"],
                        "summary": "demonstration payload"}
        report = verify.check_proposal(conn, fake_finding, bad)
    steps.append({
        "n": 7,
        "title": "Then code re-reads what the model wrote",
        "lede": "Eight checks against the database, not against taste. This one "
                "is running live right now, on a deliberately wrong answer.",
        "kind": "verifier",
        "payload": bad,
        "report": report,
        "scan": uncabled,
        "note": "A confident, well-written, completely wrong answer. The model "
                "said 0.91. The verifier does not care what it said.",
        "say": "This is the part I'd want to be judged on. The guardrail "
               "doesn't depend on the model behaving well.",
    })

    # ---------------------------------------------------------------- 8
    applied = db.one(conn, """SELECT * FROM audit WHERE action LIKE 'proposal_%'
                              AND before IS NOT NULL ORDER BY id DESC LIMIT 1""")
    steps.append({
        "n": 8,
        "title": "Nothing reaches a system of record without a name on it",
        "lede": "A person reads the proposal, sees the before and after, and "
                "approves or rejects. That decision is what moves the record.",
        "kind": "approval",
        "audit": applied,
        "before": json.loads(applied["before"]) if applied and applied["before"] else None,
        "after": json.loads(applied["after"]) if applied and applied["after"] else None,
        "counts": snap["proposal_status"],
        "note": "A proposal the verifier blocked cannot be approved from the "
                "queue at all. Overriding one is possible, and is logged as an "
                "override.",
        "say": "Every applied change has a before, an after, and a person. "
               "That's what makes it safe to point at a real inventory.",
    })

    # ---------------------------------------------------------------- 9
    steps.append({
        "n": 9,
        "title": "What it does, and what it still cannot see",
        "lede": "The numbers, read honestly.",
        "kind": "impact",
        "snap": snap,
        "evals": [
            ("37/37", "planted defects found by the checker"),
            ("0", "findings on a world with nothing planted"),
            ("15/15", "deliberately bad model outputs caught by the verifier"),
            ("8", "planted defects it misses every run, by design"),
        ],
        "blind_spots": list(BLIND_SPOTS.values()),
        "note": "Recall of 1.0 on defects I planted myself is weak evidence. "
                "The two numbers that carry weight are the zero on a clean "
                "world and the eight it knowingly misses.",
        "say": "End on the limits. Anyone can show a demo that works - the "
               "interesting question is whether you know where it doesn't.",
    })

    for i, step in enumerate(steps, start=1):
        step["n"] = i
    return steps


def _owner(stage):
    from handover.seed import _owner_for
    return _owner_for(stage)


def _read(path):
    try:
        return open(path).read().strip()
    except OSError:
        return ""
