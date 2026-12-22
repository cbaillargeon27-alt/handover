"""Eval fixtures.

The bad-output catalogue lives in handover/badcases.py because presentation
mode runs the same cases through the verifier live. One copy, two readers.
"""

from handover.badcases import BAD_OUTPUTS, BLURB  # noqa: F401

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
