"""Tunables for the Handover demo. Everything here is synthetic."""

DB_PATH = "handover.db"

MODEL = "claude-opus-5"

# Lifecycle stages, in order. Index position is used for regression/skip checks.
STAGES = [
    "requested",
    "approved",
    "ordered",
    "received",
    "racked",
    "cabled",
    "provisioned",
    "validated",
    "handover",
    "operating",
    "decom_requested",
    "decommissioned",
]

# How long a ticket may sit in a stage before it is "stale" (business days).
STAGE_SLA_DAYS = {
    "requested": 3,
    "approved": 5,
    "ordered": 30,
    "received": 3,
    "racked": 5,
    "cabled": 3,
    "provisioned": 5,
    "validated": 3,
    "handover": 2,
    "operating": 9999,
    "decom_requested": 10,
    "decommissioned": 9999,
}

# Stages at which the box is expected to be physically present and cabled.
PHYSICALLY_PRESENT_FROM = "racked"
CABLED_FROM = "cabled"
LIVE_FROM = "provisioned"

TEAMS = [
    "datacenter-ops",
    "network",
    "linux-eng",
    "procurement",
    "capacity-planning",
    "app-owner",
]

SITES = ["NY4", "NY5", "LD4", "CH2", "TY3"]

# Minutes of human work a finding costs when a person has to find and chase it
# by hand. Used only for the impact estimate, and shown as an assumption.
MANUAL_MINUTES = {
    "serial_mismatch": 45,
    "location_mismatch": 30,
    "status_mismatch": 25,
    "not_cabled": 20,
    "ghost_asset": 60,
    "orphan_asset": 50,
    "zombie_decom": 40,
    "stale_ticket": 15,
    "stage_regression": 20,
    "stage_skip": 20,
    "double_booked_ru": 35,
    "missing_ticket": 25,
    "request_undelivered": 30,
    "power_overcommit": 45,
}

SEVERITY = {
    "zombie_decom": "high",
    "serial_mismatch": "high",
    "orphan_asset": "high",
    "status_mismatch": "high",
    "power_overcommit": "high",
    "double_booked_ru": "high",
    "ghost_asset": "medium",
    "location_mismatch": "medium",
    "not_cabled": "medium",
    "request_undelivered": "medium",
    "missing_ticket": "medium",
    "stage_regression": "medium",
    "stage_skip": "low",
    "stale_ticket": "low",
}
