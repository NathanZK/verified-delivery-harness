# verified-delivery-harness

TenX TRP2 Week 2. This repository holds the **Wednesday interim**: a Factory contract v1 front door (MCP over Streamable HTTP) with a purpose-built, rule-based Halden Trail refund-desk product (fixed code, not generated per order) behind it. It is **not** Friday's software factory (see "Needed for Friday").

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

- World tool argument names and payload shapes are assumed (`harness/halden/adapters.py`). The build phase compares our arguments with the world's own tool schemas and fails the order loudly (`SCHEMA MISMATCH`) before the shift if they differ; set `ALLOW_SCHEMA_MISMATCH=1` to override.
- Whether the world honours repeated idempotency keys is unverified, and the key probe is not implemented. A credit or exchange whose outcome is uncertain goes to a person; refunds are confirmed by read-back against the amount refunded before the call.
- The idempotency result row is written after the world call, not inside one transaction with it (a world call cannot be inside a SQLite transaction); a crash in between is handled by recovery, not by atomicity.
- The v2 rule "exactly $150 requires approval" follows the owner's instruction, not the brief's literal wording; the change order also asks finance the question and logs the answer without changing the rule.
- Defaults not in the brief are listed in `mold/halden.md` (POL-8 in the local issue notes), including: a gift recipient who states no condition is treated as unused.
- A lost response from `mark_build_complete` or `report_change_live` followed by an error answer on the retry is treated as failure (the world's own `repeat` semantics for `mark_build_complete` should make this rare); the order is then marked failed honestly.
- Refund read-back assumes the world updates the line's refunded amount immediately; if it only updates on settlement, recovery could resend a refund when the world ignores keys. Check this on the first real traffic.
- Order ids are assumed unique across runs.
- `submit_order` is not atomic across its store writes; a crash between them is repaired by resuming in-progress orders at startup.
- Discovery answers are logged and pasted into the mold; they do not yet configure the policy (constants are hard-coded from the brief). The practice copy is checked only for tool schemas and reset, not exercised end to end. Both are Friday work.
- Cross-ticket duplicates: a second ticket for the same order line is treated as a new request; policy caps (R6) still bound total refunds, but the harness does not link tickets to each other.
- Not verified against the world: whether free return labels (`payments_label`) are scored for ordinary returns, where store credit lands for gift returns (no recipient field is sent), and the R6 label-fee interaction when a line was partly refunded before.
- `served_by_version` reports the version pinned to the ticket, not the live release.
