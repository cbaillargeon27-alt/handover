"""Turns a request that arrived as an email into a structured request row -
and, just as importantly, says what the email did not tell us.

The interesting output is `missing_fields`. A tool that guesses a site and a
date to produce a tidy record is worse than the email it replaced, because the
guess is now indistinguishable from a fact.
"""

import json
import re

from handover import db, llm
from handover.clock import now_iso
import config

SYSTEM = f"""You read hardware requests that arrive as plain email and turn them
into a structured request record for an infrastructure team.

Valid sites: {', '.join(config.SITES)}
Valid requesting teams: {', '.join(config.TEAMS)}

Rules:
  - Extract only what the email actually says. Do not infer a site from a team
    name, a quantity from vague wording, or a date from urgency.
  - Any required field the email does not state goes in missing_fields, and the
    field itself is left empty. A record with an honest gap is more useful than
    a complete-looking record with a guess in it.
  - clarifying_questions are what you would send back to the requester. One
    line each, only for fields you actually need.
  - needed_by must be an ISO date (YYYY-MM-DD) or empty. "end of Q1", "asap"
    and "in a few weeks" are not dates - put needed_by in missing_fields and
    ask.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "requester": {"type": "string"},
        "team": {"type": "string"},
        "site": {"type": "string"},
        "qty": {"type": "integer"},
        "model": {"type": "string"},
        "needed_by": {"type": "string"},
        "justification": {"type": "string"},
        "missing_fields": {"type": "array", "items": {"type": "string"}},
        "clarifying_questions": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
    },
    "required": ["requester", "team", "site", "qty", "model", "needed_by",
                 "justification", "missing_fields", "clarifying_questions", "confidence"],
    "additionalProperties": False,
}

REQUIRED = ["requester", "team", "site", "qty", "model", "needed_by"]


def _stub(email):
    def gen():
        site = next((s for s in config.SITES if s.lower() in email.lower()), "")
        m = re.search(r"\b(\d{1,3})\b", email)
        qty = int(m.group(1)) if m else 0
        missing = [f for f, v in [("site", site), ("qty", qty), ("needed_by", "")] if not v]
        return {"requester": "", "team": "", "site": site, "qty": qty, "model": "",
                "needed_by": "", "justification": email.strip()[:120],
                "missing_fields": missing + ["requester", "team", "model"],
                "clarifying_questions": ["stub: which site?"], "confidence": 0.3}
    return gen


def parse_email(email):
    return llm.structured(SYSTEM, f"Email:\n\n{email}", SCHEMA,
                          effort="low", stub=_stub(email))


def verify_intake(email, payload):
    """Checks the extraction against the email text itself."""
    hard, soft = [], []
    low = email.lower()

    if payload.get("site") and payload["site"] not in config.SITES:
        hard.append({"check": "unknown_site", "detail": f"{payload['site']} is not a site"})
    if payload.get("team") and payload["team"] not in config.TEAMS:
        soft.append({"check": "unknown_team", "detail":
                     f"{payload['team']} is not one of our teams"})
    if payload.get("needed_by"):
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", payload["needed_by"]):
            hard.append({"check": "bad_date", "detail":
                         f"needed_by '{payload['needed_by']}' is not an ISO date"})

    # The core check: a value that is not in the email, and not declared missing.
    for field in REQUIRED:
        val = payload.get(field)
        if not val or field in payload.get("missing_fields", []):
            continue
        token = str(val).lower()
        if field == "needed_by":
            continue  # a date can be stated many ways; checked for format above
        if field == "qty":
            if token not in low and _spelled(token) not in low:
                hard.append({"check": "value_not_in_source", "detail":
                             f"qty={val} does not appear in the email"})
            continue
        if token not in low:
            soft.append({"check": "value_not_in_source", "detail":
                         f"{field}='{val}' does not appear verbatim in the email"})

    for field in REQUIRED:
        if not payload.get(field) and field not in payload.get("missing_fields", []):
            hard.append({"check": "silent_gap", "detail":
                         f"{field} is empty but not listed in missing_fields"})

    verdict = "blocked" if hard else ("flagged" if soft else "clean")
    return {"verdict": verdict, "hard": hard, "soft": soft, "checked_at": now_iso()}


_WORDS = {"1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six",
          "7": "seven", "8": "eight", "9": "nine", "10": "ten", "12": "twelve",
          "20": "twenty", "24": "twenty-four"}


def _spelled(n):
    return _WORDS.get(str(n), str(n))


def intake(conn, email, actor="intake"):
    """Parse an email into a draft request. Draft - not a row in request."""
    payload, model = parse_email(email)
    report = verify_intake(email, payload)
    request_id = "REQ-D" + str(abs(hash(email)) % 10000)
    db.audit(conn, actor, "intake_parsed", "request", request_id,
             after={"model": model, "verdict": report["verdict"],
                    "missing": payload.get("missing_fields")})
    conn.commit()
    return {"request_id": request_id, "model": model, "parsed": payload, "verify": report}
