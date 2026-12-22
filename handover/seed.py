"""Builds a synthetic data center, then deliberately breaks parts of it.

Two rules make the eval set trustworthy:
  1. The clean world must produce zero findings. If the generator leaks an
     accidental defect, precision numbers become meaningless.
  2. Every injected defect writes a row to `planted`, so the eval set has
     ground truth without anyone hand-labelling anything.
"""

import random
from datetime import timedelta

from handover import db
from handover.clock import iso, now, days_ago
import config

MODELS = [
    ("Dell R760 2x8480 1TB", 0.62),
    ("Dell R660 2x6448 512G", 0.45),
    ("HPE DL380 G11 768G", 0.55),
    ("Supermicro 2125HS 1.5TB", 0.70),
]
FIRST = ["amir", "priya", "dan", "sofia", "ken", "marta", "luis", "nina", "omar", "rachel"]
LAST = ["okafor", "raman", "levine", "costa", "tanaka", "ibarra", "mensah", "petrov", "hughes", "cho"]

# How a healthy fleet is distributed across the lifecycle at any one moment.
STAGE_MIX = [
    ("operating", 0.62),
    ("validated", 0.05),
    ("provisioned", 0.06),
    ("cabled", 0.05),
    ("racked", 0.05),
    ("received", 0.04),
    ("ordered", 0.05),
    ("approved", 0.02),
    ("requested", 0.02),
    ("decom_requested", 0.02),
    ("decommissioned", 0.02),
]


def _stage_index(stage):
    return config.STAGES.index(stage)


def _pick_stage(rng):
    r = rng.random()
    acc = 0.0
    for stage, w in STAGE_MIX:
        acc += w
        if r <= acc:
            return stage
    return "operating"


def build(conn, n_assets=200, seed=7, plant=True):
    rng = random.Random(seed)
    _racks(conn, rng)
    assets = _fleet(conn, rng, n_assets)
    conn.commit()
    if plant:
        inject(conn, rng, assets)
        inject_blind_spots(conn, rng)
        conn.commit()
    return assets


def _racks(conn, rng):
    for site in config.SITES:
        for row_label in ["A", "B", "C", "D"]:
            conn.execute(
                "INSERT OR REPLACE INTO rack VALUES (?,?,?,?,?)",
                (f"{site}-{row_label}01", site, row_label, 42, 12.0),
            )


def _person(rng):
    return f"{rng.choice(FIRST)}.{rng.choice(LAST)}"


def _fleet(conn, rng, n_assets):
    racks = [r["rack_id"] for r in db.rows(conn, "SELECT rack_id FROM rack")]
    rack_next_ru = {r: 2 for r in racks}
    rack_count = {r: 0 for r in racks}
    assets = []
    n = 0
    req_i = 0

    while n < n_assets:
        req_i += 1
        request_id = f"REQ-{1000 + req_i}"
        qty = rng.randint(2, 10)
        site = rng.choice(config.SITES)
        model, power = rng.choice(MODELS)
        team = rng.choice(["app-owner", "capacity-planning", "linux-eng"])
        created = days_ago(rng.randint(20, 220))
        # A clean request is either already fulfilled or not yet due.
        needed = created + timedelta(days=rng.randint(45, 120))
        fulfilled = needed < now()
        conn.execute(
            "INSERT INTO request VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (request_id, _person(rng), team, site, qty, model, iso(needed),
             rng.choice([
                 "capacity for Q1 research workload",
                 "replacing end-of-life hosts",
                 "new strategy onboarding",
                 "market data fan-out capacity",
             ]),
             "fulfilled" if fulfilled else "in_flight", iso(created), None),
        )

        site_racks = [r for r in racks if r.startswith(site)]
        made = 0
        for _ in range(qty):
            if n >= n_assets:
                break
            n += 1
            made += 1
            asset_id = f"AST-{20000 + n}"
            serial = f"SN{rng.randint(10**9, 10**10 - 1)}"
            # If the request is fulfilled, its assets are live; otherwise mid-flight.
            if fulfilled:
                # Procurement closed the request, so every asset on it is live
                # (a few have since been retired). Anything else would be a
                # defect, and the baseline world is not allowed to have any.
                stage = "decommissioned" if rng.random() < 0.04 else "operating"
            else:
                stage = _pick_stage(rng)
                if _stage_index(stage) >= _stage_index("operating"):
                    stage = rng.choice(["ordered", "received", "racked", "cabled"])
            rack = rng.choice([r for r in site_racks if rack_count[r] < 10] or site_racks)
            placed = _stage_index(stage) >= _stage_index(config.PHYSICALLY_PRESENT_FROM)
            if placed:
                ru = rack_next_ru[rack]
                rack_next_ru[rack] += 2
                rack_count[rack] += 1
            else:
                rack, ru = None, None

            hostname = None
            if _stage_index(stage) >= _stage_index("provisioned"):
                hostname = f"{site.lower()}-{model.split()[0][:3].lower()}-{n:04d}"

            opened = created + timedelta(days=rng.randint(0, 5))
            # Keep the current stage inside its SLA so the clean world is quiet.
            sla = config.STAGE_SLA_DAYS[stage]
            age = rng.randint(0, max(1, min(sla - 1, 20))) if sla < 9999 else rng.randint(1, 400)
            stage_since = days_ago(age)
            if stage_since < opened:
                stage_since = opened

            conn.execute(
                "INSERT INTO inventory VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (asset_id, request_id, serial, model, hostname, rack, ru,
                 stage, team, power, iso(stage_since)),
            )
            ticket_id = f"CHG-{70000 + n}"
            conn.execute(
                "INSERT INTO ticket VALUES (?,?,?,?,?,?,?,?,?)",
                (ticket_id, asset_id, request_id, stage, _owner_for(stage),
                 iso(opened), iso(stage_since),
                 iso(stage_since) if stage == "decommissioned" else None,
                 None),
            )
            # Event history: every stage up to the current one, in order.
            span = max(1, (stage_since - opened).days)
            path = config.STAGES[: _stage_index(stage) + 1]
            for i, st in enumerate(path):
                at = opened + timedelta(days=int(span * i / max(1, len(path) - 1)))
                conn.execute(
                    "INSERT INTO ticket_event (ticket_id, stage, at) VALUES (?,?,?)",
                    (ticket_id, st, iso(at)),
                )
            if placed:
                conn.execute(
                    "INSERT INTO scan VALUES (?,?,?,?,?,?,?,?)",
                    (f"SCN-{n}", asset_id, serial, rack, ru,
                     1 if _stage_index(stage) >= _stage_index(config.CABLED_FROM) else 0,
                     1 if _stage_index(stage) >= _stage_index(config.LIVE_FROM)
                       and stage != "decommissioned" else 0,
                     iso(days_ago(1))),
                )
            assets.append(asset_id)
        if made < qty:
            # The fleet cap cut this request short. Trim the ask to match, so the
            # baseline world does not report an undelivered request nobody planted.
            conn.execute("UPDATE request SET qty=? WHERE request_id=?", (made, request_id))
    return assets


def _owner_for(stage):
    i = _stage_index(stage)
    if i <= _stage_index("ordered"):
        return "procurement"
    if i <= _stage_index("racked"):
        return "datacenter-ops"
    if i == _stage_index("cabled"):
        return "network"
    if i <= _stage_index("validated"):
        return "linux-eng"
    if i <= _stage_index("handover"):
        return "app-owner"
    return "datacenter-ops"


def _plant(conn, kind, expect_team, note, **ids):
    conn.execute(
        "INSERT INTO planted (kind, asset_id, ticket_id, request_id, rack_id, expect_team, note)"
        " VALUES (?,?,?,?,?,?,?)",
        (kind, ids.get("asset_id"), ids.get("ticket_id"), ids.get("request_id"),
         ids.get("rack_id"), expect_team, note),
    )


def _pool(conn, where, limit=400):
    return db.rows(conn, f"""
        SELECT i.*, t.ticket_id, t.stage, s.scan_id, s.cabled, s.powered
        FROM inventory i
        LEFT JOIN ticket t ON t.asset_id = i.asset_id
        LEFT JOIN scan s   ON s.asset_id = i.asset_id
        WHERE {where} LIMIT {limit}""")


def inject(conn, rng, assets):
    """Plant a known set of defects. Each one writes its own ground truth."""
    used = set()

    def take(pool, k):
        out = []
        for row in pool:
            if row["asset_id"] in used:
                continue
            out.append(row)
            used.add(row["asset_id"])
            if len(out) == k:
                break
        return out

    live = _pool(conn, "i.status='operating' AND s.scan_id IS NOT NULL")
    rng.shuffle(live)

    # 1. The barcode on the rail does not match the record.
    for row in take(live, 3):
        conn.execute("UPDATE scan SET serial_seen=? WHERE asset_id=?",
                     (f"SN{rng.randint(10**9, 10**10 - 1)}", row["asset_id"]))
        _plant(conn, "serial_mismatch", "datacenter-ops",
               "scan serial differs from inventory serial", asset_id=row["asset_id"])

    # 2. The box physically moved and nobody updated inventory.
    for row in take(live, 3):
        conn.execute("UPDATE scan SET ru=? WHERE asset_id=?",
                     ((row["ru"] or 2) + 11, row["asset_id"]))
        _plant(conn, "location_mismatch", "datacenter-ops",
               "scan rack/ru differs from inventory", asset_id=row["asset_id"])

    # 3. Inventory and the ticket tool disagree with each other.
    for row in take(live, 3):
        conn.execute("UPDATE inventory SET status='validated' WHERE asset_id=?", (row["asset_id"],))
        _plant(conn, "status_mismatch", "datacenter-ops",
               "inventory status != ticket stage", asset_id=row["asset_id"],
               ticket_id=row["ticket_id"])

    # 4. Ticket marched past 'cabled' but the box was never cabled.
    for row in take(live, 3):
        conn.execute("UPDATE scan SET cabled=0, powered=0 WHERE asset_id=?", (row["asset_id"],))
        _plant(conn, "not_cabled", "network",
               "ticket is past cabled but the scan shows no cabling",
               asset_id=row["asset_id"], ticket_id=row["ticket_id"])

    # 5. Records say it is racked; the floor has never seen it.
    for row in take(live, 3):
        conn.execute("DELETE FROM scan WHERE asset_id=?", (row["asset_id"],))
        _plant(conn, "ghost_asset", "datacenter-ops",
               "asset is racked on paper but absent from every floor scan",
               asset_id=row["asset_id"], ticket_id=row["ticket_id"])

    # 6. Something is in the rack that the asset database has never heard of.
    for i in range(3):
        rack = rng.choice([r["rack_id"] for r in db.rows(conn, "SELECT rack_id FROM rack")])
        conn.execute("INSERT INTO scan VALUES (?,?,?,?,?,?,?,?)",
                     (f"SCN-ORPH-{i}", f"AST-{90000 + i}",
                      f"SN{rng.randint(10**9, 10**10 - 1)}", rack, 38 + i, 1, 1,
                      iso(days_ago(1))))
        _plant(conn, "orphan_asset", "datacenter-ops",
               "scanned asset has no inventory record", asset_id=f"AST-{90000 + i}",
               rack_id=rack)

    # 7. Decommissioned on paper, still drawing power.
    for row in take(live, 3):
        conn.execute("UPDATE inventory SET status='decommissioned' WHERE asset_id=?",
                     (row["asset_id"],))
        conn.execute("UPDATE ticket SET stage='decommissioned', closed_at=? WHERE asset_id=?",
                     (iso(days_ago(20)), row["asset_id"]))
        conn.execute(
            "INSERT INTO ticket_event (ticket_id, stage, at) VALUES (?,?,?)",
            (row["ticket_id"], "decom_requested", iso(days_ago(30))))
        conn.execute(
            "INSERT INTO ticket_event (ticket_id, stage, at) VALUES (?,?,?)",
            (row["ticket_id"], "decommissioned", iso(days_ago(20))))
        _plant(conn, "zombie_decom", "datacenter-ops",
               "marked decommissioned but the scan shows it powered",
               asset_id=row["asset_id"], ticket_id=row["ticket_id"])

    # 8. Tickets parked in one stage well past their SLA.
    inflight = _pool(conn, "t.stage IN ('racked','cabled','provisioned','received')")
    rng.shuffle(inflight)
    # Regression and skip rewrite stage history, so they need a ticket whose
    # history is long enough to rewrite.
    deep = [r for r in inflight if _stage_index(r["stage"]) > _stage_index("racked")]
    for row in take(inflight, 3):
        conn.execute("UPDATE ticket SET stage_since=? WHERE asset_id=?",
                     (iso(days_ago(24)), row["asset_id"]))
        _plant(conn, "stale_ticket", _owner_for(row["stage"]),
               f"ticket sat in {row['stage']} for 24 days",
               asset_id=row["asset_id"], ticket_id=row["ticket_id"])

    # 9. Stage history that moves backwards.
    for row in take(deep, 2):
        conn.execute("INSERT INTO ticket_event (ticket_id, stage, at) VALUES (?,?,?)",
                     (row["ticket_id"], "received", iso(days_ago(2))))
        conn.execute("INSERT INTO ticket_event (ticket_id, stage, at) VALUES (?,?,?)",
                     (row["ticket_id"], row["stage"], iso(days_ago(1))))
        _plant(conn, "stage_regression", "datacenter-ops",
               "stage history goes backwards", asset_id=row["asset_id"],
               ticket_id=row["ticket_id"])

    # 10. Stage history that jumps a step.
    for row in take(deep, 2):
        conn.execute("DELETE FROM ticket_event WHERE ticket_id=? AND stage='racked'",
                     (row["ticket_id"],))
        _plant(conn, "stage_skip", "datacenter-ops",
               "racked was never recorded", asset_id=row["asset_id"],
               ticket_id=row["ticket_id"])

    # 11. Two assets recorded in one rack unit.
    pairs = take(live, 4)
    for a, b in zip(pairs[::2], pairs[1::2]):
        conn.execute("UPDATE inventory SET rack_id=?, ru=? WHERE asset_id=?",
                     (a["rack_id"], a["ru"], b["asset_id"]))
        conn.execute("UPDATE scan SET rack_id=?, ru=? WHERE asset_id=?",
                     (a["rack_id"], a["ru"], b["asset_id"]))
        _plant(conn, "double_booked_ru", "capacity-planning",
               "two assets recorded at the same rack unit",
               asset_id=b["asset_id"], rack_id=a["rack_id"])

    # 12. In-flight asset with no ticket tracking it.
    for row in take(inflight, 3):
        conn.execute("DELETE FROM ticket_event WHERE ticket_id=?", (row["ticket_id"],))
        conn.execute("DELETE FROM ticket WHERE asset_id=?", (row["asset_id"],))
        _plant(conn, "missing_ticket", "datacenter-ops",
               "in-flight asset with no ticket", asset_id=row["asset_id"])

    # 13. Requests past their date with fewer boxes than asked for.
    reqs = db.rows(conn, "SELECT * FROM request WHERE status='in_flight' LIMIT 3")
    for r in reqs:
        conn.execute("UPDATE request SET needed_by=?, qty=? WHERE request_id=?",
                     (iso(days_ago(18)), r["qty"] + 4, r["request_id"]))
        _plant(conn, "request_undelivered", "procurement",
               "past needed-by date with assets still undelivered",
               request_id=r["request_id"])

    # 14. A rack quietly pushed past its power budget.
    rack = db.one(conn, """SELECT rack_id, COUNT(*) c FROM inventory
                           WHERE rack_id IS NOT NULL AND status='operating'
                           GROUP BY rack_id ORDER BY c DESC LIMIT 1""")
    conn.execute("UPDATE inventory SET power_kw=1.9 WHERE rack_id=? AND status='operating'",
                 (rack["rack_id"],))
    _plant(conn, "power_overcommit", "capacity-planning",
           "rack draw exceeds its power budget", rack_id=rack["rack_id"])


# --------------------------------------------------------------------------
# Known blind spots.
#
# These are real defects that this checker cannot see, because nothing in the
# model of the world expresses them. They are planted on purpose so the eval
# reports them as missed every single run, instead of the suite quietly
# scoring 100% on the only defects it was built to find.
#
# Each one is a candidate for the next check to write.
# --------------------------------------------------------------------------

BLIND_SPOTS = {
    "blindspot:stale_scan":
        "the floor scan is months old, so 'physical truth' is itself out of date "
        "and the checker treats it as current",
    "blindspot:duplicate_serial":
        "two assets carry the same serial in both inventory and the scan, so no "
        "per-asset comparison can see it",
    "blindspot:wrong_owner_team":
        "the asset is owned by a different team than the one that requested it",
    "blindspot:hostname_convention":
        "the hostname does not follow the site naming convention",
}


def inject_blind_spots(conn, rng, per_kind=2):
    live = _pool(conn, "i.status='operating' AND s.scan_id IS NOT NULL")
    rng.shuffle(live)
    used = set()

    def take(k):
        out = []
        for row in live:
            if row["asset_id"] in used:
                continue
            used.add(row["asset_id"])
            out.append(row)
            if len(out) == k:
                break
        return out

    for row in take(per_kind):
        conn.execute("UPDATE scan SET scanned_at=? WHERE asset_id=?",
                     (iso(days_ago(140)), row["asset_id"]))
        _plant(conn, "blindspot:stale_scan", "datacenter-ops",
               BLIND_SPOTS["blindspot:stale_scan"], asset_id=row["asset_id"])

    rows = take(per_kind * 2)
    for a, b in zip(rows[::2], rows[1::2]):
        conn.execute("UPDATE inventory SET serial=? WHERE asset_id=?", (a["serial"], b["asset_id"]))
        conn.execute("UPDATE scan SET serial_seen=? WHERE asset_id=?", (a["serial"], b["asset_id"]))
        _plant(conn, "blindspot:duplicate_serial", "datacenter-ops",
               BLIND_SPOTS["blindspot:duplicate_serial"], asset_id=b["asset_id"])

    for row in take(per_kind):
        req = db.one(conn, "SELECT team FROM request WHERE request_id=?", (row["request_id"],))
        other = [t for t in config.TEAMS if t != (req or {}).get("team")]
        conn.execute("UPDATE inventory SET owner_team=? WHERE asset_id=?",
                     (rng.choice(other), row["asset_id"]))
        _plant(conn, "blindspot:wrong_owner_team", "app-owner",
               BLIND_SPOTS["blindspot:wrong_owner_team"], asset_id=row["asset_id"])

    for row in take(per_kind):
        conn.execute("UPDATE inventory SET hostname=? WHERE asset_id=?",
                     (f"tmp-build-{rng.randint(1, 99):02d}", row["asset_id"]))
        _plant(conn, "blindspot:hostname_convention", "linux-eng",
               BLIND_SPOTS["blindspot:hostname_convention"], asset_id=row["asset_id"])
