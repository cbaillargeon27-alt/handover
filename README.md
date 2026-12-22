# Handover

**An AI copilot for the server lifecycle: it tracks every host from request to
retirement, catches records that disagree with reality before anyone else does,
and drafts the follow-up — but it never changes a system of record without a
person approving the change.**

All data here is synthetic. Nothing in this repository touches a real asset
database, a real ticket queue, or a real rack.

---

## Why this exists

Hardware delivery runs on three systems that are each right about something
different: an asset database, a ticket queue, and whatever is physically in the
rack. They fall out of step quietly, and the usual answer is that someone
double-checks. That does not scale, and it is not a control — it is a habit.

This is the other answer: a comparison that runs on a schedule with nobody
watching, a model that explains and drafts but cannot write, and a verifier
that re-reads the model's output before a person ever sees it.

## How it works

Three layers, deliberately separated by how much you can trust them.

### 1. A synthetic data centre — `handover/seed.py`

200 hosts across 5 sites and 20 racks, with three systems of record that
disagree in planted, known ways: serials that do not match, hosts recorded in
the wrong rack unit, tickets that marched past cabling on a box nobody cabled,
assets decommissioned on paper and still drawing power, requests past their
date with hosts still missing.

Every injected defect writes its own ground truth, so the eval set is labelled
by construction rather than by hand.

### 2. The checker — `handover/reconcile.py`

Fourteen comparisons between inventory, tickets and the floor scan. Plain
Python: no model, nothing probabilistic, same answer every time. It runs
unattended and labels each disagreement with a kind, a severity and the
evidence that produced it.

This is the layer that replaces "someone double-checks".

### 3. The model — `handover/triage.py`, `intake.py`, `digest.py`

Claude does the three jobs that need judgment and language:

- **Intake** turns a request that arrived as a messy email into a structured
  record — and says which fields the email never stated, instead of guessing
  them. The useful output is the gap, not the tidy record.
- **Triage** takes one finding and returns the likely cause, the owning team,
  the message to send them, and a single-field change that would make the
  record honest. It returns a proposal. It does not apply it.
- **Digest** writes the Monday note: what needs a decision, what is stuck, how
  long, and who owns it.

Every call uses structured outputs, so nothing downstream parses prose.

## The guardrails

This is the part worth reading.

**The model cannot write.** `handover/llm.py` has no database handle. It takes
dicts and returns dicts. `handover/approvals.py` is the only module in the
project that updates a system of record, and it requires a named approver.

**Code re-checks the model before a person sees it.** `handover/verify.py` runs
eight checks against the database, not against taste: does every id it named
exist, is that serial real, is that hostname real, is that team real, is that
field one it is allowed to touch, does the row exist, and — the important one —
*would applying this change make the records contradict the floor scan?*
Marking a box `operating` when the scan says it was never cabled is blocked, no
matter how confident the model was.

**Hard failures block; soft failures warn.** A blocked proposal cannot be
approved from the queue. A person can still override it, and the override is
logged as an override.

**Everything is auditable.** Every proposal, decision and applied change writes
a row with a before/after pair and a name.

## What the evals say

Three suites, separated by what each can actually prove.

```
detection  37/37 planted defects found (recall 1.0, precision 1.0)
           0 findings on a world with nothing planted
           8/8 unmodelled defects missed, as documented

verifier   15/15 bad model outputs caught (clean payload verdict: clean)

routing    needs an API key — see below
```

Two caveats, because the numbers mean less than they look like they do:

- **Recall of 1.0 is weak evidence on its own.** I planted those defects and I
  wrote the checks for them, so of course it finds them. The two numbers that
  carry weight are the *zero findings on a world with nothing planted* — the
  generator leaked four false positives before it got there, and finding them
  was most of the work — and the **eight planted defects it misses every run**,
  which are documented blind spots with no check written for them yet
  (`docs/lifecycle.md`).
- **The verifier suite is the one I would show first.** Fifteen deliberately
  bad model outputs — invented asset ids, invented serials, writes to fields it
  may not touch, a change that contradicts the floor scan — and a clean payload
  that must come through clean, so the guardrail is not just noise.

**Routing accuracy needs a real key and is not reported here.** With
`HANDOVER_STUB=1` the suite runs against an offline rule-based stand-in, which
proves the harness works and nothing whatsoever about the model. Any number
produced that way would be a number about a dictionary lookup.

## Running it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

.venv/bin/python cli.py init              # build the synthetic data centre
.venv/bin/python cli.py check             # run the checker
.venv/bin/python evals/run_evals.py       # detection + verifier suites, offline
.venv/bin/python cli.py serve             # dashboard on :5005
```

### Presentation mode

`/walkthrough` tells the same system as eight steps, built from the live
database rather than from screenshots. Three of them are things you hand to
the person watching:

- **Step 2** is an animated diagram of the pipeline. A record travels from the
  three systems of record through the checker, becomes a finding, is explained
  by Claude, and hits the verifier — where one path stops dead and only the
  clean one reaches a person. Run either path on its own, and **click any
  station** to see what it actually does (the lifecycle map and its SLAs live
  behind the checker).
- **Step 4** lists every finding on this run. Click one for the evidence that
  produced it.
- **Step 6** is the one to hand over. Fifteen deliberately bad model outputs,
  each run through the real verifier when the page loaded — pick any of them
  and watch it get thrown back. The last entry is a *correct* answer, and it
  comes through clean, because a guardrail that blocks everything is not a
  guardrail.

It is keyboard-only, and every step fits one screen — nothing scrolls the
page. `←` `→` step the animation first and move to the next slide only once
there is nothing left to show, so the pipeline walks station by station under
your thumb rather than needing the mouse. `↑` `↓` walk a list, `1`–`8` jump,
`R` plays the animation through on its own, `N` toggles speaker notes, `Esc`
returns to the dashboard. Animation is skipped entirely under
`prefers-reduced-motion`.

```bash
HANDOVER_STUB=1 .venv/bin/python cli.py demo   # or with a real key, drop the prefix
.venv/bin/python cli.py serve                  # then open /walkthrough
```

`cli.py demo` runs the real pipeline end to end — seed, check, triage, then a
genuine approve and a genuine reject — so step 8 has an actual audit trail to
show. Nothing in it is staged.

The AI layer needs credentials:

```bash
export ANTHROPIC_API_KEY=...
.venv/bin/python cli.py triage --limit 10
.venv/bin/python cli.py intake --file examples/request_email.txt
.venv/bin/python cli.py digest
.venv/bin/python evals/run_evals.py --suite routing
```

Without a key, prefix any of those with `HANDOVER_STUB=1` to exercise the
pipeline against the offline stand-in. Stub output is labelled `stub` on every
row it produces.

Reviewing and applying:

```bash
.venv/bin/python cli.py queue                        # what is waiting for a person
.venv/bin/python cli.py show P-xxxxxxxx               # the diff and every check
.venv/bin/python cli.py approve P-xxxxxxxx --as you   # applies it, with your name on it
.venv/bin/python cli.py reject  P-xxxxxxxx --as you --note "wrong team"
.venv/bin/python cli.py audit                        # everything that happened
```

## Layout

```
config.py              stages, SLAs, teams, severities, the hours assumption
handover/
  db.py                schema - three systems of record, kept separate
  seed.py              the synthetic data centre and its planted defects
  reconcile.py         the checker: 14 deterministic comparisons
  llm.py               the only module that calls Claude; no database handle
  triage.py            finding -> cause, owner, draft message, proposed change
  intake.py            email -> structured request + what the email never said
  verify.py            code that re-checks the model's output
  approvals.py         the only module that writes to a system of record
  digest.py            the weekly note
  metrics.py           what the tool is doing, in numbers
evals/
  cases.py             15 bad model outputs + 4 messy intake emails
  run_evals.py         detection / verifier / routing
app.py, templates/     the dashboard
docs/lifecycle.md      the process map: stages, owners, SLAs, blind spots
```

## A note on the styling

The dashboard uses Millennium's own design tokens, read off `mlp.com`'s
computed styles rather than guessed at: `#1434CB` for the blue the site is set
in, `#071945` for its navy, Prata for display type, and a Helvetica-metric
stack standing in for Nimbus Sans.

One deliberate departure: the brand site sets body copy in the blue at a 1.1
line-height, which is right for a landing page and wrong for a screen of
tables. Long text and table rows here are set in the navy at a readable
measure, and the blue carries structure, marks and emphasis. Status colours
(red / amber / green) are *not* themed to the brand — they are reserved for
state, and each one always travels with its word rather than relying on colour.

There is no logo and no claim of affiliation. This is a personal project built
on synthetic data; it borrows the visual language so it reads as a plausible
internal tool, nothing more.

## What this is not

It is not a model of anyone's real infrastructure. The lifecycle in
`docs/lifecycle.md` is a reasonable generic one, built from the shape of the
problem rather than from any particular organisation's process; a real one
would differ in the stages, the owners and especially the SLAs, and the checks
would follow those differences.

The hours-saved figure on the dashboard is an estimate derived from a stated
per-finding assumption in `config.py`, not a measurement, and it is labelled
that way wherever it appears. The honest numbers are the counts: records
compared, disagreements found, proposals accepted or thrown out by a person.

## What I would build next

1. **The four blind spots** in `docs/lifecycle.md` — scan freshness first,
   since a stale floor walk silently undermines every other check.
2. **Learning from rejections.** Every rejected proposal has a reason attached
   and nothing currently reads them. Routing accuracy per team, over time, is
   the obvious first metric to move.
3. **Real connectors** behind the same interface — NetBox and ServiceNow read
   paths, with the floor scan from whatever the DCIM actually exposes. The
   checker and the approval gate would not change.
4. **A second opinion on high-severity findings** — a cheaper model doing an
   independent pass, with disagreement between the two as its own signal.
