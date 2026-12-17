# Wednesday submission: Halden Trail

| Field | Value |
|---|---|
| Submitted implementation | `a9ec04585c4b36efc07fe0a4ca2bd3a6995e6433` (`a9ec045`) |
| Submitted Sim Hours run | `01a27fbb-d6f7-73c6-84a5-ebc392364ec0` |
| Score | 83 (best run) |
| Preservation branch | `wednesday/halden-submission-83` |

The run id and score are as reported by the submitter; the score is not recorded in these files.

## What this commit is

This commit only archives evidence from the submitted run, plus this note. It does not modify the submitted
implementation, tests or configuration. The parent commit is `a9ec045`, and everything outside
`evidence/wednesday-submission/` is byte-identical to it.

## Contents

The files are copied unchanged from the worker checkout at `a9ec045`. The harness wrote them under its
default `EVIDENCE_DIR` (`.`); only their location changed. `SHA256SUMS` lists the hash of every archived file.

- `RELEASES.md`: release ledger. Three rows, all at `a9ec045`. Run `01a27fae-…` was the contract check
  (1.0.0). Run `01a27fbb-…` is the Halden run (1.0.0, then the 1.1.0 change order on the same commit).
- `deliveries/`: per-run delivery logs. `01a27fbb-…jsonl` is the submitted run (47 deliveries).
- `conversations/`, `requirements/`, `mold/`: discovery interview output for the order(s).

Earlier runs on older commits (`2d82c9f`, `6c6a1c7`) are deliberately not included.
