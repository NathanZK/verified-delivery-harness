# verified-delivery-harness

TenX TRP2 Week 2. This repository holds the **Wednesday interim**: a Factory contract v1 front door (MCP over Streamable HTTP) with a hand-written, deterministic Halden Trail refund-desk product behind it. It is **not** Friday's software factory (see "Needed for Friday").

## What is here

| Part | Files | Reusable for Friday? |
|---|---|---|
| Standard Webhooks verification | `harness/webhooks.py` | yes |
| SQLite store (request cache, webhook ids, write-ahead money steps, policy schedule, approvals) | `harness/store.py` | yes |
| World client (token by tool and copy, idempotency keys, 503 retry) | `harness/world.py` | yes |
| Front door + signature middleware + world-webhook route | `harness/frontdoor.py`, `harness/core.py` | yes |
| Evidence writers | `harness/evidence.py` | yes |
| Halden product (policy v1/v2, text reader, workflows) | `harness/halden/` | no, Halden only |

Design rules: money and dates are plain code (`Decimal`, virtual time) and no model is involved; customer text yields booleans only; every world mutation is a write-ahead row keyed by (run, ticket, line, action), so retries, duplicate events and restarts cannot repeat an effect; the policy version is pinned to the ticket by its time against a persisted schedule.

## Run

```bash
uv venv --python 3.12 .venv && . .venv/bin/activate && uv pip install -e ".[dev]"
python -m pytest
export HARNESS_SIGNING_SECRET='whsec_...'        # endpoint registration secret from Sim Hours (never commit)
export PUBLIC_BASE_URL='https://<your-public-host>'
export REPO_URL='https://github.com/NathanZK/verified-delivery-harness'
python -m harness                                # serves on $PORT (default 8000): /mcp, /webhooks/world, /health
```

Evidence is written under `EVIDENCE_DIR` (default `.`): `deliveries/<run>.jsonl`, `RELEASES.md`, `conversations/`, `mold/`. State lives in `data/harness.db` (git-ignored). `python scripts/trace.py <ticket_id>` prints one delivery's full trace.

## Credit

Uses the open-source MCP Python SDK (`mcp`), Starlette, uvicorn and httpx. Everything under `harness/` and `tests/` was written for this assignment; Standard Webhooks signing follows the public specification.

## Needed for Friday (what this harness does not have)

Discovery that drives a generated mold, coding-agent stages with routing and a ledger, independent checks and a release gate, side-by-side versioned deployment with traffic switching, a budget and kill switch, a per-product repository made by the harness, and the sandbox OCI image.

## Known gaps (for CLAIMS.md later)

World tool argument names and payload shapes are assumed (`harness/halden/adapters.py`) until first real traffic. Whether the world honours repeated idempotency keys is unverified; credits and exchanges therefore go to a person when an outcome is uncertain. The idempotency-key probe is not implemented. The `exactly $150` v2 approval rule follows the owner's instruction, not the brief's literal wording.
