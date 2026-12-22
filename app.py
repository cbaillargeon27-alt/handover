"""Flask dashboard: the fleet, the findings, and the approval queue.

Read-only except for two routes - approve and reject - and both of those go
through handover.approvals, which is the only code in the project that writes
to a system of record.
"""

import json

from flask import Flask, render_template, request, redirect, url_for, jsonify

from handover import db, approvals, metrics, reconcile, walkthrough
import config

app = Flask(__name__)

SEV_STATUS = {"high": "critical", "medium": "warning", "low": "muted"}


def _conn():
    return db.init()


@app.route("/")
def dashboard():
    conn = _conn()
    snap = metrics.snapshot(conn)
    queue = []
    for p in approvals.pending(conn):
        queue.append({
            "p": p,
            "diff": approvals.diff_preview(conn, p),
            "verify": json.loads(p["verify"]),
            "evidence": json.loads(p["evidence"]),
        })
    findings = db.rows(conn, """
        SELECT f.*, p.proposal_id, p.status AS proposal_status, p.owner_team
        FROM finding f LEFT JOIN proposal p ON p.finding_id = f.finding_id
        WHERE f.status != 'resolved'
        ORDER BY CASE f.severity WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END,
                 f.kind, f.first_seen""")
    for f in findings:
        f["evidence"] = json.loads(f["evidence"])

    funnel = [(s, snap["funnel"].get(s, 0)) for s in config.STAGES]
    funnel_max = max([n for _, n in funnel] + [1])
    kinds = list(snap["findings_by_kind"].items())
    kind_max = max([n for _, n in kinds] + [1])

    return render_template(
        "dashboard.html", snap=snap, queue=queue, findings=findings,
        funnel=funnel, funnel_max=funnel_max, kinds=kinds, kind_max=kind_max,
        sev_status=SEV_STATUS,
        audit=db.rows(conn, "SELECT * FROM audit ORDER BY id DESC LIMIT 12"),
        automation=metrics.automation_line(conn))


@app.get("/walkthrough")
def walk():
    """Presentation mode - the same system, told as nine steps."""
    return render_template("walkthrough.html", steps=walkthrough.build(_conn()))


@app.post("/approve/<proposal_id>")
def approve(proposal_id):
    conn = _conn()
    actor = request.form.get("actor") or "dashboard-user"
    try:
        approvals.approve(conn, proposal_id, actor, request.form.get("note"),
                          override=request.form.get("override") == "1")
        flash = None
    except PermissionError as e:
        flash = str(e)
    return redirect(url_for("dashboard", msg=flash) if flash else url_for("dashboard"))


@app.post("/reject/<proposal_id>")
def reject(proposal_id):
    conn = _conn()
    approvals.reject(conn, proposal_id, request.form.get("actor") or "dashboard-user",
                     request.form.get("note") or "rejected from the dashboard (no reason given)")
    return redirect(url_for("dashboard"))


@app.post("/recheck")
def recheck():
    reconcile.run(_conn(), actor="dashboard-user")
    return redirect(url_for("dashboard"))


@app.get("/api/metrics")
def api_metrics():
    return jsonify(metrics.snapshot(_conn()))


if __name__ == "__main__":
    app.run(port=5005, debug=False)
