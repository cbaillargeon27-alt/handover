"""What the tool is actually doing, in numbers.

The hours figure is an estimate built from a stated assumption, not a
measurement, and it is labelled that way everywhere it is shown. The honest
numbers are the counts: records compared, disagreements found, proposals a
person accepted or threw out.
"""

from handover import db
from handover.clock import parse, now_iso
import config


def snapshot(conn):
    fleet = db.rows(conn, "SELECT status, rack_id FROM inventory")
    tickets = db.rows(conn, "SELECT stage FROM ticket")
    scans = db.rows(conn, "SELECT scan_id FROM scan")
    findings = db.rows(conn, "SELECT * FROM finding")
    proposals = db.rows(conn, "SELECT * FROM proposal")
    runs = db.rows(conn, "SELECT * FROM run ORDER BY started_at DESC")

    open_f = [f for f in findings if f["status"] == "open"]
    by_kind, by_sev = {}, {}
    for f in findings:
        by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
        if f["status"] == "open":
            by_sev[f["severity"]] = by_sev.get(f["severity"], 0) + 1

    status_counts = {}
    for p in proposals:
        status_counts[p["status"]] = status_counts.get(p["status"], 0) + 1

    decided = [p for p in proposals if p["status"].startswith("applied")
               or p["status"] == "rejected"]
    applied = [p for p in proposals if p["status"].startswith("applied")]
    blocked = [p for p in proposals if p["status"] == "blocked"]

    minutes = sum(config.MANUAL_MINUTES.get(f["kind"], 20) for f in findings)
    records = len(fleet) + len(tickets) + len(scans)

    funnel = {}
    for s in config.STAGES:
        funnel[s] = sum(1 for t in tickets if t["stage"] == s)

    return {
        "generated_at": now_iso(),
        "records_compared": records,
        "assets": len(fleet),
        "tickets": len(tickets),
        "scans": len(scans),
        "runs": len(runs),
        "last_run": runs[0]["started_at"] if runs else None,
        "findings_total": len(findings),
        "findings_open": len(open_f),
        "findings_resolved": sum(1 for f in findings if f["status"] == "resolved"),
        "findings_by_kind": dict(sorted(by_kind.items(), key=lambda kv: -kv[1])),
        "open_by_severity": by_sev,
        "caught_by_checker": sum(1 for f in findings if f["caught_by"] == "checker"),
        "proposals": len(proposals),
        "proposal_status": status_counts,
        "verifier_blocked": len(blocked),
        "verifier_block_rate": round(len(blocked) / len(proposals), 3) if proposals else None,
        "human_accept_rate": round(len(applied) / len(decided), 3) if decided else None,
        "decisions_taken": len(decided),
        "est_manual_minutes": minutes,
        "est_hours_saved": round(minutes / 60, 1),
        "minutes_assumption": "per-finding manual chase time, config.MANUAL_MINUTES",
        "funnel": funnel,
    }


def automation_line(conn):
    """The one sentence a manager asks for."""
    s = snapshot(conn)
    return (f"{s['records_compared']} records compared automatically across "
            f"{s['runs']} run(s); {s['findings_total']} disagreements found "
            f"({s['findings_open']} still open), {s['proposals']} drafted for review, "
            f"{s['verifier_blocked']} blocked by the verifier before anyone saw them.")
