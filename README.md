# verified-delivery-harness

TenX TRP2 Week 2. This repository holds the **Wednesday interim**: a Factory contract v1 front door served over the Sim Hours **Relay** (the harness connects out; HTTPS is kept as an alternative) with a purpose-built, rule-based Halden Trail refund-desk product (fixed code, not generated per order) behind it. It is **not** Friday's software factory (see "Needed for Friday").

## What is here

| Part | Files | Reusable for Friday? |
|---|---|---|
| Standard Webhooks verification | `harness/webhooks.py` | yes |
| SQLite store (request cache, webhook ids, write-ahead money steps, policy schedule, approvals) | `harness/store.py` | yes |
| World client (token by tool and copy, idempotency keys, 503 retry) | `harness/world.py` | yes |
| Relay transport (durable inbox: persist, ack, handle, persist, reply; restart recovery) | `harness/relay.py` | yes |
| Front door (HTTPS alternative) + signature middleware + world-webhook route | `harness/frontdoor.py`, `harness/core.py` | yes |
| Evidence writers | `harness/evidence.py` | yes |
| Halden product (policy v1/v2, text reader, workflows) | `harness/halden/` | no, Halden only |

Design rules: money and dates are plain code (`Decimal`, virtual time) and no model is involved; customer text yields booleans only; world amounts are integer cents converted only in `harness/halden/adapters.py`; every world mutation is a write-ahead row keyed by (run, ticket, line, action), and money, replacement and exchange operations are also claimed per (order, line) so a second ticket for the same item goes to a person; retries, duplicate events and restarts cannot repeat an effect; the policy version is pinned to the ticket by its time against a persisted schedule.

## Run

```bash
uv venv --python 3.12 .venv && . .venv/bin/activate && uv pip install -e ".[dev]"
python -m pytest
export TRANSPORT=relay                                         # default: the harness connects OUT to Sim Hours, no inbound port
export SIMHOURS_RELAY_URL='https://<sim-hours-host>/api/mcp/relay'
export SIMHOURS_RELAY_KEY='swrelay.v1....'                    # relay key from Sim Hours (never commit)
export REPO_URL='https://github.com/NathanZK/verified-delivery-harness'
python -m harness                                              # polls the relay inbox, acks, handles, replies
```

Optional: `RELAY_POLLERS` (1..4, default 2), `RELAY_WAIT_S` (0..25, default 20). Relay messages are stored in `relay_messages` (SQLite) before they are acked, and replies are retried until delivered. Item shapes are parsed defensively; the first time each shape is seen it is recorded in the `diagnostics` table as `relay.shape` (secrets redacted).

The previous inbound transport is still available: `TRANSPORT=https` with `HARNESS_SIGNING_SECRET`, `PUBLIC_BASE_URL`, and `python -m harness` serves on `$PORT` (default 8000): `/mcp`, `/webhooks/world`, `/health`.

Evidence is written under `EVIDENCE_DIR` (default `.`): `deliveries/<run>.jsonl`, `RELEASES.md`, `conversations/`, `mold/`. State lives in `data/harness.db` (git-ignored). `python scripts/trace.py <ticket_id>` prints one delivery's full trace; `python scripts/diag.py` prints relay shapes, schemas, discovery, practice and error diagnostics. The controlled live sequence is in `docs/LIVE_RUNBOOK.md`.

## Adaptive discovery (opt-in, issue #7)

`DISCOVERY=1` adds a `discovering` stage before `building`: a Gemini Flash model (`harness/model.py`, provider-neutral `Model.generate`) reads the brief and the personas from `view`, keeps a ledger (confirmed with a verbatim quote, assumption, unresolved, conflict), and asks one question at a time through `ask_person` (`harness/discovery.py`). The harness enforces registered persona ids, the 500-character limit, the question budget (`DISCOVERY_MAX_QUESTIONS`, at most 60), the deadline, and records every question and answer; the model has no tools and cannot touch code. Any model or world failure ends discovery as `degraded` and the order still builds from the brief. Output: `conversations/<order>.md` and a section of the mold. Findings do not change any Halden rule.

## Credit

Uses the open-source MCP Python SDK (`mcp`), Starlette, uvicorn and httpx. Everything under `harness/` and `tests/` was written for this assignment; Standard Webhooks signing follows the public specification.

## Needed for Friday (what this harness does not have)

Discovery that drives a generated mold, coding-agent stages with routing and a ledger, independent checks and a release gate, side-by-side versioned deployment with traffic switching, a budget and kill switch, a per-product repository made by the harness, and the sandbox OCI image.

## Known gaps (for CLAIMS.md later)

- Nothing here has run against real Sim Hours yet: no Check health, Check contract, factory-contract-check or Halden run. Everything is verified against fakes only.
- Relay item shapes (`call`, `health`, `webhook`, `probe`) and the `endpoint_reply` output format are not documented to us; `harness/relay.py::parse_item` is defensive and records every new shape (`relay.shape`). Probe semantics are a guess: only describe/order_status probes are answered, others get an error reply.
- World tool argument names and payload shapes beyond the contract guide are assumed (`harness/halden/adapters.py`). The build phase compares our arguments with the world's own tool schemas and fails the order (`SCHEMA MISMATCH`) before the shift if they differ; `ALLOW_SCHEMA_MISMATCH=1` overrides.
- Same-key resends of credits, exchanges, replacements and labels rely on the contract's statement that every mutating call takes an `idempotency_key`; a world that ignored keys could repeat such an effect. Refunds are additionally confirmed by read-back.
- The v2 approval boundary is strictly above $150 unless finance confirms (in discovery or the change question) that exactly $150 needs approval; the finding and its source are stored.
- An unrecognised change order (for example the contract-check one) is recorded and left `building`; it is never reported live. Its real text must be inspected before deciding.
- The practice smoke uses only ids that real responses expose; when none are exposed, ticket and order reads on the practice copy are recorded as not exercised.
- Discovery findings drive only the approval boundary; other constants come from the brief and are reconciled (not changed) against the policy pages.
- Defaults not in the brief are listed in the generated mold, including: a gift recipient who states no condition is treated as unused.
- `served_by_version` reports the version pinned to the ticket, not the live release.
- Order ids are assumed unique across runs.
