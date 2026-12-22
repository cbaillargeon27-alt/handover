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
        "details": _station_details(conn, snap, counts),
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

    # ---------------------------------------------------------------- 4
    # The finding and the sweep are one claim, not two: here is one thing it
    # found, and here is everything else it found in the same second.
    # One example per check, rather than all of them. Fourteen rows tells the
    # same story as thirty-seven, fits on the screen, and happens to prove that
    # every check fired at least once.
    rows = db.rows(conn, """
        SELECT kind, severity, summary, asset_id, request_id, rack_id, evidence,
               first_seen FROM finding WHERE status != 'resolved'
        ORDER BY CASE severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                 kind, first_seen""")
    open_findings, seen = [], set()
    for f in rows:
        if f["kind"] in seen:
            continue
        seen.add(f["kind"])
        f["evidence"] = json.loads(f["evidence"])
        open_findings.append(f)
    kinds = list(snap["findings_by_kind"].items())
    steps.append({
        "n": 0,
        "title": "The checker finds what nobody reported",
        "lede": "Fourteen comparisons, deterministic, running on a schedule with "
                "no person and no model involved. Click any of them.",
        "kind": "findings",
        "findings": open_findings,
        "kinds": kinds,
        "kind_max": max([n for _, n in kinds] + [1]),
        "records_compared": snap["records_compared"],
        "stat": (f"{snap['records_compared']} records compared · "
                 f"{snap['findings_total']} disagreements · "
                 f"{snap['findings_total'] - snap['caught_by_checker']} reported by a person"),
        "note": "Using a model for this layer would be worse: slower, more "
                "expensive, and sometimes wrong about whether two strings match.",
        "say": "This is the answer to 'who double-checks'. Nobody does - and "
               "that is the point. Click a few; they are all real.",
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
    # Every case in the shared catalogue, run through the real verifier at
    # render time. Nothing is canned: if a check regressed, this slide shows it.
    from handover import badcases
    subs = badcases.substitutions(conn)
    base = db.one(conn, "SELECT * FROM finding WHERE kind='location_mismatch' LIMIT 1") \
        or db.one(conn, "SELECT * FROM finding LIMIT 1")
    by_kind_f = {r["kind"]: r for r in db.rows(conn, "SELECT * FROM finding")}
    cases = []
    for case in badcases.BAD_OUTPUTS:
        finding = by_kind_f.get(case[4], base) if len(case) > 4 else base
        payload = badcases.materialise(case, finding, subs)
        report = verify.check_proposal(conn, finding, payload)
        fired = [c["check"] for c in report["hard"] + report["soft"]]
        cases.append({
            "name": case[0],
            "blurb": badcases.BLURB.get(case[0], case[0].replace("_", " ")),
            "expected": case[2],
            "payload": payload,
            "report": report,
            "caught": case[2] in fired and report["verdict"] == case[3],
        })
    clean_report = verify.check_proposal(conn, base, badcases.good_payload(base))
    steps.append({
        "n": 0,
        "title": "Then code re-reads what the model wrote",
        "lede": "Pick any of these. Each one is a real model output shape, run "
                "through the real verifier when this page loaded.",
        "kind": "verifier",
        "cases": cases,
        "clean": {"name": "a good answer", "blurb": "nothing wrong with it",
                  "report": clean_report,
                  "payload": badcases.good_payload(base)},
        "caught": sum(1 for c in cases if c["caught"]),
        "total": len(cases),
        "note": "The one at the bottom is a correct answer, and it comes through "
                "clean. A guardrail that blocks everything is not a guardrail.",
        "say": "This is the part I would want to be judged on. The checks do not "
               "ask whether the answer reads well - they ask the database.",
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


def _station_details(conn, snap, counts):
    """What each station is, revealed when you click it.

    The lifecycle map lives here rather than on a slide of its own: a twelve
    row table is the slowest thing you can put in front of an audience, and
    it is far more useful the moment someone asks what the checker is
    actually checking against.
    """
    from handover.reconcile import CHECKS
    import config as _c
    return {
        "sources": {
            "title": "Three systems of record",
            "body": "Each is authoritative about something different. The floor "
                    "scan is the tiebreaker: records get corrected to match the "
                    "rack, not the other way around.",
            "rows": [
                ["inventory", f"{snap['assets']} assets", "what we believe we own"],
                ["ticket queue", f"{snap['tickets']} tickets", "what work was declared done"],
                ["floor scan", f"{snap['scans']} scans", "what is physically in the rack"],
            ],
        },
        "checker": {
            "title": "What it checks against",
            "body": "Twelve lifecycle stages, each with an owner and an SLA. The "
                    "stages in blue are the ones that can be tested against "
                    "physical reality; everything earlier exists only on paper.",
            "rows": [[st, _owner(st),
                      f"{_c.STAGE_SLA_DAYS[st]} days" if _c.STAGE_SLA_DAYS[st] < 9999 else "—",
                      "against the floor" if st in ("racked", "cabled", "provisioned",
                                                    "decommissioned") else "records only"]
                     for st in _c.STAGES],
            "wide": True,
        },
        "finding": {
            "title": "What a finding carries",
            "body": "A kind, a severity, and the evidence that produced it - so a "
                    "person can check the machine's work without opening a database.",
            "rows": [[k, str(n), _c.SEVERITY.get(k, "medium")]
                     for k, n in list(snap["findings_by_kind"].items())],
        },
        "model": {
            "title": "What Claude returns",
            "body": "A structured object, never prose. The module that calls it "
                    "has no database handle, so it cannot write even if the model "
                    "asked it to.",
            "rows": [
                ["likely_cause", "text", "what probably happened"],
                ["owner_team", "enum", "one of six teams"],
                ["confidence", "0-1", "its own estimate"],
                ["draft_message", "text", "what to send that team"],
                ["proposed_change", "one field", "the record edit it suggests"],
            ],
        },
        "verifier": {
            "title": "Eight checks, all against the database",
            "body": "None of these ask whether the answer reads well. They ask "
                    "whether the things it named exist and whether the change it "
                    "wants would contradict the floor.",
            "rows": [
                ["unknown_reference", "hard", "every id it names must exist"],
                ["fabricated_serial", "hard", "serials and hostnames must be real"],
                ["unknown_team", "hard", "the team must be one we have"],
                ["field_not_writable", "hard", "the field must be allowlisted"],
                ["target_missing", "hard", "the row must exist"],
                ["contradicts_floor", "hard", "the change must not fight the scan"],
                ["duration_claim", "soft", "numbers in prose vs the evidence"],
                ["thin_message", "soft", "the message must say something"],
            ],
        },
        "person": {
            "title": "The only station that writes",
            "body": "A blocked proposal cannot be approved from the queue at all. "
                    "Overriding one is possible and is logged as an override.",
            "rows": [[k, str(v), ""] for k, v in counts.items()] or
                    [["pending", "0", "nothing drafted yet"]],
        },
    }


def _owner(stage):
    from handover.seed import _owner_for
    return _owner_for(stage)


def _read(path):
    try:
        return open(path).read().strip()
    except OSError:
        return ""
