"""The checker: compares inventory, tickets and the floor scan, and labels
every disagreement.

Deliberately plain Python. No model is involved, nothing here is probabilistic,
and it runs on a schedule with nobody watching. If this layer is wrong it is
wrong the same way every time, which is what makes it auditable.
"""

import hashlib
import json
import uuid

from handover import db
from handover.clock import now_iso, parse, business_days_between
import config

STAGE_I = {s: i for i, s in enumerate(config.STAGES)}
CHECKS = []


def check(kind):
    def deco(fn):
        fn.kind = kind
        CHECKS.append(fn)
        return fn
    return deco


def finding(kind, summary, evidence, asset_id=None, ticket_id=None,
            request_id=None, rack_id=None):
    key = "|".join([kind, asset_id or "", ticket_id or "", request_id or "", rack_id or ""])
    return {
        "finding_id": "F-" + hashlib.sha1(key.encode()).hexdigest()[:10],
        "kind": kind,
        "severity": config.SEVERITY.get(kind, "medium"),
        "asset_id": asset_id,
        "ticket_id": ticket_id,
        "request_id": request_id,
        "rack_id": rack_id,
        "summary": summary,
        "evidence": evidence,
    }


def _reached(row, stage):
    """True if either system of record says the asset got at least this far."""
    floor = STAGE_I[stage]
    for key in ("status", "stage"):
        v = row.get(key)
        if v in STAGE_I and STAGE_I[v] >= floor:
            return True
    return False


def _joined(conn):
    return db.rows(conn, """
        SELECT i.asset_id, i.serial, i.model, i.hostname, i.rack_id, i.ru,
               i.status, i.owner_team, i.power_kw, i.request_id, i.updated_at,
               t.ticket_id, t.stage, t.stage_since, t.assignee_team, t.closed_at,
               s.scan_id, s.serial_seen, s.rack_id AS scan_rack, s.ru AS scan_ru,
               s.cabled, s.powered, s.scanned_at
        FROM inventory i
        LEFT JOIN ticket t ON t.asset_id = i.asset_id
        LEFT JOIN scan   s ON s.asset_id = i.asset_id""")


# --------------------------------------------------------------------------
# Record-vs-record: the two databases disagree with each other.
# --------------------------------------------------------------------------

@check("status_mismatch")
def status_mismatch(conn, fleet):
    out = []
    for r in fleet:
        if not r["ticket_id"] or not r["status"]:
            continue
        if r["status"] != r["stage"]:
            out.append(finding(
                "status_mismatch",
                f"Inventory says {r['status']}, ticket {r['ticket_id']} says {r['stage']}.",
                {"inventory_status": r["status"], "ticket_stage": r["stage"],
                 "inventory_updated_at": r["updated_at"], "stage_since": r["stage_since"]},
                asset_id=r["asset_id"], ticket_id=r["ticket_id"]))
    return out


@check("missing_ticket")
def missing_ticket(conn, fleet):
    out = []
    for r in fleet:
        if r["ticket_id"]:
            continue
        if r["status"] in ("operating", "decommissioned"):
            continue
        out.append(finding(
            "missing_ticket",
            f"{r['asset_id']} is in flight at stage {r['status']} with no ticket tracking it.",
            {"inventory_status": r["status"], "request_id": r["request_id"]},
            asset_id=r["asset_id"], request_id=r["request_id"]))
    return out


# --------------------------------------------------------------------------
# Record-vs-reality: the floor disagrees with the records.
# --------------------------------------------------------------------------

@check("serial_mismatch")
def serial_mismatch(conn, fleet):
    out = []
    for r in fleet:
        if not r["scan_id"] or not r["serial"] or not r["serial_seen"]:
            continue
        if r["serial"] != r["serial_seen"]:
            out.append(finding(
                "serial_mismatch",
                f"Rack scan read {r['serial_seen']} where inventory expects {r['serial']}.",
                {"inventory_serial": r["serial"], "scanned_serial": r["serial_seen"],
                 "rack_id": r["scan_rack"], "ru": r["scan_ru"], "scanned_at": r["scanned_at"]},
                asset_id=r["asset_id"], ticket_id=r["ticket_id"], rack_id=r["scan_rack"]))
    return out


@check("location_mismatch")
def location_mismatch(conn, fleet):
    out = []
    for r in fleet:
        if not r["scan_id"] or r["rack_id"] is None:
            continue
        if (r["rack_id"], r["ru"]) != (r["scan_rack"], r["scan_ru"]):
            out.append(finding(
                "location_mismatch",
                f"Inventory places {r['asset_id']} at {r['rack_id']} U{r['ru']}; "
                f"the scan found it at {r['scan_rack']} U{r['scan_ru']}.",
                {"inventory_location": f"{r['rack_id']} U{r['ru']}",
                 "scanned_location": f"{r['scan_rack']} U{r['scan_ru']}",
                 "scanned_at": r["scanned_at"]},
                asset_id=r["asset_id"], ticket_id=r["ticket_id"], rack_id=r["rack_id"]))
    return out


@check("not_cabled")
def not_cabled(conn, fleet):
    out = []
    floor = STAGE_I[config.CABLED_FROM]
    for r in fleet:
        if not r["scan_id"] or not r["stage"]:
            continue
        if r["stage"] == "decommissioned":
            continue
        if STAGE_I[r["stage"]] >= floor and not r["cabled"]:
            out.append(finding(
                "not_cabled",
                f"Ticket {r['ticket_id']} is at {r['stage']} but the scan shows "
                f"{r['asset_id']} is not cabled.",
                {"stage": r["stage"], "cabled": bool(r["cabled"]),
                 "powered": bool(r["powered"]), "rack_id": r["scan_rack"],
                 "ru": r["scan_ru"], "scanned_at": r["scanned_at"]},
                asset_id=r["asset_id"], ticket_id=r["ticket_id"], rack_id=r["scan_rack"]))
    return out


@check("ghost_asset")
def ghost_asset(conn, fleet):
    out = []
    floor = STAGE_I[config.PHYSICALLY_PRESENT_FROM]
    for r in fleet:
        if r["scan_id"] or not r["status"]:
            continue
        if r["status"] == "decommissioned":
            continue
        if STAGE_I[r["status"]] >= floor:
            out.append(finding(
                "ghost_asset",
                f"{r['asset_id']} is recorded at {r['rack_id']} U{r['ru']} in status "
                f"{r['status']}, but no floor scan has ever seen it.",
                {"status": r["status"], "expected_location": f"{r['rack_id']} U{r['ru']}",
                 "scans_found": 0},
                asset_id=r["asset_id"], ticket_id=r["ticket_id"], rack_id=r["rack_id"]))
    return out


@check("orphan_asset")
def orphan_asset(conn, fleet):
    known = {r["asset_id"] for r in fleet}
    out = []
    for s in db.rows(conn, "SELECT * FROM scan"):
        if s["asset_id"] in known:
            continue
        out.append(finding(
            "orphan_asset",
            f"{s['asset_id']} was scanned at {s['rack_id']} U{s['ru']} but has no "
            f"inventory record.",
            {"serial_seen": s["serial_seen"], "rack_id": s["rack_id"], "ru": s["ru"],
             "cabled": bool(s["cabled"]), "powered": bool(s["powered"]),
             "scanned_at": s["scanned_at"]},
            asset_id=s["asset_id"], rack_id=s["rack_id"]))
    return out


@check("zombie_decom")
def zombie_decom(conn, fleet):
    out = []
    for r in fleet:
        if r["status"] != "decommissioned" or not r["scan_id"]:
            continue
        if r["powered"]:
            out.append(finding(
                "zombie_decom",
                f"{r['asset_id']} is marked decommissioned but is still powered at "
                f"{r['scan_rack']} U{r['scan_ru']}.",
                {"status": r["status"], "closed_at": r["closed_at"],
                 "powered": True, "rack_id": r["scan_rack"], "ru": r["scan_ru"],
                 "scanned_at": r["scanned_at"]},
                asset_id=r["asset_id"], ticket_id=r["ticket_id"], rack_id=r["scan_rack"]))
    return out


# --------------------------------------------------------------------------
# Flow: the work itself is stuck or out of order.
# --------------------------------------------------------------------------

@check("stale_ticket")
def stale_ticket(conn, fleet):
    out = []
    for r in fleet:
        if not r["ticket_id"] or not r["stage"] or r["closed_at"]:
            continue
        sla = config.STAGE_SLA_DAYS.get(r["stage"], 9999)
        if sla >= 9999:
            continue
        age = business_days_between(parse(r["stage_since"]), parse(now_iso()))
        if age > sla:
            out.append(finding(
                "stale_ticket",
                f"Ticket {r['ticket_id']} has sat in {r['stage']} for {age} business "
                f"days (SLA {sla}).",
                {"stage": r["stage"], "business_days_in_stage": age, "sla_days": sla,
                 "stage_since": r["stage_since"], "assignee_team": r["assignee_team"]},
                asset_id=r["asset_id"], ticket_id=r["ticket_id"]))
    return out


def _event_paths(conn):
    paths = {}
    for e in db.rows(conn, "SELECT ticket_id, stage, at FROM ticket_event ORDER BY at, id"):
        paths.setdefault(e["ticket_id"], []).append((e["stage"], e["at"]))
    return paths


@check("stage_regression")
def stage_regression(conn, fleet):
    out = []
    by_ticket = {r["ticket_id"]: r for r in fleet if r["ticket_id"]}
    for ticket_id, path in _event_paths(conn).items():
        high = -1
        for stage, at in path:
            i = STAGE_I.get(stage, -1)
            if i < high:
                r = by_ticket.get(ticket_id, {})
                out.append(finding(
                    "stage_regression",
                    f"Ticket {ticket_id} moved back to {stage} after reaching "
                    f"{config.STAGES[high]}.",
                    {"path": [s for s, _ in path], "went_back_to": stage, "at": at},
                    asset_id=r.get("asset_id"), ticket_id=ticket_id))
                break
            high = max(high, i)
    return out


@check("stage_skip")
def stage_skip(conn, fleet):
    out = []
    by_ticket = {r["ticket_id"]: r for r in fleet if r["ticket_id"]}
    for ticket_id, path in _event_paths(conn).items():
        seen = [STAGE_I[s] for s, _ in path if s in STAGE_I]
        if not seen:
            continue
        missing = [config.STAGES[i] for i in range(min(seen), max(seen) + 1)
                   if i not in seen]
        if missing:
            r = by_ticket.get(ticket_id, {})
            out.append(finding(
                "stage_skip",
                f"Ticket {ticket_id} never recorded {', '.join(missing)}.",
                {"path": [s for s, _ in path], "missing_stages": missing},
                asset_id=r.get("asset_id"), ticket_id=ticket_id))
    return out


@check("request_undelivered")
def request_undelivered(conn, fleet):
    out = []
    for req in db.rows(conn, "SELECT * FROM request WHERE status != 'cancelled'"):
        if not req["needed_by"] or parse(req["needed_by"]) >= parse(now_iso()):
            continue
        assets = [r for r in fleet if r["request_id"] == req["request_id"]]
        # Count an asset as delivered if EITHER source says the hardware landed.
        # When the two disagree that is its own finding (status_mismatch); it
        # should not also show up here as an undelivered request.
        delivered = [r for r in assets if _reached(r, "operating")]
        if len(delivered) < req["qty"]:
            out.append(finding(
                "request_undelivered",
                f"{req['request_id']} asked for {req['qty']} hosts by "
                f"{req['needed_by'][:10]}; {len(delivered)} are live.",
                {"qty_requested": req["qty"], "qty_live": len(delivered),
                 "qty_in_flight": len(assets) - len(delivered),
                 "needed_by": req["needed_by"], "requester": req["requester"],
                 "team": req["team"], "site": req["site"]},
                request_id=req["request_id"]))
    return out


# --------------------------------------------------------------------------
# Capacity: the records are internally impossible.
# --------------------------------------------------------------------------

@check("double_booked_ru")
def double_booked_ru(conn, fleet):
    slots = {}
    for r in fleet:
        if r["rack_id"] is None or r["ru"] is None or r["status"] == "decommissioned":
            continue
        slots.setdefault((r["rack_id"], r["ru"]), []).append(r["asset_id"])
    out = []
    for (rack_id, ru), ids in slots.items():
        if len(ids) > 1:
            out.append(finding(
                "double_booked_ru",
                f"{len(ids)} assets are recorded at {rack_id} U{ru}: {', '.join(sorted(ids))}.",
                {"rack_id": rack_id, "ru": ru, "asset_ids": sorted(ids)},
                asset_id=sorted(ids)[-1], rack_id=rack_id))
    return out


@check("power_overcommit")
def power_overcommit(conn, fleet):
    out = []
    caps = {r["rack_id"]: r for r in db.rows(conn, "SELECT * FROM rack")}
    draw = {}
    for r in fleet:
        if r["rack_id"] is None or r["status"] == "decommissioned":
            continue
        draw[r["rack_id"]] = draw.get(r["rack_id"], 0.0) + (r["power_kw"] or 0.0)
    for rack_id, kw in draw.items():
        cap = caps.get(rack_id, {}).get("power_kw_cap")
        if cap and kw > cap:
            out.append(finding(
                "power_overcommit",
                f"{rack_id} is recorded at {kw:.1f} kW against a {cap:.1f} kW budget.",
                {"rack_id": rack_id, "recorded_draw_kw": round(kw, 2),
                 "budget_kw": cap, "over_by_kw": round(kw - cap, 2)},
                rack_id=rack_id))
    return out


# --------------------------------------------------------------------------

def run(conn, actor="scheduler"):
    """Run every check, persist the findings, return (run_id, findings)."""
    fleet = _joined(conn)
    found = []
    for fn in CHECKS:
        found.extend(fn(conn, fleet))

    run_id = "RUN-" + uuid.uuid4().hex[:8]
    records = len(fleet) + len(db.rows(conn, "SELECT scan_id FROM scan")) \
        + len(db.rows(conn, "SELECT ticket_id FROM ticket"))
    conn.execute("INSERT INTO run VALUES (?,?,?,?)",
                 (run_id, now_iso(), records, len(found)))

    existing = {r["finding_id"]: r for r in db.rows(conn, "SELECT * FROM finding")}
    for f in found:
        prior = existing.get(f["finding_id"])
        conn.execute(
            "INSERT OR REPLACE INTO finding (finding_id, run_id, kind, severity, asset_id,"
            " ticket_id, request_id, rack_id, summary, evidence, first_seen, status, caught_by)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f["finding_id"], run_id, f["kind"], f["severity"], f["asset_id"],
             f["ticket_id"], f["request_id"], f["rack_id"], f["summary"],
             json.dumps(f["evidence"]), prior["first_seen"] if prior else now_iso(),
             prior["status"] if prior else "open",
             prior["caught_by"] if prior else "checker"))

    # Anything that was open and is no longer reported has been resolved.
    still = {f["finding_id"] for f in found}
    for fid, r in existing.items():
        if r["status"] == "open" and fid not in still:
            conn.execute("UPDATE finding SET status='resolved' WHERE finding_id=?", (fid,))

    db.audit(conn, actor, "reconcile_run", "run", run_id,
             after={"records": records, "findings": len(found)})
    conn.commit()
    return run_id, found
