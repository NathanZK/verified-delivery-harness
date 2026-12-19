# Releases

Each release of each product: product, version, commit, time, Sim Hours run and ledger. The harness appends rows to the last table itself
(`harness/evidence.py`, under `EVIDENCE_DIR`, default `.`); rows there are never written by hand. A release with no ledger says why in that column.

## Historical: Wednesday, Halden (copied, not appended by this version)

Rows copied from `evidence/wednesday-submission/RELEASES.md` (the product and ledger columns, and the notes in brackets, are added here) on branch `origin/wednesday/halden-submission-83` (commit 877a344). The commit is the harness
repository's own: the product was hand-written inside it, with no harness-created product repository, pipeline, gate or ledger.

| Product | Version | Commit | Time (UTC) | Sim Hours run | Ledger | Note |
|---|---|---|---|---|---|---|
| halden | 1.0.0 | a9ec04585c4b36efc07fe0a4ca2bd3a6995e6433 | 2026-12-16T16:28:33Z | 01a27fae-46c3-7553-8fbe-b8c0732c1f10 | none | first release (contract check run) |
| halden | 1.0.0 | a9ec04585c4b36efc07fe0a4ca2bd3a6995e6433 | 2026-12-16T16:52:50Z | 01a27fbb-d6f7-73c6-84a5-ebc392364ec0 | none | first release (submitted run) |
| halden | 1.1.0 | a9ec04585c4b36efc07fe0a4ca2bd3a6995e6433 | 2026-12-16T16:56:57Z | 01a27fbb-d6f7-73c6-84a5-ebc392364ec0 | none | change order: same commit, v2 activated by policy schedule, no rebuild |

## Local stand-in runs (not Sim Hours, not product releases to a client)

| What | Commit | Where it exists | Evidence |
|---|---|---|---|
| `api`-agent run `run-20261218T163051Z-3823fa`; the client check on it then failed | 8e86454e38c823b12127b2e71885d81b9f9054e2 | `verified-delivery-bot-dev/vdh-credit-order-5ba480-65352ed6`, issue 4 | `evidence/e2e-api/` |
| Smoke run `smoke-20261217T134154Z-d22f08` | d39ce579d1cfcd869bd98d66c55fc9d1fbe73feb | a local bare repository on the development machine | `evidence/e2e/smoke.json` |

## Releases (appended by the harness)

| Product | Version | Commit | Time (UTC) | Sim Hours run | Ledger | Note |
|---|---|---|---|---|---|---|
| larkspur-order-1 | 1.0.0 | 332b5f3e33bf70ac35ee5cef111fc46992c22b04 | 2026-12-19T17:37:26Z | 01a28f59-f637-7671-940f-fefc06539e80 | ledger/run-20261219T173049Z-b54ca7.jsonl | LEARNING RELEASE: the builder's own checks FAILED and the examiner verdict was FAILED (10 of 10 hidden checks failed); LEARNING RELEASE: deployment FAILED, the released code is not running |
| larkspur-order-1 | 1.0.0 | 70633fdf63b29a4ccb4da389111052412cb02141 | 2026-12-19T18:43:30Z | 01a28f8f-77b6-7191-8e48-45580501af6c | ledger/run-20261219T183453Z-ab75a5.jsonl | LEARNING RELEASE: the examiner verdict was FAILED (1 of 10 hidden checks failed); defects: implement_agent_error |
| larkspur-order-1 | 2.0.0 | 6a4f7461b2a5d3c6efda8b2cb59f11a7fe1cdbc4 | 2026-12-19T19:10:54Z | 01a28f8f-77b6-7191-8e48-45580501af6c | ledger/run-20261219T190209Z-8cea7b.jsonl | change order: rebuilt from the mold, started beside the previous version, traffic switched after its health check |
