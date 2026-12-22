# The server lifecycle, as this tool models it

A server is a record in three places at once, and the three fall out of step
quietly. This document is the map the checker is built from: the stages, who
owns each one, how long each should take, and - the part that matters - where
the three sources are allowed to disagree and where they are not.

## The three systems of record

| Source | Stands in for | What it is authoritative about |
|---|---|---|
| `inventory` | an asset database (NetBox and similar) | what the organisation *believes* it owns and where |
| `ticket` | a workflow tool (ServiceNow and similar) | what *work* has been declared done |
| `scan` | a technician's floor walk | what is physically in the rack right now |

The scan is the tiebreaker. Records get corrected to match the floor, not the
other way around. The one exception is a scan old enough to be stale itself -
which this tool currently cannot detect, and which is listed as a known blind
spot below.

## The stages

```mermaid
flowchart LR
  A[requested] --> B[approved] --> C[ordered] --> D[received]
  D --> E[racked] --> F[cabled] --> G[provisioned] --> H[validated]
  H --> I[handover] --> J[operating]
  J --> K[decom_requested] --> L[decommissioned]

  subgraph procurement
    A; B; C
  end
  subgraph datacenter-ops
    D; E
  end
  subgraph network
    F
  end
  subgraph linux-eng
    G; H
  end
  subgraph app-owner
    I
  end
```

| Stage | Owner | SLA (business days) | Physical expectation |
|---|---|---|---|
| requested | procurement | 3 | - |
| approved | procurement | 5 | - |
| ordered | procurement | 30 | - |
| received | datacenter-ops | 3 | on site |
| racked | datacenter-ops | 5 | **in a rack, scannable** |
| cabled | network | 3 | **cabled** |
| provisioned | linux-eng | 5 | **powered** |
| validated | linux-eng | 3 | powered |
| handover | app-owner | 2 | powered |
| operating | app-owner | - | powered |
| decom_requested | datacenter-ops | 10 | powered |
| decommissioned | datacenter-ops | - | **not powered** |

The bold rows are the ones the checker can test against reality. Everything
before `racked` exists only on paper, so a disagreement there can only be
record-against-record.

## Where the sources are allowed to disagree

Two kinds of divergence are normal and are **not** findings:

- A scan is a few hours behind a record. The scan has its own timestamp; the
  checker compares state, not freshness.
- A ticket is ahead of inventory *within the same stage transition*. Someone
  closes the cabling task before the asset database is updated. This only
  becomes a finding when the two land on different stages.

Everything else is a finding. The fourteen checks:

| Check | What it compares | Severity |
|---|---|---|
| `status_mismatch` | inventory stage vs ticket stage | high |
| `missing_ticket` | an in-flight asset with no ticket | medium |
| `serial_mismatch` | inventory serial vs scanned serial | high |
| `location_mismatch` | inventory rack/RU vs scanned rack/RU | medium |
| `not_cabled` | ticket past `cabled` vs a scan showing no cabling | medium |
| `ghost_asset` | racked on paper, never seen on the floor | medium |
| `orphan_asset` | seen on the floor, in no asset database | high |
| `zombie_decom` | decommissioned on paper, still drawing power | high |
| `stale_ticket` | days in stage vs that stage's SLA | low |
| `stage_regression` | stage history moving backwards | medium |
| `stage_skip` | a stage that was never recorded | low |
| `double_booked_ru` | two assets recorded in one rack unit | high |
| `request_undelivered` | a request past its date with hosts still missing | medium |
| `power_overcommit` | recorded rack draw vs the rack's budget | high |

## Known blind spots

These are real failure modes the checker **cannot** see, because nothing in the
model expresses them. They are planted in the synthetic world on purpose so
that every eval run reports them as missed, rather than the suite quietly
scoring full marks on the only defects it was built to find.

| Blind spot | Why the checker misses it | What it would take |
|---|---|---|
| stale scan | the floor walk is months old; the checker treats it as current | a freshness threshold per rack, and a scan-coverage report |
| duplicate serial | two assets share a serial in *both* inventory and the scan, so no per-asset comparison sees it | a fleet-wide uniqueness check |
| wrong owner team | the asset is owned by a different team than the one that requested it | joining inventory ownership to the request |
| hostname convention | the hostname does not follow the site naming scheme | a per-site naming rule |

Each is the next check to write.

## What a person still has to do

The tool does not touch a system of record on its own. It compares, it
explains, it drafts, and it stops. A person reads the proposal, sees the
before-and-after, and approves or rejects it - and that decision is what moves
the record, with their name on it.
