# Deliveries

The harness writes `<Sim Hours run>.jsonl` here: one line per answer, with request id, product id, version, status, `disposition` (served, rejected, repeat, timeout), seconds and wall time. `unassigned.jsonl` holds answers that belonged to no known run.

**Historical:** `01a27fbb-d6f7-73c6-84a5-ebc392364ec0.jsonl` (Wednesday, 47 deliveries) is copied byte for byte from `origin/wednesday/halden-submission-83` (commit 877a344), path `evidence/wednesday-submission/`. It predates the `run`, `product_id`, `disposition` and `seconds` fields, and repeats were not recorded then.
