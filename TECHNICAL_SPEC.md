# Technical specification: the verified-delivery software factory

**Status:** authoritative for what the factory is meant to be. Where this file and another document disagree, this file wins and the other document is
wrong (fix it; do not follow it). Evidence for what is actually built lives in [CLAIMS.md](CLAIMS.md); operation lives in the [README](README.md)
and the runbooks; the design narrative is [DESIGN.md](DESIGN.md). The assignment (`TRP2_Week2_AUTHORITATIVE_Updated_Assignment.md`, outside this
repository) governs the requirements this specification serves.

| Document | Role |
|---|---|
| `TECHNICAL_SPEC.md` (this) | The intended system: boundaries, contracts, invariants, limits |
| `CLAIMS.md` | Each claim, its status (implemented / tested / externally verified / inferred / unverified) and the file behind it |
| `DESIGN.md` | Short design narrative for the assignment's code submission; references this file, does not restate it |
| `README.md` | How to run it, configuration variables, credit |
| `docs/ARCHITECTURE.md` | Historical design record of the first agent/examiner slice; superseded where it differs from this file |
| `docs/*RUNBOOK*.md`, `docs/STEPS_2_5.md` | Procedures and dated evidence records |

## 1. Purpose and non-goals

**Purpose.** A general-purpose software factory: it directs and coordinates coding agents through a controlled delivery process, from a client's
request to a released, independently checked artifact, and keeps an auditable record of how.

**The factory owns:** orchestrating agents and stages; routing work to agents and models; execution state and the ledger; budgets, deadlines,
permissions and the kill switch; repositories, branches, commits and releases; independent examination; proof that the examined artifact is the
released artifact; release control from evidence.

**The factory does not own, and must not contain:** any product's requirements, domain rules, acceptance criteria, state machines, API contracts,
scenario names or expected outcomes. It does not write product code itself and it does not decide what "correct" means for a product.

**Non-goals.** It is not a product, a domain simulator, a model gateway or an agent platform; it adds no paid service or credential; it does not
provide operating-system isolation between agents and itself outside the Linux image (section 10).

## 2. Architecture and responsibilities

```
 client request ─► front door (MCP: describe, submit_order, order_status, deliver) ─► Core ─► product seam ─► product (desk, rules, mold)
                                                                                       │
                                            Pipeline (PIPELINE=1) ◄───────────────────┘   rules in, recorded and judged
   preflight → analyse → plan → implement → freeze → checks → evaluate → (planted bugs) → release
        │ router: role → agent+model     │ adapters: antigravity, claude-code, claude-desktop      │ examiner: fresh process per case
        └ ledger (JSONL) · evidence · kill switch · budget                                      └ gate: verdict for THIS snapshot
```

| Component | Responsibility | Never |
|---|---|---|
| Front door / Core (`frontdoor.py`, `relay.py`, `core.py`) | Factory contract v1, request cache and dedupe, order lifecycle, delivery routing to the product's desk | Interprets a delivery's meaning |
| Product seam (`product.py`) | Loads and validates the product; resolves its rules and constraints; records digests | Supplies a default product or default rules |
| Pipeline (`pipeline.py`) | Orders the stages; ledger; budgets; kill switch; release | Names an agent, model or product |
| Router (`router.py`) | Role → agent and model; checks the model that actually ran | Assumes an entitlement |
| Adapters (`agent.py`, `claude_code.py`, `bridge*.py`) | Run one coding agent; report what actually ran | Hold or forward harness credentials |
| Examiner (`examiner.py`) | Runs check cases in fresh processes; compares in the harness | Trusts anything the code under test writes |
| Gitops (`gitops.py`, `credentials.py`) | The only GitHub writer; identity check before every write | Run inside an agent |

## 3. Harness/product separation

A product is **data and code the factory is given**, never a branch inside the factory. Enforced by:

- `harness/` imports nothing from `examples/` or `tests/`; it has no default product (`HARNESS_PRODUCT` unset refuses to start; `null` is the explicit
  do-nothing product). Unknown or malformed products fail with a code (`no_product`, `unknown_product`, `bad_product`).
- A test (`tests/test_factory_contract.py`) fails the build if product vocabulary (refunds, tickets, customers, and the like) appears in `harness/`.
- Persistence vocabulary is the factory's own (`request`, `target`, `value`, `step`, `approval`, `pin`); a `value` is an opaque string.
- Demonstration products (`examples/temperature`, `examples/slugify`) are fixtures. A real product lives in its own repository.

### The product contract (the whole interface)

| Input | Required | Meaning to the factory |
|---|---|---|
| `name`, `version_label`, `mold`, `change_from_text`, `make_desk` | yes | Identity, the version label told to the world, the mold document, change-order recognition, the object that serves deliveries |
| `rules(brief, findings) -> {id: text}` | yes for `PIPELINE=1` | The acceptance criteria: ids `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`, non-empty text ≤ 4000 characters, ≤ 200 rules. The hidden checks must cover every id |
| `rules_version`, `rules_source` | no | The product's own version of the rules and their provenance; recorded, never interpreted |
| `instructions` | no | Build/test guidance shown to the builder only |
| `high_risk(rules)` | no | Ids of the rules whose failure is costly: their cases run at least twice (section 6). Unknown ids refuse the build (`bad_risk`) |
| `constraints` | no | `budget_seconds`, `budget_agent_runs`: can only **tighten** the harness's budget |
| `tools` | no | Which world tools mutate, are *consequential* (success must be confirmed by their payload), or are shape-recorded |
| `app` (`module:function`) | no | The entry point the **built** code must provide (the product's `instructions`/rules say so). With `PIPELINE=1` the released snapshot is run as a process and gets every delivery, event and change order instead of the desk: `function(message, world) -> dict` (section 5) |
| `plan_questions`, `planted` | no | Fallback discovery questions; planted bugs for the checks-quality record |

Requirements and their provenance reach the factory as the brief, discovery findings and `rules_source`. The factory records
`sha256(canonical rules)`, `rules_version` and `rule_ids` in every ledger line and in the evidence (`product_inputs`), so a release is traceable to
the exact criteria it was judged against. Absent, unknown or malformed inputs **fail closed**: no pipeline run is started (`refused: no_rules`,
`bad_rules`, `bad_constraints`, `rules_failed`), and the pipeline re-validates what it is handed. A resumed run whose rules differ from its first
start is refused (`rules_changed`, final).

Extending the factory for a new product means writing a product class; extending it for a new agent means one adapter class and one `ADAPTERS`
entry. Neither changes harness source.

## 4. Agent interface and routing

`agent.run(prompt, workdir, title, stop) -> record` with `harness`, `requested_model`, `models_used`, `identity_source`, `finished`, usage and `cost_usd`
(`null` when the agent reports none: never estimated). `HARNESS_ROUTES` maps each role (`analyse`, `plan`, `implement`, `checks`) to an agent, a
model and the model ids it `accepts`. There is no default agent or model. After every invocation the router compares the model **that actually
ran** (from the agent's own record) with `accepts`; a missing, unverifiable or different identity is `model_substituted` and ends the run. The
`checks` role must run a different model from every other role. Costly models are refused unless the owner sets `VDH_ALLOW_COSTLY=1`.

## 5. Delivery lifecycle

Order states: `queued → discovering → building → deploying → live` or `failed`. Pipeline run states: `running → released | failed | refused | stopped`;
`released` and `refused` are final, `failed` and `stopped` resume from the recorded step. Stage order: `preflight, analyse, plan, implement, freeze,
checks, evaluate, planted bugs, release`. The checks are written only **after** the freeze. A change order after `live` is recognised by the product,
scheduled by the scenario clock (`version_schedule`), gated, and reported live; deliveries keep their pinned version.

**Deployment and traffic (product has `app`, `PIPELINE=1`).** After `released`, `harness/deploy.py` copies the released snapshot read-only, starts it with `harness/apphost.py` (empty environment, one JSON line per message, concurrent), and sends `health`; only a healthy version is switched live, and only then is `mark_build_complete` sent (with `LEARNING_RELEASE=1` a version that fails its health check is still reported, its notes saying deployment failed; a snapshot that differs from what was judged is not). The live version is recorded in the store (`live:<run>`: version, commit, snapshot, entry) and re-launched after a restart; if it cannot be, deliveries are deferred, never sent to a stale one. A `deliver` takes a reference on the live version, is answered by it, and records `served_by_version` and the served `commit` in `deliveries/`; the request cache stays in front, so a duplicate request never reaches a version twice. The app's only way to the world is `world.call`, answered by Core on the run's live copy (factory tools refused); a mutating tool needs the app's own `idempotency_key` (scoped by run) or is refused; it is recorded in the step ledger (`steps`, INTENT/SENT before the call, DONE/FAILED after; an unknown outcome stays SENT) and the world client's 503 retry and `Uncertain` rules apply unchanged. The snapshot is re-hashed after it is copied (at start and at restore) and must equal the freeze digest in the live record. Messages: `{op: deliver, kind, request_id, payload, virtual_now}` -> `{status: handled|deferred|rejected, summary}`; `{op: event, type, data, msg_id}` -> `{handled}` (`msg_id` is the world's delivery id, for the app to dedupe on).

**Change order with an `app`.** The change is not scheduled: the pipeline rebuilds from the original order text plus the change text (new run key `<run>:<order>`; the mold is the source, the code is regenerated and gated as any build). On `released` the new version starts beside the old one, is health-checked, traffic switches, `report_change_live` names the new label and commit, and the old version drains (bounded) and stops. Any failure before the report leaves the old version serving, the order `failed` with a reason, nothing reported live. Limits of the deployment: no live run has exercised it; each version is a process on this one host, started on a read-only copy with an empty environment (no token or key), which is not operating-system isolation of the app (only the Linux image's uid separation, where active, adds any); an app that is slow or dies defers its deliveries, and recovering its own half-done work is the app's job (the desk's retry loop is not run for it).

## 6. Independent examination and evidence

Hidden checks are data (`call`, `args`, `expect` or `raises`, `covers`, optional `tol`, optional `repeat` 1–5), written by an agent on a different
model from the rules alone, stored at once in the bot's private checks repository and read back into memory only to evaluate. Each case runs in a
**new** process against a read-only copy of the frozen snapshot with an empty environment and resource limits; the expectation never enters that
process; the harness compares. `repeat` runs a case N times in N new processes and requires every run to pass (the examiner sets it, from the
client's rules, for results that must not vary; it detects nondeterminism only, not a repeated side effect).

**High-risk rules.** A product may name rules high-risk (`high_risk`, section 3). Every case covering one runs at least twice (more if `repeat` asks),
each execution with its own process, working directory and copy of the code, and all run even after a failure. Each is a `check_execution` ledger line
and part of the verdict evidence (case index, rule id, execution id, outcome; never case content). The release gate re-reads the stored record and
refuses unless every such case has two distinct executions and all passed. The harness gives the label no domain meaning. The executions are
separate processes on one machine: files the code writes outside its case directory and code copy are not reset between them. Coverage is checked: every rule id has a case and every case names a known rule. The
planted-bug record shows which of the product's planted bugs the checks catch; it never gates a release.

**Release integrity.** `freeze` copies the builder's tree to a harness-owned snapshot and records its `tree_digest`. The same digest must hold at
`evaluate` and at `release`, and the workspace must still match it; the commit pushed is made from the snapshot's files, and its SHA is read back.
No release without a passing verdict recorded for that digest and those stored checks.

## 7. Ledger, budget, deadline and kill switch

- **Ledger:** `<LEDGER_DIR>/<run>.jsonl`, one line per stage run: product, stage, requested and actual agent/model, tokens, cost, seconds, outcome,
  commit, plus `rules_digest` and `rules_version`. A `(stage, attempt)` is written once; a partial last line is ignored.
- **Budget:** `BUDGET_SECONDS`, `BUDGET_AGENT_RUNS` (counted before an agent starts, so a crash cannot undercount), tightened by product
  `constraints`. Reaching either ends the run `stopped`.
- **Deadlines:** build, discovery, delivery and change-order deadlines are configuration; a delivery not answered in time is the world's miss, never
  a blocked thread.
- **Kill switch:** a file `KILL` or `KILL-<run id>` in `CONTROL_DIR`, checked before every stage and agent run and inside the agent wait loop; an
  unreadable control directory counts as killed. It cannot cancel an agent conversation already running.

## 8. Repository, commit and release invariants

One private repository per (order, run); every commit names its issue and run; repositories and issues are created by the bot identity, whose
login is verified with GitHub before every write; GitHub writes need `HARNESS_ALLOW_GITHUB_WRITES=1`; a pushed commit is read back and compared.
`released` records the commit, the issue and `remote_sha`. This harness does **not** yet deploy the released commit (section 12).

## 9. Failure handling, retries, resume and idempotency

Every external effect is probed before it is done and recorded after, so a lost response or a crash never creates a second one; calling `run`
again resumes. World mutations carry an idempotency key; an ambiguous failure (timeout, drop) is `Uncertain` and is never resent blindly, only
retried with the same key when the world said 503. Deliveries are cached by `request_id` (same id, same first result); webhooks by `webhook-id`
and event id; steps by key (`INTENT → SENT → DONE|FAILED`, never regressing). *What a step means* (a charge, a message, a deployment) is the
product's; *that it happens at most once and is retryable* is the factory's. Semantics are attached to product operations by the product declaring
its `tools`, never by harness code naming an operation.

## 10. Security boundaries and threat model

**Assets:** the harness GitHub token; the relay key and signing secret; model keys used for discovery (only with DISCOVERY_MODEL_SOURCE=api; the default `agent` source holds none); the hidden checks; the integrity of the
released artifact.
**Adversaries considered:** a builder/analyst agent trying to read checks or credentials; code under examination trying to forge a pass; text inside
a customer's message acting as an instruction; a replayed or duplicated request or webhook; a crashed or interrupted harness.

- **Credentials.** Agents and the examiner receive no harness credential: adapters start children with `agent_env()` (harness secrets, secret-named
  variables and `HARNESS_*`/`SIMHOURS_*` configuration removed; the Claude Code adapter additionally uses an allowlist); GitHub operations run only
  in the harness process; a token file must be mode `0600`, owned by the user, regular and unlinked; a group/world-readable `.env` that names a
  harness secret stops startup. Tested in `tests/test_credentials.py`.
- **Confidentiality of checks (what is claimed).** No builder-side actor ran while examiner content existed, shown by ordering evidence (freeze,
  quiescence, scrub); the checks live in a repository whose token no agent receives. **This is a time ordering and credential hygiene, not
  operating-system isolation.**
- **Same-user limits (stated plainly).** Agents run as the harness's own user. An agent can read any file that user can: the harness's process
  memory, a `0600` token file, `~/.config/gh`, git credential stores, other sessions' transcripts. With the Claude Desktop bridge every app session
  can list and read other sessions' transcripts, and the examiner's content outlives its session in the app's records until the scrub. Canaries,
  scans and scrubs are *detective*, not preventive. Only the Linux image's role users (builder/examiner/subject) give an OS boundary, and only for
  the visible tests and the examined code, not for the coding agents.
- **Untrusted text.** Discovery answers and delivery payloads are data: the model has no tools, answers are length-capped, and no payload text is
  executed or treated as configuration.

## 11. Extension points

New product: a class satisfying section 3 and an entry in `HARNESS_PRODUCT`. New agent: one adapter class in `agent.ADAPTERS` that reports the model
that actually ran and starts its child with `agent_env()`. New transport: relay and HTTPS exist; both feed the same Core.

## 12. Unsupported capabilities and known limitations

- Deployment is built but unproven live: a product that declares `app` has its released commit run, health-checked and switched side by side (section 5); a product without `app` is still answered by its in-process desk and its release note says so. No live run has exercised it; process-per-version on one host, no OS isolation of the app beyond its empty environment.
- No operating-system isolation of coding agents (section 10); the assignment's "builders cannot read the checks" requirement is met by ordering and
  credential separation only, and the bridge verdict is `bounded` unless the owner attests the personal account has no access to the checks repository.
- The examiner runs Python `module:function` cases only; other stacks need a new case runner. The visible-test command is pytest.
- `repeat` detects only a result that changes between identical calls; it cannot observe repeated side effects (each run is a new process).
- No Sim Hours run of the pipeline has been recorded. Real-model runs exist only against a local stand-in world (CLAIMS.md).
- One harness process per database; one pipeline run at a time per process.

## 13. Disagreements found and how they were resolved

| Disagreement | Resolution |
|---|---|
| ARCHITECTURE.md orders checks before build; code freezes first, then writes checks | The code and this file's order stand |
| ARCHITECTURE.md: "no secret reaches the builder's environment"; the Antigravity adapter passed the full environment | Fixed: `agent_env()`; regression test |
| README: "no product defines `rules()`"; default `NullProduct` silently selected | Fixed: no default; contract and two demonstration products; fail closed |
| Store and world client used the first product's vocabulary (`tickets`, `money`, `policy_schedule`) | Renamed to factory vocabulary with a column/table migration |
| Hidden-check smoke task lived inside `harness/smoke.py` | Moved to `examples/temperature`; smoke reads the product through the seam |
| Assignment rubric: "money-moving checks are run more than once" | Partly: rules the product names high-risk run at least twice and release needs both (section 6); nothing forces a product to name them. A true repeated-side-effect check needs a stateful runner and is **not built** (CLAIMS gap 5) |
| Assignment requires running, health-checked, switchable versions; the harness answered from an in-process desk | Built for products that declare `app` (section 5, `tests/test_deploy.py`); tested with real processes against fakes only |
| Assignment requires `ledger/`, `conversations/`, `deliveries/` in the repository | Produced by live runs; none exist here (CLAIMS.md, gaps) |
