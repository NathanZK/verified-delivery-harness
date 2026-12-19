# verified-delivery-harness

> **Authoritative specification:** [TECHNICAL_SPEC.md](TECHNICAL_SPEC.md) (intended system), [CLAIMS.md](CLAIMS.md) (what is shown, with files), [DESIGN.md](DESIGN.md). This README is how to run it; `docs/ARCHITECTURE.md` is a historical record and yields to the specification.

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
| The product seam: contract, validation, rules digest; the explicit do-nothing product | `harness/product.py` |
| Credential boundary: agent environment, token-file rules | `harness/credentials.py` |
| Released versions run as processes: health, live record, drain, side-by-side switch | `harness/deploy.py`, `harness/apphost.py` |
| Two unrelated demonstration products (fixtures, never defaults) | `examples/` |
| Adaptive discovery (opt-in) and the provider-neutral model interface | `harness/discovery.py`, `harness/model.py` |
| Virtual time, configuration, evidence, release and served-commit checks | `harness/vtime.py`, `harness/config.py`, `harness/evidence.py`, `harness/release.py`, `harness/shape.py` |
| Coding-agent interface, registry, and the Antigravity adapter (experimental); costly-model guard | `harness/agent.py`, `harness/agentbase.py` |
| Claude Code adapter (`claude -p`), the actual model read from its own result | `harness/claude_code.py` |
| Capability check of one agent and model before anything depends on it (`python -m harness.agent_check`) | `harness/agent_check.py` |
| Router: role -> agent and model from configuration, and the actual-model identity gate | `harness/router.py` |
| Builder stage: agent writes code, the harness imports the code and then runs the visible tests, ledger line per round (with the failing output) | `harness/build.py` |
| Hidden checks (each names the rule it covers) from a different model; verdict computed by the harness, out of process; planted-bug report | `harness/examiner.py` |
| Bot-identity GitHub: identity check before every write, checks store, deterministic commit, push with SHA read-back | `harness/gitops.py` |
| The build pipeline: repo and issues, routed stages, ledger, budget and kill switch, hidden-check gate, release | `harness/pipeline.py` |
| Claude Desktop bridge: the authenticated desktop app starts the coding agents (no login or key of its own) | `harness/bridge.py`, `bridge_spool.py`, `bridge_evidence.py`, `bridge_boundary.py`, `bridge_verify.py`, `bridge_exposure.py` |
| Local run of the pipeline on the product named by `HARNESS_PRODUCT` (`python -m harness.smoke`) | `harness/smoke.py` |
| Workspaces; uid separation when run as root on Linux (inactive on a Mac); linux/amd64 image | `harness/isolation.py`, `Dockerfile` |

Guarantees the core keeps whatever the product: a repeated request returns its first answer; every world mutation carries an idempotency key and an ambiguous failure is never resent blindly; steps are written before the call and recovered after a crash; one order id is one order, and a second run reusing it cannot disturb the first; with `PIPELINE` off the reported commit is the code actually served (with it on, see "The build pipeline"); secrets are scrubbed from diagnostics and status.

## Coding harnesses and models

**Registered coding harnesses** (`harness/agent.py`, `ADAPTERS`), and what has actually been observed:

| Name | What it is | Observed |
|---|---|---|
| `api` | One bounded API call per stage; providers `openrouter`, `groq`, `gemini` | Local stand-in runs completed stages and one release (`evidence/e2e-api/`) |
| `antigravity` | Antigravity CLI (experimental) | One local smoke run with memory-held checks (`evidence/e2e/smoke.json`); a later run did not finish analyse |
| `claude-code` | `claude -p` | No successful call: the CLI was not logged in (`evidence/agent-checks/`) |
| `claude-desktop` | Bridge to the Claude Desktop app | Parked: needs relay sessions started by hand; a real attempt was refused (`docs/E2E_SMOKE.md`) |

**Models that have answered through this harness** (from committed records, none in a Sim Hours run): `z-ai/glm-5.3:free`, `openai/gpt-oss-120b`,
`gemini-3.5-flash-lite` (`evidence/e2e-api/`), `gemini-4-hydrogen` variants (`evidence/e2e/smoke.json`). No model or agent is built in.

**How routing is configured:** `HARNESS_ROUTES`, one JSON entry per role; see "The build pipeline". `describe` currently reports empty `harnesses` and
`models` lists. Discovery takes its model from `DISCOVERY_MODEL_SOURCE`, not from the routes.

## What was reused, and what was written here

- **Reused libraries** (not modified): the MCP Python SDK (`mcp`), Starlette, uvicorn, httpx; pytest for tests. Webhook signing follows the public
  Standard Webhooks specification.
- **Reused services and tools** (not part of this repository): Claude Code, Antigravity, the Claude Desktop app, and the model providers above. The
  adapters that drive them are written here.
- **Written for this project:** `harness/`, `examples/`, `demo/`, `scripts/`, `tests/` and the documents. No source file is vendored or copied from
  another project. Commits are authored by Nathan Kebede with AI assistance; many carry a `Co-authored-by: Claude` trailer.

## Records of a run

Written by the harness, tracked in git, never edited by hand: `ledger/`, `deliveries/`, `conversations/`, `requirements/`, `mold/`, `pipeline/`,
`RELEASES.md`. Each folder's README says what it holds and which files are historical copies. For a run to be recorded here, leave `EVIDENCE_DIR` and
`LEDGER_DIR` unset (or point them at this checkout). Commit and push `harness/` before starting: a worker whose code differs from `HEAD` reports no commit.

## Run

```bash
uv venv --python 3.12 .venv && . .venv/bin/activate && uv pip install -e ".[dev]"
python -m pytest
cp .env.example .env                                          # then fill in the values (never commit it)
set -a; source .env; set +a
python -m harness
```

`HARNESS_PRODUCT` is required: `python -m harness` refuses to start without it, and there is no default product. `HARNESS_PRODUCT=null` is the explicit opt-in to the do-nothing product (it goes live and acknowledges every delivery without acting on it); `package.module:Class` serves a product. Two demonstration products live in `examples/`.

| Variable | Meaning |
|---|---|
| `TRANSPORT` | `relay` (default: the harness connects out to Sim Hours, no inbound port) or `https` |
| `SIMHOURS_RELAY_URL`, `SIMHOURS_RELAY_KEY` | Relay transport. The key is secret and read from the environment only |
| `HARNESS_SIGNING_SECRET`, `PUBLIC_BASE_URL`, `PORT` | HTTPS transport: serves `/mcp`, `/webhooks/world`, `/health` |
| `HARNESS_PRODUCT` | `package.module:Class` of the product, or `null`. Required; no default |
| `HARNESS_NAME`, `REPO_URL`, `REPO_DIR` | Name reported by `describe`, and the repository whose `HEAD` is reported as `commit_sha` |
| `SCENARIO_TZ` | IANA zone for `vtime.local_date` (default `UTC`); date rules should use local dates |
| `HARNESS_CARRIED_ANSWERS_FILE`, `HARNESS_REFERENCE_FILE` (none) | With discovery: a JSON list of `{"who", "quote"}` client answers from an earlier interview, each added as a checked `E-n` rule; and a text file of operator context shown to discovery and the builder, never quotable and never a rule. A named file that cannot be read refuses the start |
| `HARNESS_DEFERRABLE_FILE` (none) | With discovery: a JSON list of client statements that are optional scope. A rule quoting only these is recorded as deferred: leaving the feature out never blocks, a built one is told to be correct and harmless, and only mandatory rules check that. A number the client never said is not made binding; the client's words are. Requirements derived by engineering never block; everything else the client confirmed does. A carried answer is replaced only when the same person says in the new interview that it changed |
| `HARNESS_START` (unset) | Only one process may use a database at a time, whatever this is set to. `fresh`: start only if `HARNESS_DB` does not exist. `resume`: start only if it does, its last run has an order in progress, serving, or stopped by an outage, and the world answers that the run has not ended. Unset: no check |
| `LEARNING_RELEASE` (off) | `1`, for simulated exercises only: no quality result blocks a release: failing builder tests or interface checks, a failed or unobtainable examiner verdict (`NOT EXAMINED`), a failed repair, an unusable analysis or plan, left-out files and a failed health check are recorded and the release, commit, order note and report to the world say LEARNING RELEASE. No code at all, the kill switch, the budget, a substituted model and infrastructure failures (GitHub, the world) still stop it |
| `HARNESS_INTERFACE_FILE` (none) | A JSON list of functions the built app must provide (`harness/contract.py` gives the shape). The builder, the check writer and the repair are shown the same text; a build lacking one fails, and checks calling anything else are refused |
| `HARNESS_DB`, `EVIDENCE_DIR` | State database (default `data/harness.db`) and evidence folder (default `.`) |
| `DISCOVERY=1`, `DISCOVERY_MODEL_SOURCE=agent\|api` (default `agent`), `DISCOVERY_AGENT_MODEL`, `DISCOVERY_MAX_QUESTIONS`, `DISCOVERY_DEADLINE_S` | Opt-in discovery before building. **The default source is `agent`; `GEMINI_API_KEY` alone does not select the API provider, so existing API users must set `DISCOVERY_MODEL_SOURCE=api` explicitly (no automatic fallback).** `agent` runs the questioning through the coding agent with no tools and no harness key; `api` uses `GEMINI_API_KEY` and `DISCOVERY_MODEL` as before. See [docs/DISCOVERY_APPROACH.md](docs/DISCOVERY_APPROACH.md) |
| `RELAY_POLLERS`, `RELAY_WAIT_S`, `BUILD_DEADLINE_S`, `BUILD_REFUSAL_RETRIES`, `ALLOW_DIRTY` | Tuning; `ALLOW_DIRTY=1` is never for a real run |
| `PIPELINE=1` | Build each order through the pipeline (below). Off by default: the order is answered from the brief as before |

Evidence is written under `EVIDENCE_DIR`: `deliveries/<run>.jsonl`, `RELEASES.md`, `conversations/`, `requirements/`, `mold/`, `pipeline/`; ledgers under `LEDGER_DIR` (default `ledger`). `python scripts/totals.py` reconciles cost and time. `python scripts/planted.py` reports, after a release, which planted bugs the hidden checks catch. `python scripts/trace.py <id>` prints one delivery's trace; `python scripts/diag.py` prints relay shapes, schemas, discovery and error diagnostics. The live sequence is in `docs/LIVE_RUNBOOK.md`.

The design is in `docs/ARCHITECTURE.md`; evidence for preparation steps 2–5 is in `docs/STEPS_2_5.md`.

## Writing a product

A product is the only place client knowledge goes. The contract is in [TECHNICAL_SPEC.md](TECHNICAL_SPEC.md) section 3 and at the top of `harness/product.py`; `examples/` holds two unrelated products and `tests/support.py` a fuller desk. In short:

- `tools = Tools(mutating=..., consequential=..., observed=...)` declares which world tools change state, which are consequential (someone relies on them having happened), and which reads to shape-record. **Declare every mutating tool**: undeclared tools are treated as reads, so they get no idempotency key and no ambiguous-failure protection. Consequential tools are always mutating, and an `ok` answer whose payload says failed or refused is treated as a refusal.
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
| `HARNESS_GITHUB_TOKEN` or `HARNESS_GITHUB_TOKEN_FILE`, `HARNESS_GITHUB_LOGIN` | The bot account's token (or a path to a `0600` file holding it; looser modes are refused) and its expected login; every GitHub write first checks the token belongs to that login. Agents never receive either (`harness/credentials.py`) |
| `HARNESS_CHECKS_REPO` | `owner/name` of the bot's private checks repository (the hidden checks are stored there, never in a workspace) |
| `HARNESS_PRODUCT_OWNER` | Account that owns product repositories (default: the bot login) |
| `HARNESS_ALLOW_GITHUB_WRITES=1` | The owner's go-ahead for GitHub writes; without it the run is refused before anything is written |
| `LEDGER_DIR` | One `<run>.jsonl` per run: product, stage, requested and actual agent and model, tokens (null when the agent reports none), cost as reported, seconds, outcome, commit |
| `CONTROL_DIR` | Holds the kill switch: a file named `KILL` (all runs) or `KILL-<run id>` stops runs |
| `BUDGET_SECONDS` (3600), `BUDGET_AGENT_RUNS` (12) | Run budget in time and agent runs; reaching either stops the run (`stopped`) |
| `HARNESS_WORKDIR` | Root of workspaces, scratch and clones |
| `COSTLY_MODELS` (`sonnet,opus,xhigh`), `VDH_ALLOW_COSTLY` | The costly-model guard above |
| `RELEASE_NONCRITICAL_RULES=id,id` (none) | Rule ids whose failed hidden checks may ship, recorded in the evidence and the release commit. Every other rule is critical, a high-risk rule always is, and the builder's own failing tests always block |
| `CHECKS_SEE_SIGNATURES=1` (off) | The examiner is told the built app's public function and argument names (no bodies, docstrings, annotations or defaults), so a check can name a real function |
| `ESCALATE_MAX_RUNS` (1, capped at 2; 0 disables) | Extra implement attempts per task on the `implement.escalate` route (below) |
| `ESCALATE_ALLOW_PAID`, `ESCALATE_ALLOW_PREMIUM` (both off) | `1` permits the `lowcost` tier; premium needs both |
| `ESCALATE_LOWCOST_USD` (0.70), `ESCALATE_PREMIUM_USD` (0.30), `ESCALATE_PAID_CEILING_USD` (1.00) | Cumulative spend per paid tier, and over both together, kept in the store across runs |
| `ESCALATE_PAID_PER_RUN` (2) | Paid escalations per overall Sim Hours run (its order and change orders) |

**Escalation (optional route `implement.escalate`).** Absent, nothing changes. When present it names one explicit model, `accepts` ids as every route, and `"tier"`: `free`, `lowcost` or `premium`; paid tiers also need `"max_price": {"in": <USD/Mtok>, "out": <USD/Mtok>}`. It runs at most `ESCALATE_MAX_RUNS` times per task: after all three implement rounds ended in a task failure (`tests_failed`, or `bad_answer`: an unusable or truncated model answer), or after critical hidden checks failed. It gets the exact output of the builder's failing tests, the function names, the rules with the client's quotes behind them and the earlier attempts; for a hidden check only the rule, the function called and that it failed, never its inputs or expected values. After a hidden-check repair the builder's tests and then every check run again, on a newly frozen tree, against the same checks. A critical rule with no client quote behind it is reported, not escalated. Hidden-check failures are not repaired in bridge mode, nor by an agent with file access unless isolation is enforced. A repair that stops unfinished never releases, a resumed run does not repeat a repair, and the evidence lists which test files a repair changed. Provider failures (`provider_quota`, `provider_auth`, `provider_timeout`, `provider_unavailable`, `provider_invalid`), `budget_calls`, `model_substituted`, isolation refusals and stops never escalate. It counts against `BUDGET_AGENT_RUNS` and `API_AGENT_MAX_CALLS`, its model goes through the identity check, must differ from the checks model, and a failed escalation fails the run. A `free` route on the API agent is refused unless its model is an OpenRouter `:free` id (a Gemini or Groq key may be billed, so it counts as paid); a subscription agent such as Antigravity bills nothing per call and may be a `free` route. A paid tier runs only on the API agent with OpenRouter, whose worst-case cost can be bounded: `max_price` is sent as `provider.max_price` (no dearer endpoint is used) and, before EVERY request including retries, the bound (prompt bytes × input price + `API_AGENT_MAX_OUTPUT_TOKENS` × output price) is reserved against the tier and the ceiling; afterwards the reservation is replaced by the provider's reported `usage.cost`, or kept whole if none is reported. A request that cannot be afforded or bounded is refused before it is sent (`budget_usd`). Each tier is its own configuration: an exhausted tier is never replaced by another. Every escalation, and every refused one with its reason (`paid_disabled`, `premium_disabled`, `cost_unbounded`, `budget_usd_exhausted`, `paid_run_limit`, `task_limit`, `free_tier_model_is_paid`), is a ledger line with tier, model, cost, tokens and the budget left.

**High-risk rules.** A product may also define `high_risk(rules)`, returning the ids of the rules whose failure is costly. The label is the only thing the harness knows about them. Every hidden case of such a rule is executed at least twice, each time in a new process with its own working directory and copy of the code; the ledger gets one `check_execution` line per execution (rule id, case number, execution id, process id, outcome), and release is refused if any execution failed, is missing or is not distinct. An id that is not one of the rules refuses the build (`bad_risk`), and a resume that changes the list is refused. A product without the method is unaffected; a discovered product names every rule. Put your money-moving rules here: the harness cannot work out which they are.

A product supplies the acceptance criteria the checks must cover by defining `rules(brief, findings) -> {rule_id: text}` (validated: ids, non-empty text, bounded size); every hidden check names the rule it covers, and a set that leaves a rule uncovered fails the run after the build (`incomplete_checks`, resumable: only the checks stage reruns against the frozen tree). The rules' digest, version and source are recorded in every ledger line and in the evidence. **The harness has no rules of its own: a product that defines none, or invalid ones, is refused (`no_rules`, `bad_rules`) before any run starts.** The demonstration products in `examples/` define theirs; a real product must supply its own. Run states: `running`, then `released`, `failed`, `refused` or `stopped`. `released` and `refused` are final; call `run` again with `resume=True` to continue a `failed` or `stopped` run (finished steps are not repeated, spend is kept). A run is keyed by the order id AND Core's run id, so a new Sim Hours run that reuses an order id is a new build in its own repository. `HARNESS_PRODUCT=examples.temperature.product:TemperatureProduct python -m harness.smoke` runs the pipeline on a demonstration product with planted bugs, with your configuration and go-ahead.

**What the freeze gives.** When the implement stage ends, the builder's tree is copied to a harness-owned snapshot and its digest recorded. The snapshot is what the checks examine AND what is released: one file set, so what was judged is what ships. A workspace holding anything that file set would drop silently (a non-UTF-8 or oversize file, a link, a file that would shadow the standard library) is refused (`freeze_refused`); hidden files and caches are left out of both and listed in the evidence. The hidden checks are written only after the freeze, by the `checks` role from the rules alone, stored at once in the private checks repository and fetched back only to evaluate; the verdict is computed by the harness and nothing of it reaches the builder. This is a TIME ORDERING: no check, examiner prompt or examiner transcript exists while a builder-side session runs. It is not an operating-system boundary.

**Isolation: what is true and what is not.** Coding agents (Claude Code, Antigravity) run as the harness's own user, on a Mac and also in the Linux image: only the visible tests and the examined code run under the `builder` and `subject` users, and only when the harness is root in the image. An agent therefore can read files the harness user can read, including (in the image) the harness state and the process environment, and its tool list is a request to the CLI, not a barrier. Consequences, stated plainly: the hidden checks are kept from builders by ordering and by never being on disk or in a prompt, not by an OS boundary; a hostile agent on the same user could read the harness database and the ledger; the conversation store of an agent (Antigravity keeps `~/.gemini/antigravity/conversations`) can hold what an agent saw; the kill file is writable by the same user; a stop ends what the harness does but cannot cancel an agent conversation already running. Anything stronger needs a separate account or host, or the container with agents started under the builder uid (not done here).

**Other limits.** With `PIPELINE=1` the release record names the pipeline's product-repository commit, but a product without an `app` entry point is still answered by its desk and the release notes say the commit is not deployed. A product that declares `app` has the released snapshot run as a process on this host, health-checked before `mark_build_complete`, and change orders rebuild, start the new version beside the old and switch (TECHNICAL_SPEC.md section 5); this has not run live, each version is a local process with an empty environment and no OS isolation, and an app's own half-done work after a crash is the app's to recover. One harness process per database is assumed (the run guards are per process), and pipeline runs are serialised within it. The visible tests and each examined case are not interrupted by a stop or the budget. Planted bugs are exact-text mutants of the built code, so against agent-written code many come out `invalid`; the report is evidence only and never gates a release. The Claude Code adapter has not run a successful call on the development machine (not logged in, see `evidence/agent-checks/`): its model-identity parsing, `--setting-sources`/`--strict-mcp-config` isolation and tool restriction are unverified live. Check cases run once unless the examiner sets `repeat` (1 to 5, fresh process each); that detects nondeterminism only, not repeated side effects.

## The API agent (agent `api`)

`harness/agent_api.py` makes one stage one bounded API call: the model receives the task and the text files of its own working directory, and answers
with the files to write (`{"files": [{"path", "content"}]}`; Gemini is held to that shape by a response schema). It has no tools, so it cannot read
another stage's files, run commands or reach the network; it can write only inside its directory (paths are checked before anything is written). The
visible tests, the freeze, the hidden checks and the release gate are the harness's own, unchanged. A route names `"agent": "api"` and
`"model": "<provider>:<model id>"`, provider `gemini` (`GEMINI_API_KEY`), `groq` (`GROQ_API_KEY`) or `openrouter` (`OPENROUTER_API_KEY`, the named model
only, provider fallbacks off). The model id the ledger records is the one in the provider's response for that call; `accepts` must list it (it can
differ from the requested id: `gemini-3.5-flash` answered as `gemini-3.6-flash`).

Limits, all from the environment: `API_AGENT_MAX_CALLS` per process (default 12), `API_AGENT_MAX_OUTPUT_TOKENS` per call (16000),
`API_AGENT_TIMEOUT_S` per call (180), `API_AGENT_THINKING_BUDGET` for Gemini (4096, at most half the output, because thinking counts toward the output).
A failure is reported, never answered by another provider. Only a transient one (overloaded, unavailable, timed out, rate-limited) is tried again: at
most `API_AGENT_RETRIES` more calls (default 1, max 2), after a jittered exponential wait from `API_AGENT_RETRY_WAIT_S` (30), cut short by the run's
stop (kill switch or budget), each counted against the call cap. The pipeline never reruns a stage after an agent error, so retries do not multiply.

**Retries elsewhere.** Every retry in the harness waits `harness/backoff.py`: exponential from a base, capped, with jitter in [half, all] of the
delay. World calls (503 only, same idempotency key): 4 retries, cap 4 s. Build and change reports to the world: until their deadline, cap 30 s and
10 s, never sleeping past the deadline. Discovery model calls: 4 retries (2 when a fallback provider already doubles each), cap 16 s, never past the
interview deadline. The relay reconnects and polls with its own jittered backoff and a stop event.

## The Claude Desktop bridge (agent `claude-desktop`)

The standalone `claude -p` adapter needs a login of its own, which the Claude Desktop app does not share (the app authenticates its sessions itself, over its own channel). The bridge uses that app instead: a `claude-desktop` route makes the harness write an ORDER into a spool; a long-lived **orchestrator** session that you start by hand relays it with the app's own `start_session`/`stop_session`; the harness then decides what happened ONLY from the app's own files (the session record found by title and working directory, the transcript found by the record's session id, the ordered nonce and fixed prompt inside it, the `AGENT_DONE` marker, the last `stop_reason`, and the models and token usage the transcript records). The orchestrator's acknowledgements only say where to look. The task text is written to `TASK.md` in the working directory, so no client text, rule or hidden check passes through the orchestrator or the spool.

Every role must be routed to `claude-desktop` when any is (mixed routes are refused as `bad_routes`: the freeze and handover cover all roles). Start each orchestrator on a model and effort at least as high as the routes it relays: the app silently ignores a requested model or effort above the orchestrator's own, which then surfaces as `model_substituted`. Run it: set `HARNESS_ROUTES` with `"agent": "claude-desktop"` and the `accepts` ids from a capability record, start a Desktop session whose whole prompt is `docs/BRIDGE_RUNBOOK.md` (builder phase), and when the harness reaches the handover start a SECOND, separate session with `docs/BRIDGE_RUNBOOK_EXAMINER.md` (never as a child of the first). `python -m harness.agent_check bridge --agent claude-desktop --model <cheap model>` exercises one invocation end to end (a model call; owner-gated).

**What this gives, exactly.** The pipeline writes the hidden checks only after the builder's tree is frozen. `freeze` first verifies, from the app's records and `lsof`, that every builder-side session the harness ordered, and every session whose recorded lineage shows the builder-side orchestrator started it during the run, is finished and quiet for `BRIDGE_QUIESCE_S`, that no process outside the harness holds a file in the workspace, and that the builder-side orchestrator has been told to shut down, has stopped polling and is idle. The examiner phase needs a DIFFERENT orchestrator session; whether it is a child of the first is read from the app's lineage fields (`spawnedFrom`, `startChain`) and recorded as `unknown`, never as "not a child", when the record carries none (which keeps the verdict `bounded`). Afterwards the harness removes the examiner's transcript, tool-result directory and file-history backups, a sweep for a random canary (and, where nothing may hold them, the case strings) must come back empty, and the transcripts of both orchestrators are scanned. A scrub or isolation failure ends the run as `refused` (final); evaluate and release require the recorded clean scrub. The evidence is written to `evidence/isolation/<run>.json`. So: within one run, no builder agent, builder-side session or builder-side orchestrator that the harness could observe was running while examiner content existed. That is a TIME ORDERING. It is not isolation, and it is not a statement about other runs: the examiner's app record (with its model-written summaries) and the examiner-phase orchestrator's transcript persist, and any later session can search them.

**Status: parked, not removed.** With relays the owner starts, a real run got through analyse, plan and implement (Haiku), the freeze and
handover, and a fresh examiner relay (Sonnet) writing checks; it was then refused (`isolation_violation`) because that examiner read the
frozen implementation. Since then the examiner is held to Read and Write inside its own scratch directory, its final reply may be any short
text that does not repeat the checks, and the relays archive themselves at shutdown so no finished session's process holds the workspace.
Each run still needs two to four relays started by hand (below), so the unattended path is the `api` agent.

**Why it cannot run unattended (observed in the smoke test, `docs/E2E_SMOKE.md`).** On a turn the app continues by itself, the app (18.35363.2) starts sessions only "where this one runs, in this project", and it refuses any `cwd`. A relay started by another session runs in such turns. A start from the owner's own turn into a named workspace folder works. So the bridge needs relay sessions the owner starts by hand, each staying in its first turn. `allowedWorkspaceFolders` only restricts folders; it cannot authorize one. The harness does not and must not work around either rule.

**What it does not give (verified facts about this app, 2.1.335).** Everything runs as one macOS user, so there is no operating-system boundary between any of them. Every app session (the orchestrators included) has `list_events`, `search_session_transcripts`, `export_transcript`, `get_session` and `list_sessions` in its pre-allowed tool list, so the examiner-phase orchestrator can read the examiner's content (it is examiner-side by design and the runbook forbids it; that is an instruction, not a restriction). The app appends a paragraph to the first message of every session it starts, inviting it to leave hand-over notes in a shared `side-session-notes` folder that outlives the run: the harness accepts exactly that paragraph (and nothing else) after the ordered prompt, tells the examiner not to use the folder, flags a write there, and sweeps and cleans it, but it is a persistent channel outside the harness's control. The app's `delete_session` shows a human approval card in every permission mode and is unavailable unattended, so it cannot be part of an automatic scrub: the harness removes the examiner's transcript file itself (an optional delete request is made with `BRIDGE_REQUEST_APP_DELETE=1` and never awaited). The app record keeps MODEL-WRITTEN summaries of a session (`postTurnSummary`, `turnWrapUp`, `lastTurnReport`) that can quote its content; the harness cannot redact the app's records, only sweep them. A personal `gh` login with `repo` scope is usable by any session on this machine, and whether it can read the bot's checks repository is unknown. The detective controls (tool-use scans of every child's transcript, unordered-session detection, the scans of both orchestrators' transcripts) notice access afterwards and are evaded by indirect path construction. The examiner's `checks.json` is tied to the examiner's own recorded Write, so a process that outlived a builder cannot replace it unnoticed unless it also forges the transcript; that same process could still read or alter anything a same-user process can. `lsof` and the quiet window are bounded observations, not proof against a hostile same-user process.

**Verdict.** The evidence file says `confidentiality: "bounded"` unless the owner has attested (`HARNESS_ATTEST_CHECKS_REPO_PRIVATE_TO_BOT=1`) that the personal GitHub account has no access to the checks repository AND the exposure scan finds no token variable in the environment or any file a session can read (`.env`, shell profiles); even then the same-user and examiner-orchestrator channels are listed as open. The assignment's requirement that the builders cannot read the checks is therefore met for the builder agent and its sessions by ordering, with evidence, and NOT established against a builder that deliberately uses a credential found on this machine, or against any other same-user process, without either closing the credential path or an operating-system boundary (a second account, or the container with agents run under their own uid) that this repository does not provide.

| Variable | Meaning |
|---|---|
| `BRIDGE_SPOOL` | Spool root (default under `HARNESS_WORKDIR`); mode 0700 |
| `BRIDGE_AGENT_TIMEOUT_S` (900), `BRIDGE_HEARTBEAT_S` (120), `BRIDGE_START_GRACE_S` (300), `BRIDGE_SETTLE_S` (6), `BRIDGE_POLL_S` (2), `BRIDGE_STOP_GRACE_S` (30), `BRIDGE_REJECT_CONFIRM_S` (10), `BRIDGE_QUIESCE_S` (30), `BRIDGE_PHASE_WAIT_S` (600) | Timings of the invocation state machine and the freeze |
| `CLAUDE_PROJECTS_DIR`, `CLAUDE_APP_SESSIONS_DIR` | Where the app keeps transcripts and session records (read-only to the harness) |
| `BRIDGE_REQUEST_APP_DELETE=1` | Also ask the orchestrator to request the app's delete of the examiner session (needs your approval card; never awaited) |
| `HARNESS_ATTEST_CHECKS_REPO_PRIVATE_TO_BOT=1` | The owner's attestation described above; off by default |

## Adaptive discovery (opt-in)

`DISCOVERY=1` adds a `discovering` stage before `building`: a model reads the brief and the personas from `view`, keeps a ledger (confirmed with a verbatim quote, assumption, unresolved, conflict) and asks one question at a time through `ask_person`. The model comes from `DISCOVERY_MODEL_SOURCE`: `agent` (the default; the coding agent with no tools and no harness key, `harness/agent_model.py`, needing `DISCOVERY_AGENT_MODEL`) or `api` (the direct provider in `harness/model.py`, needing `GEMINI_API_KEY`). **Migration:** before this change the API provider was used whenever `GEMINI_API_KEY` was set; now it is used only with `DISCOVERY_MODEL_SOURCE=api`. With the default source and no `DISCOVERY_AGENT_MODEL`, discovery is `skipped` (the fixed questions still run if the product has `plan_questions`). The harness enforces registered persona ids, the 500-character limit, the question budget (at most 60), the deadline, and records every question and answer; the model has no tools. Any failure ends discovery as `degraded`, and the order still builds. If the product defines `plan_questions`, those fixed questions are asked when the model fails or learns nothing.

Discovery also writes `requirements/<order>.json` (the frozen record: every requirement with its provenance class, the rule that checks it, and the completeness judgement) and, once the pipeline has a verdict, `requirements/<order>.trace.json`. A product opts in to the generated rules with `return harness.requirements.rules_from(findings["requirements"])`; a product that returns its own rules is unaffected.

## Known gaps

- No Sim Hours run has been recorded with this version's pipeline. Against the local stand-in world (`docs/E2E_SMOKE.md`):
  - with the pipeline off, the relay, MCP, front door, desk, replay and change-order (version schedule) paths ran end to end;
  - with the pipeline on, every stage ran through to release, app deploy and change-over, but only with **deterministic agent doubles**;
  - with real models through the `api` agent, one run built and released (`evidence/e2e-api/`), but the released app then failed the client check (a lost response was never retried), and the change order was refused (`bad_checks`).

  The Wednesday run used a hand-written product in this repository, without the pipeline.
- Relay item shapes and the `endpoint_reply` output format are only partly documented; `harness/relay.py::parse_item` is defensive and records every new shape (`relay.shape`).
- The step ledger tables in `harness/store.py` (`steps`, `pins`, `approvals`, `ops`) use the factory's own vocabulary (request, target, value); a `value` is an opaque string the product defines.
- `Tools` only classifies tools by name; a world that renames a tool silently makes it a read until the product's declaration is updated.
- Discovery now produces a provenance-classed requirements record that feeds the rules (#22), tested only against fakes: no real client or model has run it yet (docs/DISCOVERY_APPROACH.md). Side-by-side versioned deployment with traffic switching (#21) is built for products that declare `app` and tested only with local processes and fakes; not built yet: the sandbox OCI image. The pipeline has run only against fakes: the first live run needs the owner's go-ahead (see the pipeline section), and whether Claude Code works headless from this machine is recorded in `evidence/agent-checks/`.

## Credit

Uses the open-source MCP Python SDK (`mcp`), Starlette, uvicorn and httpx. Standard Webhooks signing follows the public specification.
