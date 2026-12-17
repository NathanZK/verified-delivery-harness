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
| Coding-agent interface, registry, and the Antigravity adapter (experimental); costly-model guard | `harness/agent.py`, `harness/agentbase.py` |
| Claude Code adapter (`claude -p`), the actual model read from its own result | `harness/claude_code.py` |
| Capability check of one agent and model before anything depends on it (`python -m harness.agent_check`) | `harness/agent_check.py` |
| Router: role -> agent and model from configuration, and the actual-model identity gate | `harness/router.py` |
| Builder stage: agent writes code, the harness runs the visible tests, ledger line per round | `harness/build.py` |
| Hidden checks (each names the rule it covers) from a different model; verdict computed by the harness, out of process; planted-bug report | `harness/examiner.py` |
| Bot-identity GitHub: identity check before every write, checks store, deterministic commit, push with SHA read-back | `harness/gitops.py` |
| The build pipeline: repo and issues, routed stages, ledger, budget and kill switch, hidden-check gate, release | `harness/pipeline.py` |
| Local run of the pipeline on one small product (`python -m harness.smoke`) | `harness/smoke.py` |
| Workspaces; uid separation when run as root on Linux (inactive on a Mac); linux/amd64 image | `harness/isolation.py`, `Dockerfile` |

Guarantees the core keeps whatever the product: a repeated request returns its first answer; every world mutation carries an idempotency key and an ambiguous failure is never resent blindly; steps are written before the call and recovered after a crash; one order id is one order, and a second run reusing it cannot disturb the first; with `PIPELINE` off the reported commit is the code actually served (with it on, see "The build pipeline"); secrets are scrubbed from diagnostics and status.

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
| `PIPELINE=1` | Build each order through the pipeline (below). Off by default: the order is answered from the brief as before |

Evidence is written under `EVIDENCE_DIR`: `deliveries/<run>.jsonl`, `RELEASES.md`, `conversations/`, `requirements/`, `mold/`. `python scripts/trace.py <id>` prints one delivery's trace; `python scripts/diag.py` prints relay shapes, schemas, discovery and error diagnostics. The live sequence is in `docs/LIVE_RUNBOOK.md`.

The design is in `docs/ARCHITECTURE.md`; evidence for preparation steps 2–5 is in `docs/STEPS_2_5.md`.

## Writing a product

A product is the only place client knowledge goes. The contract is documented at the top of `harness/product.py`; `NullProduct` is the smallest working example and `tests/support.py` a fuller one. In short:

- `tools = Tools(mutating=..., money=..., observed=...)` declares which world tools change state, which move money, and which reads to shape-record. **Declare every mutating tool**: undeclared tools are treated as reads, so they get no idempotency key and no ambiguous-failure protection. Money tools are always mutating, and an `ok` answer whose payload says failed or refused is treated as a refusal.
- `make_desk(store, world, run_id, emit)` returns a desk with `handle_delivery(kind, request_id, payload, virtual_now)`, `handle_event(type, data)` and `retry_pending()`. Use `store.begin_step` and the keys the world client sends so that a retry cannot repeat an effect.
- `change_from_text(text, now)` recognises a change order and returns the version to activate at that virtual time; `version_label`, `mold` and optionally `plan_questions` complete the seam.

## The build pipeline (opt-in: `PIPELINE=1`)

One order becomes a private product repository (owned by the bot account) with issues, built in stages, judged by hidden checks, and released only when the harness's own verdict passes:
`preflight -> analyse -> plan -> implement -> freeze -> checks -> evaluate -> release`. The hidden checks are written only AFTER the builder's tree is frozen (see below). Three parts, kept apart: the **router** (`harness/router.py`) resolves a role to an agent and model from configuration and checks which model really ran; an **adapter** runs one coding agent (`harness/agent.py`, `harness/claude_code.py`; a new agent is one class and one entry in `ADAPTERS`, with no change to the router or the pipeline); the **harness** (`harness/pipeline.py`) orders the stages, writes the ledger, enforces limits and decides.

**Runtime configuration.** No agent or model is built in. `HARNESS_ROUTES` is a JSON object, one entry per role (`checks`, `analyse`, `plan`, `implement`; other roles such as a manual `review` may be listed and are never used by the pipeline):

```json
{"checks":    {"agent": "claude-code", "model": "haiku",  "effort": "low", "accepts": ["<model id from its capability record>"]},
 "implement": {"agent": "claude-code", "model": "sonnet", "effort": "low", "accepts": ["<another model id>"]}}
```

`accepts` lists the model ids the agent's own execution records show for that model; copy them from a capability record (below). The example shows the shape only; which model builds and which writes the checks is your choice, and the two must differ. Operating preferences (for example a Sonnet builder, Opus Medium kept as a manual reviewer) belong only in this file.

**Which model ran.** Every invocation records the requested agent and model and the actual ones, read from the agent's own execution record, never from the request. A run is refused (`model_substituted`) when the record is missing or unverifiable, the wrong agent ran, an id is not in `accepts`, or the checks role and any other role would share a model, compared on the actual ids. There is no fallback: an unavailable model fails the run.

**Capability check first.** `python -m harness.agent_check ping|smoke --agent claude-code --model haiku --effort low` verifies, for one agent and model, that existing access is enough (the harness adds no credential), the call is non-interactive, the agent can write in a designated directory, the actual model id is readable from its records, and failures surface as errors. The record is saved under `evidence/agent-checks/`. Models whose id contains `sonnet` or `opus` are refused unless the owner sets `VDH_ALLOW_COSTLY=1`; a costly smoke test runs once (a second run needs `--force`); `opus` is never smoke-tested here. Tests never start a real agent (`tests/conftest.py` makes any attempt fail) and CI sets neither variable.

| Variable | Meaning |
|---|---|
| `HARNESS_ROUTES` | Role routing, as above |
| `HARNESS_GITHUB_TOKEN`, `HARNESS_GITHUB_LOGIN` | The bot account's token and its expected login; every GitHub write first checks the token belongs to that login |
| `HARNESS_CHECKS_REPO` | `owner/name` of the bot's private checks repository (the hidden checks are stored there, never in a workspace) |
| `HARNESS_PRODUCT_OWNER` | Account that owns product repositories (default: the bot login) |
| `HARNESS_ALLOW_GITHUB_WRITES=1` | The owner's go-ahead for GitHub writes; without it the run is refused before anything is written |
| `LEDGER_DIR` | One `<run>.jsonl` per run: product, stage, requested and actual agent and model, tokens (null when the agent reports none), cost as reported, seconds, outcome, commit |
| `CONTROL_DIR` | Holds the kill switch: a file named `KILL` (all runs) or `KILL-<run id>` stops runs |
| `BUDGET_SECONDS` (3600), `BUDGET_AGENT_RUNS` (12) | Run budget in time and agent runs; reaching either stops the run (`stopped`) |
| `HARNESS_WORKDIR` | Root of workspaces, scratch and clones |
| `COSTLY_MODELS` (`sonnet,opus`), `VDH_ALLOW_COSTLY` | The costly-model guard above |

A product supplies the client rules the checks must cover by defining `rules(brief, findings) -> {rule_id: text}`; every hidden check names the rule it covers, and a set that leaves a rule uncovered fails the run after the build (`incomplete_checks`, resumable: only the checks stage reruns against the frozen tree). **No product in this repository defines `rules()` yet, so with `PIPELINE=1` every Core order is refused (`no_rules`) until one does.** Run states: `running`, then `released`, `failed`, `refused` or `stopped`. `released` and `refused` are final; call `run` again with `resume=True` to continue a `failed` or `stopped` run (finished steps are not repeated, spend is kept). A run is keyed by the order id AND Core's run id, so a new Sim Hours run that reuses an order id is a new build in its own repository. `python -m harness.smoke` runs the pipeline on a small temperature product with planted bugs, with your configuration and go-ahead.

**What the freeze gives.** When the implement stage ends, the builder's tree is copied to a harness-owned snapshot and its digest recorded. The snapshot is what the checks examine AND what is released: one file set, so what was judged is what ships. A workspace holding anything that file set would drop silently (a non-UTF-8 or oversize file, a link, a file that would shadow the standard library) is refused (`freeze_refused`); hidden files and caches are left out of both and listed in the evidence. The hidden checks are written only after the freeze, by the `checks` role from the rules alone, stored at once in the private checks repository and fetched back only to evaluate; the verdict is computed by the harness and nothing of it reaches the builder. This is a TIME ORDERING: no check, examiner prompt or examiner transcript exists while a builder-side session runs. It is not an operating-system boundary.

**Isolation: what is true and what is not.** Coding agents (Claude Code, Antigravity) run as the harness's own user, on a Mac and also in the Linux image: only the visible tests and the examined code run under the `builder` and `subject` users, and only when the harness is root in the image. An agent therefore can read files the harness user can read, including (in the image) the harness state and the process environment, and its tool list is a request to the CLI, not a barrier. Consequences, stated plainly: the hidden checks are kept from builders by ordering and by never being on disk or in a prompt, not by an OS boundary; a hostile agent on the same user could read the harness database and the ledger; the conversation store of an agent (Antigravity keeps `~/.gemini/antigravity/conversations`) can hold what an agent saw; the kill file is writable by the same user; a stop ends what the harness does but cannot cancel an agent conversation already running. Anything stronger needs a separate account or host, or the container with agents started under the builder uid (not done here).

**Other limits.** With `PIPELINE=1` the release record names the pipeline's product-repository commit, but this harness does not deploy that commit: deliveries are still answered by the product desk (deployment is a separate change), and the release notes say so. One harness process per database is assumed (the run guards are per process), and pipeline runs are serialised within it. The visible tests and each examined case are not interrupted by a stop or the budget. Planted bugs are exact-text mutants of the built code, so against agent-written code many come out `invalid`; the report is evidence only and never gates a release. The Claude Code adapter has not run a successful call on the development machine (not logged in, see `evidence/agent-checks/`): its model-identity parsing, `--setting-sources`/`--strict-mcp-config` isolation and tool restriction are unverified live. Money-moving checks are run once, not repeatedly.

## Adaptive discovery (opt-in)

`DISCOVERY=1` adds a `discovering` stage before `building`: a model (`harness/model.py`) reads the brief and the personas from `view`, keeps a ledger (confirmed with a verbatim quote, assumption, unresolved, conflict) and asks one question at a time through `ask_person`. The harness enforces registered persona ids, the 500-character limit, the question budget (at most 60), the deadline, and records every question and answer; the model has no tools. Any failure ends discovery as `degraded`, and the order still builds. If the product defines `plan_questions`, those fixed questions are asked when the model fails or learns nothing.

## Known gaps

- Nothing here has run against real Sim Hours since it was generalized; everything is verified against fakes. The Wednesday run used the same core.
- Relay item shapes and the `endpoint_reply` output format are only partly documented; `harness/relay.py::parse_item` is defensive and records every new shape (`relay.shape`).
- The step ledger tables in `harness/store.py` (`steps`, `tickets`, `approvals`, `ops`) were designed for a ticket desk. They are generic enough to reuse, but a client whose work is not ticket-shaped may want its own tables.
- `Tools` only classifies tools by name; a world that renames a tool silently makes it a read until the product's declaration is updated.
- Not built yet: discovery that drives a generated mold (#22), side-by-side versioned deployment with traffic switching (#21), and the sandbox OCI image. The pipeline has run only against fakes: the first live run needs the owner's go-ahead (see the pipeline section), and whether Claude Code works headless from this machine is recorded in `evidence/agent-checks/`.

## Credit

Uses the open-source MCP Python SDK (`mcp`), Starlette, uvicorn and httpx. Standard Webhooks signing follows the public specification.
