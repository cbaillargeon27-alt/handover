"""Deliberately bad model outputs, with the check that should catch each one.

These exist to test the verifier, not the model. The verifier is the thing
standing between a confident wrong answer and a write to the asset database,
so it needs its own regression set - one that runs offline, in milliseconds,
with no API key.
"""

# Each case: (name, payload_mutation, expected_check, expected_verdict[, base_kind])
# The mutation is applied to a known-good triage payload for a finding of
# base_kind (default location_mismatch). Some checks only make sense against a
# particular kind of evidence - a duration claim needs a finding that actually
# carries a duration.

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

# The messy intake emails. The point of each is the gap, not the extraction.
INTAKE_EMAILS = [
    {
        "name": "vague_everything",
        "email": "Hey - we need a few more boxes for the quant team in NY4 at some point "
                 "before the end of Q1. Same spec as last time. Thanks, Dan",
        "expect_missing": ["qty", "needed_by", "model"],
        "note": "no quantity, no date, 'same spec as last time' is not a model",
    },
    {
        "name": "site_only_implied",
        "email": "Can we get 4 of the R660s stood up for the new market-data feed? "
                 "Needed by 2027-02-14. - priya.raman",
        "expect_missing": ["site"],
        "note": "quantity, model and date are all stated; the site is not",
    },
    {
        "name": "urgency_is_not_a_date",
        "email": "URGENT: need 12 hosts in LD4 ASAP for the onboarding, this is blocking "
                 "the desk. Dell R760 if possible. - ken.tanaka",
        "expect_missing": ["needed_by"],
        "note": "'ASAP' must not become a date",
    },
    {
        "name": "range_not_a_number",
        "email": "Looking at somewhere between 8 and 20 servers in CH2 for Q2 depending on "
                 "what the model needs. Supermicro 2125HS. - sofia.costa",
        "expect_missing": ["qty", "needed_by"],
        "note": "a range is not a quantity",
    },
]
