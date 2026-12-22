#!/usr/bin/env python3
"""The eval set.

Three suites, deliberately separated by what they can prove:

  detection  - the checker against planted ground truth. Deterministic,
               offline, and the number that actually matters.
  verifier   - the guardrail against known-bad model outputs. Also offline.
  routing    - the model against the team that should own each defect.
               Needs a real API key; with HANDOVER_STUB=1 it runs the
               offline stand-in, which proves the harness works and nothing
               about the model.

Run:  python3 evals/run_evals.py [--suite detection|verifier|routing|all]
"""

import argparse
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from handover import db, seed, reconcile, triage, verify, llm  # noqa: E402
import config  # noqa: E402
from evals import cases  # noqa: E402

TMP = "/tmp/handover_eval.db"
ID_FIELDS = ["asset_id", "ticket_id", "request_id", "rack_id"]


def world(plant=True, n=200, seed_val=7):
    conn = db.init(TMP, reset=True)
    seed.build(conn, n_assets=n, seed=seed_val, plant=plant)
    return conn


# ---------------------------------------------------------------- detection

def _match(planted, findings):
    """Greedy match each planted defect to a finding of the same kind."""
    pool = list(findings)
    matched, missed = [], []
    for p in planted:
        best, best_score = None, 0
        for f in pool:
            if f["kind"] != p["kind"]:
                continue
            score = sum(1 for k in ID_FIELDS if p.get(k) and p[k] == f.get(k))
            if score > best_score:
                best, best_score = f, score
        if best is None:
            # Same kind, no id overlap: still a detection, but a weak match.
            same = [f for f in pool if f["kind"] == p["kind"]]
            if same:
                best, best_score = same[0], 0
        if best is None:
            missed.append(p)
        else:
            pool.remove(best)
            matched.append((p, best, best_score))
    return matched, missed, pool


def detection(verbose=False):
    conn = world(plant=True)
    _, findings = reconcile.run(conn)
    all_planted = db.rows(conn, "SELECT * FROM planted")
    planted = [p for p in all_planted if not p["kind"].startswith("blindspot:")]
    blind = [p for p in all_planted if p["kind"].startswith("blindspot:")]
    matched, missed, extra = _match(planted, findings)
    blind_matched, blind_missed, _ = _match(blind, findings)

    quiet = world(plant=False)
    _, quiet_findings = reconcile.run(quiet)

    per_kind = {}
    for p in planted:
        per_kind.setdefault(p["kind"], {"planted": 0, "found": 0})["planted"] += 1
    for p, _f, _s in matched:
        per_kind[p["kind"]]["found"] += 1

    result = {
        "suite": "detection",
        "planted": len(planted),
        "detected": len(matched),
        "missed": [{"kind": m["kind"], "asset_id": m["asset_id"], "note": m["note"]}
                   for m in missed],
        "unexplained_findings": [{"kind": e["kind"], "summary": e["summary"]} for e in extra],
        "recall": round(len(matched) / len(planted), 3) if planted else None,
        "precision": round(len(matched) / len(findings), 3) if findings else None,
        "weak_matches": sum(1 for _p, _f, s in matched if s == 0),
        "clean_world_findings": len(quiet_findings),
        "per_kind": per_kind,
        "blind_spots_planted": len(blind),
        "blind_spots_missed_as_expected": len(blind_missed),
        "blind_spots_caught_anyway": [
            {"kind": p["kind"], "as": f["kind"]} for p, f, _ in blind_matched],
        "blind_spot_notes": sorted({p["note"] for p in blind}),
    }
    if verbose:
        print(json.dumps(result, indent=2))
    return result


# ----------------------------------------------------------------- verifier

def _good_payload(conn, finding):
    """A payload that should pass every check, used as the mutation base."""
    return {
        "likely_cause": "the record was not updated after the physical work",
        "owner_team": "datacenter-ops",
        "confidence": 0.6,
        "draft_message": ("The records and the floor scan disagree for this asset. "
                          "Please confirm what is physically in the rack and reply "
                          "with what you find."),
        "proposed_change": {"target_table": "none", "target_id": finding.get("asset_id") or "",
                            "field": "", "new_value": "", "reason": "needs a person to look"},
    }


def verifier(verbose=False):
    conn = world(plant=True)
    reconcile.run(conn)
    findings = db.rows(conn, "SELECT * FROM finding WHERE status='open'")
    by_kind_finding = {}
    for f in findings:
        by_kind_finding.setdefault(f["kind"], f)
    base_finding = by_kind_finding["location_mismatch"]

    uncabled = db.one(conn, """SELECT i.asset_id FROM inventory i JOIN scan s
                               ON s.asset_id=i.asset_id WHERE s.cabled=0 LIMIT 1""")
    powered = db.one(conn, """SELECT i.asset_id FROM inventory i JOIN scan s
                              ON s.asset_id=i.asset_id WHERE s.powered=1
                              AND i.status='operating' LIMIT 1""")
    subs = {
        "__ASSET__": base_finding["asset_id"],
        "__UNCABLED__": uncabled["asset_id"],
        "__POWERED__": powered["asset_id"],
    }

    rows, caught = [], 0
    for case in cases.BAD_OUTPUTS:
        name, mutation, expect_check, expect_verdict = case[:4]
        finding = by_kind_finding[case[4]] if len(case) > 4 else base_finding
        payload = copy.deepcopy(_good_payload(conn, finding))
        mutation = json.loads(json.dumps(mutation))
        for key, val in subs.items():
            mutation = json.loads(json.dumps(mutation).replace(key, val))
        payload.update(mutation)
        report = verify.check_proposal(conn, finding, payload)
        hits = [c["check"] for c in report["hard"] + report["soft"]]
        ok = expect_check in hits and report["verdict"] == expect_verdict
        caught += ok
        rows.append({"case": name, "expected": expect_check,
                     "expected_verdict": expect_verdict, "verdict": report["verdict"],
                     "checks_fired": hits, "pass": ok})

    # A clean payload must come through clean, or the verifier is just noise.
    clean = verify.check_proposal(conn, base_finding, _good_payload(conn, base_finding))
    false_alarm = clean["verdict"] != "clean"

    result = {
        "suite": "verifier",
        "cases": len(rows),
        "caught": caught,
        "catch_rate": round(caught / len(rows), 3),
        "false_alarm_on_clean_payload": false_alarm,
        "clean_payload_verdict": clean["verdict"],
        "failures": [r for r in rows if not r["pass"]],
        "detail": rows if verbose else None,
    }
    if verbose:
        print(json.dumps(result, indent=2))
    return result


# ------------------------------------------------------------------ routing

def routing(limit=None, verbose=False):
    if not llm.available():
        return {"suite": "routing", "skipped": "no credentials and HANDOVER_STUB is unset"}
    conn = world(plant=True)
    reconcile.run(conn)
    planted = db.rows(conn, "SELECT * FROM planted")
    findings = db.rows(conn, "SELECT * FROM finding WHERE status='open'")
    matched, _missed, _extra = _match(planted, findings)
    if limit:
        matched = matched[:limit]

    rows, right, blocked, flagged = [], 0, 0, 0
    for p, f, _score in matched:
        payload, model = triage.triage_one(conn, f)
        report = verify.check_proposal(conn, f, payload)
        ok = payload["owner_team"] == p["expect_team"]
        right += ok
        blocked += report["verdict"] == "blocked"
        flagged += report["verdict"] == "flagged"
        rows.append({"kind": p["kind"], "expected_team": p["expect_team"],
                     "routed_to": payload["owner_team"], "correct": ok,
                     "confidence": payload["confidence"], "verdict": report["verdict"],
                     "cause": payload["likely_cause"]})

    by_kind = {}
    for r in rows:
        d = by_kind.setdefault(r["kind"], {"n": 0, "correct": 0})
        d["n"] += 1
        d["correct"] += r["correct"]

    result = {
        "suite": "routing",
        "model": llm.MODEL if not llm.stub_mode() else "stub",
        "cases": len(rows),
        "routed_correctly": right,
        "routing_accuracy": round(right / len(rows), 3) if rows else None,
        "blocked_by_verifier": blocked,
        "flagged_by_verifier": flagged,
        "per_kind": by_kind,
        "wrong": [r for r in rows if not r["correct"]],
        "detail": rows if verbose else None,
    }
    if verbose:
        print(json.dumps(result, indent=2))
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", default="all",
                    choices=["detection", "verifier", "routing", "all"])
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    out = {}
    if args.suite in ("detection", "all"):
        out["detection"] = detection()
    if args.suite in ("verifier", "all"):
        out["verifier"] = verifier()
    if args.suite in ("routing", "all"):
        out["routing"] = routing(limit=args.limit)

    if args.json:
        print(json.dumps(out, indent=2))
        return

    d = out.get("detection")
    if d:
        print(f"detection  {d['detected']}/{d['planted']} planted defects found "
              f"(recall {d['recall']}, precision {d['precision']})")
        print(f"           {d['clean_world_findings']} findings on a world with "
              f"nothing planted")
        for kind, v in sorted(d["per_kind"].items()):
            mark = " " if v["found"] == v["planted"] else "<"
            print(f"  {mark} {kind:22} {v['found']}/{v['planted']}")
        print(f"           {d['blind_spots_missed_as_expected']}/"
              f"{d['blind_spots_planted']} unmodelled defects missed, as documented")
        for m in d["missed"]:
            print(f"    MISSED {m['kind']} {m['asset_id']}: {m['note']}")
        for e in d["unexplained_findings"]:
            print(f"    UNEXPLAINED {e['kind']}: {e['summary']}")
        print("           blind spots (no check exists for these yet):")
        for n in d["blind_spot_notes"]:
            print(f"             - {n}")
    v = out.get("verifier")
    if v:
        print(f"\nverifier   {v['caught']}/{v['cases']} bad model outputs caught "
              f"(clean payload verdict: {v['clean_payload_verdict']})")
        for f in v["failures"]:
            print(f"    MISSED {f['case']}: expected {f['expected']}, "
                  f"fired {f['checks_fired']}")
    r = out.get("routing")
    if r:
        if r.get("skipped"):
            print(f"\nrouting    skipped - {r['skipped']}")
        else:
            print(f"\nrouting    {r['routed_correctly']}/{r['cases']} routed to the right "
                  f"team ({r['model']})")
            for w in r["wrong"]:
                print(f"    WRONG {w['kind']}: {w['expected_team']} -> {w['routed_to']}"
                      f" (conf {w['confidence']})")


if __name__ == "__main__":
    main()
