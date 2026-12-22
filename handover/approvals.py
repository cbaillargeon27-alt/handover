"""The gate. Every record change in this system passes through here.

Three properties worth stating out loud, because they are the reason the
tool is safe to point at a real inventory:

  1. The model never writes. It produces a proposal row; this module is the
     only code that updates a system of record.
  2. Nothing is applied without a named approver, and every application writes
     a before/after pair to the audit log.
  3. A proposal the verifier blocked cannot be approved from the queue. An
     operator can still override, but the override is explicit and logged as
     an override.
"""

import json

from handover import db
from handover.clock import now_iso
from handover.triage import WRITABLE

KEY = {"inventory": "asset_id", "ticket": "ticket_id", "request": "request_id"}


def pending(conn, include_blocked=True):
    sql = """SELECT p.*, f.kind, f.severity, f.summary, f.asset_id, f.evidence
             FROM proposal p JOIN finding f ON f.finding_id = p.finding_id
             WHERE p.status IN ('pending','blocked')"""
    if not include_blocked:
        sql = sql.replace("IN ('pending','blocked')", "= 'pending'")
    return db.rows(conn, sql + " ORDER BY CASE f.severity WHEN 'high' THEN 0"
                          " WHEN 'medium' THEN 1 ELSE 2 END, p.created_at")


def diff_preview(conn, proposal):
    """What the change would do, as before -> after. Read-only."""
    change = json.loads(proposal["diff"])
    table, field = change["target_table"], change.get("field")
    if table == "none" or not field:
        return {"table": None, "note": "advisory only - no record change proposed"}
    row = db.one(conn, f"SELECT * FROM {table} WHERE {KEY[table]}=?", (change["target_id"],))
    return {
        "table": table, "id": change["target_id"], "field": field,
        "before": None if not row else row.get(field),
        "after": change.get("new_value"),
        "reason": change.get("reason"),
    }


def approve(conn, proposal_id, approver, note=None, override=False):
    p = db.one(conn, "SELECT * FROM proposal WHERE proposal_id=?", (proposal_id,))
    if not p:
        raise KeyError(proposal_id)
    if p["status"] not in ("pending", "blocked"):
        raise ValueError(f"{proposal_id} is already {p['status']}")
    if p["status"] == "blocked" and not override:
        report = json.loads(p["verify"])
        raise PermissionError(
            f"{proposal_id} was blocked by the verifier: "
            + "; ".join(c["detail"] for c in report["hard"])
            + ". Approve with override=True to apply it anyway.")

    change = json.loads(p["diff"])
    table, field = change["target_table"], change.get("field")
    before = after = None

    if table != "none" and field:
        if table not in WRITABLE or field not in WRITABLE[table]:
            raise PermissionError(f"{table}.{field} is not writable")
        key = KEY[table]
        row = db.one(conn, f"SELECT * FROM {table} WHERE {key}=?", (change["target_id"],))
        if not row:
            raise KeyError(change["target_id"])
        before = {field: row.get(field)}
        after = {field: change["new_value"]}
        conn.execute(f"UPDATE {table} SET {field}=? WHERE {key}=?",
                     (change["new_value"], change["target_id"]))
        if table == "inventory":
            conn.execute("UPDATE inventory SET updated_at=? WHERE asset_id=?",
                         (now_iso(), change["target_id"]))

    conn.execute("UPDATE proposal SET status=?, decided_at=?, decided_by=?, decision_note=?"
                 " WHERE proposal_id=?",
                 ("applied_override" if override and p["status"] == "blocked" else "applied",
                  now_iso(), approver, note, proposal_id))
    conn.execute("UPDATE finding SET status='fixing' WHERE finding_id=?", (p["finding_id"],))
    db.audit(conn, approver, "proposal_override" if override else "proposal_approved",
             table if table != "none" else "proposal",
             change.get("target_id") or proposal_id, before=before, after=after)
    conn.commit()
    return {"proposal_id": proposal_id, "before": before, "after": after}


def reject(conn, proposal_id, approver, note):
    p = db.one(conn, "SELECT * FROM proposal WHERE proposal_id=?", (proposal_id,))
    if not p:
        raise KeyError(proposal_id)
    conn.execute("UPDATE proposal SET status='rejected', decided_at=?, decided_by=?,"
                 " decision_note=? WHERE proposal_id=?",
                 (now_iso(), approver, note, proposal_id))
    db.audit(conn, approver, "proposal_rejected", "proposal", proposal_id,
             after={"note": note})
    conn.commit()
    return {"proposal_id": proposal_id, "status": "rejected"}
