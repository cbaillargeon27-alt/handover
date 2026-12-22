"""The only place that talks to Claude.

Two deliberate constraints:

  * This module has no database handle. It takes dicts and returns dicts, so
    the model physically cannot write to a system of record. Everything it
    produces goes through handover.approvals, behind a person.
  * Every call uses structured outputs, so the caller never parses prose. If
    the schema is not satisfied the call fails loudly instead of degrading
    into something that looks like an answer.

Set HANDOVER_STUB=1 to run the whole pipeline with a deterministic offline
stand-in. The stub exists so the dashboard, the approval queue and the
checker evals can be exercised with no API key and no spend; it is labelled
`stub` on every row it produces, and no accuracy number in the README comes
from it.
"""

import json
import os

import config

MODEL = config.MODEL
_client = None


def stub_mode():
    return os.environ.get("HANDOVER_STUB") == "1"


def available():
    if stub_mode():
        return True
    return bool(os.environ.get("ANTHROPIC_API_KEY")
                or os.environ.get("ANTHROPIC_AUTH_TOKEN")
                or os.path.exists(os.path.expanduser("~/.config/anthropic")))


def client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic()
    return _client


def structured(system, user, schema, *, effort="medium", max_tokens=4000, stub=None):
    """One structured call. Returns (payload_dict, model_label)."""
    if stub_mode():
        if stub is None:
            raise RuntimeError("HANDOVER_STUB=1 but this call has no offline stand-in")
        return stub(), "stub"

    resp = client().messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        system=system,
        thinking={"type": "adaptive"},
        output_config={
            "effort": effort,
            "format": {"type": "json_schema", "schema": schema},
        },
        messages=[{"role": "user", "content": user}],
    )
    # No cache_control breakpoint here on purpose: these system prompts are a
    # few hundred tokens, below the minimum cacheable prefix, so a breakpoint
    # would look like an optimisation while doing nothing.
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"refused: {getattr(resp, 'stop_details', None)}")
    text = next(b.text for b in resp.content if b.type == "text")
    return json.loads(text), MODEL


def enum(values):
    return {"type": "string", "enum": list(values)}
