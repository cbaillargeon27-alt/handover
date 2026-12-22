#!/usr/bin/env python3
"""Handover command line.

    python3 cli.py init                 build the synthetic data centre
    python3 cli.py check                run the checker
    python3 cli.py triage --limit 10    draft proposals for open findings
    python3 cli.py queue                show what is waiting for a person
    python3 cli.py show P-xxxx          one proposal, with the diff and the checks
    python3 cli.py approve P-xxxx --as you@firm.com
    python3 cli.py reject  P-xxxx --as you@firm.com --note "wrong team"
    python3 cli.py intake --file email.txt
    python3 cli.py digest
    python3 cli.py metrics
    python3 cli.py audit
    python3 cli.py serve
"""

import argparse
import json
import sys

from handover import db, seed, reconcile, triage, approvals, intake, digest, metrics, llm
import config

GREY, BOLD, RED, GREEN, YELLOW, OFF = (
    "\033[90m", "\033[1m", "\033[31m", "\033[32m", "\033[33m", "\033[0m")


def c(conn=None):
    return conn or db.init()


def cmd_init(args):
    conn = db.init(reset=True)
    seed.build(conn, n_assets=args.assets, seed=args.seed, plant=not args.clean)
    n = conn.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
    p = conn.execute("SELECT COUNT(*) FROM planted").fetchone()[0]
    print(f"built {n} assets across {len(config.SITES)} sites; {p} defects planted")
    print(f"db: {config.DB_PATH}")


def cmd_check(args):
    conn = c()
    run_id, found = reconcile.run(conn)
    print(f"{run_id}: {len(found)} findings")
    by = {}
    for f in found:
        by.setdefault(f["kind"], []).append(f)
    for kind in sorted(by, key=lambda k: -len(by[k])):
        sev = config.SEVERITY.get(kind, "medium")
        colour = {"high": RED, "medium": YELLOW, "low": GREY}[sev]
        print(f"  {colour}{sev:6}{OFF} {kind:22} {len(by[kind])}")
    if args.verbose:
        for f in found:
            print(f"\n  {f['finding_id']} {f['kind']}\n    {f['summary']}")


def cmd_triage(args):
    conn = c()
    if not llm.available():
        print("no API key found. Export ANTHROPIC_API_KEY, or run with HANDOVER_STUB=1\n"
              "to exercise the pipeline with the offline stand-in.", file=sys.stderr)
        return 1
    out = triage.propose_open(conn, limit=args.limit, kinds=args.kinds)
    print(f"drafted {len(out)} proposals")
    for pid, payload, report in out:
        mark = {"clean": GREEN + "ok" + OFF, "flagged": YELLOW + "flagged" + OFF,
                "blocked": RED + "BLOCKED" + OFF}[report["verdict"]]
        print(f"  {pid}  {payload['owner_team']:18} conf {payload['confidence']:.2f}  {mark}")
        for chk in report["hard"] + report["soft"]:
            print(f"      {chk['check']}: {chk['detail']}")


def cmd_queue(args):
    conn = c()
    rows = approvals.pending(conn)
    if not rows:
        print("nothing waiting for review")
        return
    print(f"{len(rows)} awaiting a person\n")
    for p in rows:
        d = approvals.diff_preview(conn, p)
        verdict = json.loads(p["verify"])["verdict"]
        mark = {"clean": GREEN + "clean" + OFF, "flagged": YELLOW + "flagged" + OFF,
                "blocked": RED + "blocked" + OFF}[verdict]
        print(f"{BOLD}{p['proposal_id']}{OFF}  {p['kind']}  [{p['severity']}]  {mark}")
        print(f"  {p['summary']}")
        print(f"  cause:  {p['likely_cause']}")
        print(f"  owner:  {p['owner_team']}   confidence: {p['confidence']}")
        if d.get("table"):
            print(f"  change: {d['table']}.{d['field']} on {d['id']}")
            print(f"          {RED}- {d['before']}{OFF}")
            print(f"          {GREEN}+ {d['after']}{OFF}")
        else:
            print(f"  change: {GREY}none - {d['note']}{OFF}")
        print()


def cmd_show(args):
    conn = c()
    p = db.one(conn, """SELECT p.*, f.kind, f.severity, f.summary, f.evidence
                        FROM proposal p JOIN finding f ON f.finding_id=p.finding_id
                        WHERE p.proposal_id=?""", (args.proposal_id,))
    if not p:
        print("no such proposal", file=sys.stderr)
        return 1
    print(json.dumps({
        "proposal": {k: p[k] for k in ("proposal_id", "status", "model", "owner_team",
                                      "confidence", "likely_cause", "draft_message")},
        "finding": {"kind": p["kind"], "severity": p["severity"], "summary": p["summary"],
                    "evidence": json.loads(p["evidence"])},
        "diff": approvals.diff_preview(conn, p),
        "verify": json.loads(p["verify"]),
    }, indent=2))


def cmd_approve(args):
    conn = c()
    try:
        res = approvals.approve(conn, args.proposal_id, args.actor, args.note, args.override)
    except PermissionError as e:
        print(f"{RED}refused{OFF}: {e}", file=sys.stderr)
        return 1
    print(f"applied {res['proposal_id']}: {res['before']} -> {res['after']}")


def cmd_reject(args):
    conn = c()
    approvals.reject(conn, args.proposal_id, args.actor, args.note)
    print(f"rejected {args.proposal_id}")


def cmd_intake(args):
    conn = c()
    if not llm.available():
        print("no API key; run with HANDOVER_STUB=1 for the offline stand-in",
              file=sys.stderr)
        return 1
    text = open(args.file).read() if args.file else args.text
    res = intake.intake(conn, text)
    p = res["parsed"]
    print(f"{BOLD}parsed request{OFF} (via {res['model']})")
    for k in ("requester", "team", "site", "qty", "model", "needed_by"):
        v = p.get(k)
        print(f"  {k:12} {v if v else GREY + '(not stated)' + OFF}")
    if p["missing_fields"]:
        print(f"  {YELLOW}missing{OFF}      {', '.join(p['missing_fields'])}")
    for q in p["clarifying_questions"]:
        print(f"  ask: {q}")
    v = res["verify"]
    print(f"  checks: {v['verdict']}")
    for chk in v["hard"] + v["soft"]:
        print(f"    {chk['check']}: {chk['detail']}")


def cmd_digest(args):
    conn = c()
    if not llm.available():
        print("no API key; run with HANDOVER_STUB=1 for the offline stand-in",
              file=sys.stderr)
        return 1
    payload, model = digest.weekly(conn)
    print(digest.render(payload, model))


def cmd_metrics(args):
    conn = c()
    s = metrics.snapshot(conn)
    if args.json:
        print(json.dumps(s, indent=2))
        return
    print(metrics.automation_line(conn))
    print()
    for k in ("records_compared", "findings_total", "findings_open", "findings_resolved",
              "proposals", "verifier_blocked", "verifier_block_rate",
              "human_accept_rate", "decisions_taken", "est_hours_saved"):
        print(f"  {k:22} {s[k]}")
    print(f"  {GREY}hours figure is an estimate from {s['minutes_assumption']}{OFF}")


def cmd_audit(args):
    conn = c()
    for r in db.rows(conn, "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (args.limit,)):
        print(f"{r['at']}  {r['actor']:16} {r['action']:20} "
              f"{r['object_type'] or '':10} {r['object_id'] or ''}")
        if r["before"] or r["after"]:
            print(f"    {GREY}{r['before']} -> {r['after']}{OFF}")


def cmd_serve(args):
    from app import app
    print(f"dashboard on http://127.0.0.1:{args.port}")
    app.run(port=args.port, debug=False)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init"); p.set_defaults(fn=cmd_init)
    p.add_argument("--assets", type=int, default=200)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--clean", action="store_true", help="plant no defects")

    p = sub.add_parser("check"); p.set_defaults(fn=cmd_check)
    p.add_argument("-v", "--verbose", action="store_true")

    p = sub.add_parser("triage"); p.set_defaults(fn=cmd_triage)
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--kinds", nargs="*")

    p = sub.add_parser("queue"); p.set_defaults(fn=cmd_queue)

    p = sub.add_parser("show"); p.set_defaults(fn=cmd_show)
    p.add_argument("proposal_id")

    p = sub.add_parser("approve"); p.set_defaults(fn=cmd_approve)
    p.add_argument("proposal_id")
    p.add_argument("--as", dest="actor", required=True)
    p.add_argument("--note")
    p.add_argument("--override", action="store_true",
                   help="apply a proposal the verifier blocked (logged as an override)")

    p = sub.add_parser("reject"); p.set_defaults(fn=cmd_reject)
    p.add_argument("proposal_id")
    p.add_argument("--as", dest="actor", required=True)
    p.add_argument("--note", required=True)

    p = sub.add_parser("intake"); p.set_defaults(fn=cmd_intake)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--file")
    g.add_argument("--text")

    p = sub.add_parser("digest"); p.set_defaults(fn=cmd_digest)

    p = sub.add_parser("metrics"); p.set_defaults(fn=cmd_metrics)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("audit"); p.set_defaults(fn=cmd_audit)
    p.add_argument("--limit", type=int, default=25)

    p = sub.add_parser("serve"); p.set_defaults(fn=cmd_serve)
    p.add_argument("--port", type=int, default=5005)

    args = ap.parse_args()
    sys.exit(args.fn(args) or 0)


if __name__ == "__main__":
    main()
