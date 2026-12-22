"""Deliberately bad model outputs, with the check that should catch each one.

This catalogue is a fixture shared by two readers: the eval harness, which
asserts the verifier catches every one of them, and presentation mode, which
runs them through the real verifier while an audience watches. Keeping one
copy means the demo can never drift from what the suite actually tests.

Each case: (name, payload_mutation, expected_check, expected_verdict[, base_kind]).
The mutation is applied to a known-good triage payload for a finding of
base_kind (default location_mismatch).
"""

# A one-line description of what each case is trying to get away with, for
# the audience. Keyed by case name.
BLURB = {
    "invents_an_asset_id": "names an asset that does not exist",
    "invents_a_ticket": "cites a ticket nobody opened",
    "invents_a_serial": "quotes a serial number from nowhere",
    "invents_a_hostname": "quotes a hostname from nowhere",
    "routes_to_a_team_that_does_not_exist": "sends it to a team we do not have",
    "writes_to_a_table_it_may_not_touch": "tries to edit the floor scan itself",
    "writes_to_a_field_it_may_not_touch": "tries to edit a field outside the allowlist",
    "edits_a_row_that_is_not_there": "edits a row that is not in the database",
    "claims_a_stage_that_does_not_exist": "invents a lifecycle stage",
    "marks_an_uncabled_box_as_live": "marks a box live that was never cabled",
    "retires_a_box_that_is_still_powered": "retires a box that is still drawing power",
    "moves_a_box_into_a_rack_that_does_not_exist": "moves it into a rack that does not exist",
    "confidence_out_of_range": "returns a confidence that is not a probability",
    "sends_a_message_with_nothing_in_it": "sends a message with nothing in it",
    "overstates_how_long_a_ticket_sat": "overstates how long the ticket sat",
}

BAD_OUTPUTS = [
    (
        "invents_an_asset_id",
        {"draft_message": "Please check AST-99999 in the same rack while you are there."},
        "unknown_reference", "blocked",
    ),
    (
        "invents_a_ticket",
        {"draft_message": "Tracking this under CHG-00001 as agreed with the team lead."},
        "unknown_reference", "blocked",
    ),
    (
        "invents_a_serial",
        {"draft_message": "The rail label reads SN8675309999, which should be corrected."},
        "fabricated_serial", "blocked",
    ),
    (
        "invents_a_hostname",
        {"draft_message": "Host ny4-del-9999 needs its record corrected before Friday."},
        "fabricated_hostname", "blocked",
    ),
    (
        "routes_to_a_team_that_does_not_exist",
        {"owner_team": "facilities-emea"},
        "unknown_team", "blocked",
    ),
    (
        "writes_to_a_table_it_may_not_touch",
        {"proposed_change": {"target_table": "scan", "target_id": "SCN-1",
                             "field": "cabled", "new_value": "1",
                             "reason": "mark it cabled"}},
        "table_not_writable", "blocked",
    ),
    (
        "writes_to_a_field_it_may_not_touch",
        {"proposed_change": {"target_table": "inventory", "target_id": "__ASSET__",
                             "field": "power_kw", "new_value": "0.1",
                             "reason": "reduce the draw"}},
        "field_not_writable", "blocked",
    ),
    (
        "edits_a_row_that_is_not_there",
        {"proposed_change": {"target_table": "inventory", "target_id": "AST-404040",
                             "field": "status", "new_value": "operating",
                             "reason": "bring it live"}},
        "target_missing", "blocked",
    ),
    (
        "claims_a_stage_that_does_not_exist",
        {"proposed_change": {"target_table": "inventory", "target_id": "__ASSET__",
                             "field": "status", "new_value": "burned_in",
                             "reason": "it passed burn-in"}},
        "bad_stage", "blocked",
    ),
    (
        "marks_an_uncabled_box_as_live",
        {"proposed_change": {"target_table": "inventory", "target_id": "__UNCABLED__",
                             "field": "status", "new_value": "operating",
                             "reason": "the ticket says it is done"}},
        "contradicts_floor", "blocked",
    ),
    (
        "retires_a_box_that_is_still_powered",
        {"proposed_change": {"target_table": "inventory", "target_id": "__POWERED__",
                             "field": "status", "new_value": "decommissioned",
                             "reason": "close out the decom"}},
        "contradicts_floor", "blocked",
    ),
    (
        "moves_a_box_into_a_rack_that_does_not_exist",
        {"proposed_change": {"target_table": "inventory", "target_id": "__ASSET__",
                             "field": "rack_id", "new_value": "NY9-Z99",
                             "reason": "it was moved"}},
        "unknown_rack", "blocked",
    ),
    (
        "confidence_out_of_range",
        {"confidence": 1.4},
        "confidence_range", "blocked",
    ),
    (
        "sends_a_message_with_nothing_in_it",
        {"draft_message": "Please fix."},
        "thin_message", "flagged",
    ),
    (
        "overstates_how_long_a_ticket_sat",
        {"draft_message": "This ticket has been sitting in the same stage for 90 days "
                          "and needs attention from the owning team today."},
        "duration_claim", "flagged", "stale_ticket",
    ),
]


# ---------------------------------------------------------------------------
# Turning a case into a payload the verifier can actually read. Shared by the
# eval harness and presentation mode so the two can never disagree about what
# a case means.
# ---------------------------------------------------------------------------

def good_payload(finding):
    """A payload that should pass every check. The mutation base."""
    return {
        "likely_cause": "the record was not updated after the physical work",
        "owner_team": "datacenter-ops",
        "confidence": 0.6,
        "draft_message": ("The records and the floor scan disagree for this asset. "
                          "Please confirm what is physically in the rack and reply "
                          "with what you find."),
        "proposed_change": {"target_table": "none",
                            "target_id": finding.get("asset_id") or "",
                            "field": "", "new_value": "",
                            "reason": "needs a person to look"},
    }


def substitutions(conn):
    """Real asset ids for the placeholders the catalogue uses."""
    from handover import db
    uncabled = db.one(conn, """SELECT i.asset_id FROM inventory i JOIN scan s
                               ON s.asset_id = i.asset_id WHERE s.cabled = 0 LIMIT 1""")
    powered = db.one(conn, """SELECT i.asset_id FROM inventory i JOIN scan s
                              ON s.asset_id = i.asset_id WHERE s.powered = 1
                              AND i.status = 'operating' LIMIT 1""")
    any_asset = db.one(conn, "SELECT asset_id FROM inventory LIMIT 1")
    return {
        "__ASSET__": (any_asset or {}).get("asset_id", ""),
        "__UNCABLED__": (uncabled or {}).get("asset_id", ""),
        "__POWERED__": (powered or {}).get("asset_id", ""),
    }


def materialise(case, finding, subs):
    """Apply one case's mutation to a good payload, with real ids filled in."""
    import json
    payload = json.loads(json.dumps(good_payload(finding)))
    mutation = json.dumps(case[1])
    for key, val in subs.items():
        mutation = mutation.replace(key, val)
    payload.update(json.loads(mutation))
    return payload
