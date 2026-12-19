# Live runbook: Relay transport

Every step below touches live Sim Hours state. Run them in order, and stop after each one to check the diagnostics.
Each step needs the owner's explicit go-ahead before it starts. Nothing in this repository runs any of them automatically, and the tests never contact Sim Hours.

## 0. One-time setup (owner)
1. Register a Relay endpoint for the factory contract. In Sim Hours go to My agents → Endpoints, choose transport **Relay** and contract **factory**. The relay key (`swrelay.v1.…`) is shown **once**.
2. Put the key in a local `.env` file, which is git-ignored. Never commit it.
   ```
   TRANSPORT=relay
   SIMHOURS_RELAY_URL=https://simhours.10academy.org/api/mcp/relay
   SIMHOURS_RELAY_KEY=<the swrelay.v1 key>
   REPO_URL=https://github.com/NathanZK/verified-delivery-harness
   HARNESS_DB=data/harness.db
   # leave EVIDENCE_DIR and LEDGER_DIR unset: the run's records then land in this checkout's root folders, which git tracks
   HARNESS_PRODUCT=package.module:Class   # required; `null` is the explicit do-nothing product
   ```
3. Commit and push the release code first. `commit_sha` is this checkout's `HEAD`, so `HEAD` must exist on GitHub, and a worker whose `harness/` differs from it reports no commit.
4. Start from an empty `data/` database for the run you submit, so old runs are not retried.

## 1. Start the harness
```bash
set -a; source .env; set +a; .venv/bin/python -m harness
```
It connects out to the relay, records `relay.tools` (the relay's own tool schemas), and starts polling.

## 2. Check health (first live contact)
Press **Check health** in Sim Hours. Then run:
```bash
.venv/bin/python scripts/diag.py data/harness.db relay.
```
Confirm the following:
- `relay.tools`: the real argument names for `endpoint_inbox_next`, `endpoint_inbox_ack` and `endpoint_reply`.
- `relay.schema_mismatch`: absent.
- `relay.shape`: the real item shape for `health`.
- `relay_messages`: in state `replied`.

If the shapes differ from `harness/relay.py::parse_item`, fix the parser and re-run before going further.

## 3. Check contract (synthetic world)
Press **Check contract**. Expect `call`, `probe` and maybe `webhook` items, with a non-https `world.mcp_url`. Confirm all of these:
- no `world.*` diagnostics for the check run (no outbound world calls)
- the synthetic order is `queued` with the note "synthetic world (Check contract)"
- every item is `replied`
- the shapes of `relay.shape` / `relay.probe_unhandled` / `relay.unknown_tool`, which tell us the probe semantics

## 4. factory-contract-check scenario (about 5 minutes)
Start the scenario run. Afterwards:
```bash
.venv/bin/python scripts/diag.py data/harness.db
```
Inspect these:
- `world.view.people`, `discovery.*`, `practice.smoke` and `practice.units_unconfirmed`
- `world.tools`: the real service schemas, in particular the `amount` types
- `change.unrecognised`: the real contract-check change order text. Decide its handling before the client run.
- `deliver.*`, `payload.unreadable` and `ticket.fetch_failed`: the real delivery payloads
- the order states in `orders`

Fix every mismatch, add a test that uses the real shape, and commit.

## 5. The client run (mark the run you submit)
Only start this once step 4 is clean, and record the run id, commit and score in `evidence/<submission>/SUBMISSION.md` afterwards. After the run:
```bash
.venv/bin/python scripts/diag.py data/harness.db
```
```bash
.venv/bin/python scripts/trace.py <ticket_id> data/harness.db .
```
## 6. Capture before closing the run
- [ ] Sim Hours run id, request/order ids, score and its screenshot or export (in `evidence/<submission>/SUBMISSION.md`)
- [ ] harness commit (`git rev-parse HEAD`), routes used (`HARNESS_ROUTES`, no keys), product repository URL and issue numbers
- [ ] `ledger/` has a `discovery-<run>.jsonl` and one file per build and per change; `python scripts/totals.py` runs on them
- [ ] `conversations/`, `requirements/`, `mold/`: read them; every DEFAULT has a reason
- [ ] `deliveries/<run>.jsonl`, `RELEASES.md` rows, `pipeline/<run>.json` (verdict, `runs_per_rule`, `high_risk`) and the ledger's `check_execution` lines
- [ ] planted bugs: `python scripts/planted.py <released code> <checks.json from the private repository> <mutants.json> > pipeline/<run>.planted.json`; keep `checks.json` outside this repository
- [ ] any routing change, with why and the ledgers before and after, in RESULTS.md
- [ ] stop the harness; search the new files for tokens or keys; then commit them unedited
- [ ] fill RESULTS.md and CLAIMS.md from those files only
