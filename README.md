# verified-delivery-harness

A general-purpose harness for delivering a product to a client through Sim Hours: the Factory contract v1 front door (served over the Sim Hours **Relay**, or HTTPS), a durable and idempotent world client, a lifecycle that survives retries and restarts, optional model-driven discovery, and evidence for every release and delivery. It carries **no client rules**: those live in a *product* that you plug in (see "Writing a product").

The Wednesday submission, a rule-based Halden Trail refund desk (best run 83), is preserved unchanged at commit `a9ec045` on the branch `wednesday/halden-submission-83`, together with its evidence under `evidence/wednesday-submission/` on that branch. Nothing in this repository depends on it.

## What is here

| Part | Files |
|---|---|
| Standard Webhooks signing and verification | `harness/webhooks.py` |
| SQLite store: request cache, webhook ids, write-ahead steps, version schedule, approvals, diagnostics | `harness/store.py` |
| World client: token by tool and copy, idempotency keys, bounded 503 retry, action-wrapper handling | `harness/world.py` |
| Relay transport: durable inbox (persist, ack, handle, persist, reply), restart recovery | `harness/relay.py` |
| Front door (HTTPS) with signature middleware and the world-webhook route | `harness/frontdoor.py` |
| Core lifecycle: orders, change orders, delivery routing, event processing, run isolation | `harness/core.py` |
| The product seam and a neutral default product | `harness/product.py` |
| Adaptive discovery (opt-in) and the provider-neutral model interface | `harness/discovery.py`, `harness/model.py` |
| Virtual time, configuration, evidence, release and served-commit checks | `harness/vtime.py`, `harness/config.py`, `harness/evidence.py`, `harness/release.py`, `harness/shape.py` |
| Coding-agent interface and the Antigravity adapter (the agent brings its own model access) | `harness/agent.py` |
| Builder stage: agent writes code, the harness runs the visible tests, ledger line per round | `harness/build.py` |
| Hidden checks written by a different model; verdict computed by the harness, out of process | `harness/examiner.py` |
| Bot-identity GitHub: identity check before every write, checks store, commit, push with SHA read-back | `harness/gitops.py` |
| End-to-end self-check: checks, build, verdict, release (`python -m harness.smoke`) | `harness/smoke.py` |
| Workspaces; uid separation when run as root on Linux (inactive on a Mac); linux/amd64 image | `harness/isolation.py`, `Dockerfile` |

Guarantees the core keeps whatever the product: a repeated request returns its first answer; every world mutation carries an idempotency key and an ambiguous failure is never resent blindly; steps are written before the call and recovered after a crash; one order id is one order, and a second run reusing it cannot disturb the first; the reported commit is the code actually served; secrets are scrubbed from diagnostics and status.

## Run

```bash
uv venv --python 3.12 .venv && . .venv/bin/activate && uv pip install -e ".[dev]"
python -m pytest
cp .env.example .env                                          # then fill in the values (never commit it)
set -a; source .env; set +a
python -m harness
```

`python -m harness` starts with the neutral `NullProduct`: it goes live and acknowledges every delivery without acting on it. To serve a client product, set `HARNESS_PRODUCT=package.module:Class`.

| Variable | Meaning |
|---|---|
| `TRANSPORT` | `relay` (default: the harness connects out to Sim Hours, no inbound port) or `https` |
| `SIMHOURS_RELAY_URL`, `SIMHOURS_RELAY_KEY` | Relay transport. The key is secret and read from the environment only |
| `HARNESS_SIGNING_SECRET`, `PUBLIC_BASE_URL`, `PORT` | HTTPS transport: serves `/mcp`, `/webhooks/world`, `/health` |
| `HARNESS_PRODUCT` | `package.module:Class` of the product (default `harness.product:NullProduct`) |
| `HARNESS_NAME`, `REPO_URL`, `REPO_DIR` | Name reported by `describe`, and the repository whose `HEAD` is reported as `commit_sha` |
| `SCENARIO_TZ` | IANA zone for `vtime.local_date` (default `UTC`); date rules should use local dates |
| `HARNESS_DB`, `EVIDENCE_DIR` | State database (default `data/harness.db`) and evidence folder (default `.`) |
| `DISCOVERY=1`, `GEMINI_API_KEY`, `DISCOVERY_MODEL`, `DISCOVERY_MAX_QUESTIONS`, `DISCOVERY_DEADLINE_S` | Opt-in discovery before building |
| `RELAY_POLLERS`, `RELAY_WAIT_S`, `BUILD_DEADLINE_S`, `BUILD_REFUSAL_RETRIES`, `ALLOW_DIRTY` | Tuning; `ALLOW_DIRTY=1` is never for a real run |

Evidence is written under `EVIDENCE_DIR`: `deliveries/<run>.jsonl`, `RELEASES.md`, `conversations/`, `requirements/`, `mold/`. `python scripts/trace.py <id>` prints one delivery's trace; `python scripts/diag.py` prints relay shapes, schemas, discovery and error diagnostics. The live sequence is in `docs/LIVE_RUNBOOK.md`.

The design is in `docs/ARCHITECTURE.md`; evidence for preparation steps 2–5 is in `docs/STEPS_2_5.md`.

## Writing a product

A product is the only place client knowledge goes. The contract is documented at the top of `harness/product.py`; `NullProduct` is the smallest working example and `tests/support.py` a fuller one. In short:

- `tools = Tools(mutating=..., money=..., observed=...)` declares which world tools change state, which move money, and which reads to shape-record. **Declare every mutating tool**: undeclared tools are treated as reads, so they get no idempotency key and no ambiguous-failure protection. Money tools are always mutating, and an `ok` answer whose payload says failed or refused is treated as a refusal.
- `make_desk(store, world, run_id, emit)` returns a desk with `handle_delivery(kind, request_id, payload, virtual_now)`, `handle_event(type, data)` and `retry_pending()`. Use `store.begin_step` and the keys the world client sends so that a retry cannot repeat an effect.
- `change_from_text(text, now)` recognises a change order and returns the version to activate at that virtual time; `version_label`, `mold` and optionally `plan_questions` complete the seam.

## Adaptive discovery (opt-in)

`DISCOVERY=1` adds a `discovering` stage before `building`: a model (`harness/model.py`) reads the brief and the personas from `view`, keeps a ledger (confirmed with a verbatim quote, assumption, unresolved, conflict) and asks one question at a time through `ask_person`. The harness enforces registered persona ids, the 500-character limit, the question budget (at most 60), the deadline, and records every question and answer; the model has no tools. Any failure ends discovery as `degraded`, and the order still builds. If the product defines `plan_questions`, those fixed questions are asked when the model fails or learns nothing.

## Known gaps

- Nothing here has run against real Sim Hours since it was generalized; everything is verified against fakes. The Wednesday run used the same core.
- Relay item shapes and the `endpoint_reply` output format are only partly documented; `harness/relay.py::parse_item` is defensive and records every new shape (`relay.shape`).
- The step ledger tables in `harness/store.py` (`steps`, `tickets`, `approvals`, `ops`) were designed for a ticket desk. They are generic enough to reuse, but a client whose work is not ticket-shaped may want its own tables.
- `Tools` only classifies tools by name; a world that renames a tool silently makes it a read until the product's declaration is updated.
- Not built yet (Friday): discovery that drives a generated mold, coding-agent stages with routing and a ledger, independent checks and a release gate, side-by-side versioned deployment with traffic switching, a budget and kill switch, a per-product repository made by the harness, and the sandbox OCI image.

## Credit

Uses the open-source MCP Python SDK (`mcp`), Starlette, uvicorn and httpx. Standard Webhooks signing follows the public specification.
