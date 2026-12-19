# End-to-end smoke test against the stand-in world

This page covers how to reproduce the smoke test, what was actually run on 2026-12-18, and what was not proven. The stand-in world is described in [demo/simworld/README.md](../demo/simworld/README.md). It is a local Sim Hours-compatible relay and world MCP over HTTPS, and every client answer it gives is synthetic.

## What ran, and the result

| Run | Configuration | Run / order | Outcome |
|---|---|---|---|
| Pipeline off | `TRANSPORT=relay`, `PIPELINE=0`, product `demo.simworld.product:CreditDeskProduct`, discovery on (`DISCOVERY_MODEL_SOURCE=api`), real relay and world MCP | order `order-238d72`, change `change-94f67d` | **Passed**: 14/14 client steps in 83.6 s. Covered: `describe`, `submit_order` and its resend, `order_status` to live, deliveries for R1–R4, a lost ack with redelivery (`acct-503`), a final refusal (`acct-frozen` → `rejected`), a replayed `request_id`, a world webhook, then a change order and deliveries served by `2.0.0` (with the pipeline off the change switches the version schedule; no built app process is deployed). Evidence: `evidence/e2e-smoke/pipeline-off/` |
| Pipeline on, attempt 1 | `PIPELINE=1`, routes: analyse, plan and implement on `claude-desktop` Haiku low; checks on Sonnet low | `run-20261218T104203Z-b8dfd1` | Preflight passed in 14.8 s. Analyse ended `orchestrator_lost`: the orchestrator stopped polling before the invocation completed. The order `failed`, with no release and no deploy. This exposed a stale start order, fixed in PR #33 |
| Pipeline on, attempt 2 | same | `run-20261218T105005Z-e2d20c` | Preflight passed. Stopped by the operator before analyse, to restart with the spool fix |
| Pipeline on, attempt 3 | same | `run-20261218T105157Z-a438e8` | `orchestrator_rejected`: the app refuses `start_session` from a resumed (non-user-started) turn of the relay session ("session start not allowed in this turn", `pipeline-on-attempts/attempt3/ack-1-rejected.json`) |
| Pipeline on, attempt 4 | same | `run-20261218T105349Z-d10ada` | `orchestrator_rejected`: the app refused the start because "cwd names another place". It only starts a session in a folder the user named |
| Pipeline on, Antigravity (stopped) | builders `gemini-4-hydrogen-low`, checks `pro` | `run-20261218T114841Z-3ef762` | Stopped by the owner's kill switch (`KILL-<run>`) during analyse, because the checks route would have run Hydrogen XHigh. `kill_switch` (30.03 s); the order `failed`; no release |
| **Pipeline on, Antigravity (real model)** | builders `flash_lite` (ran `gemini-3.5-flash-lite`), checks `gemini-4-hydrogen-low` | `run-20261218T115058Z-bb0074`, order `order-c3cdc3` | Discovery (5 questions over the real world MCP) and preflight passed. Analyse ran 8 model calls and ended its turn with a `write_file` call whose result was never recorded. No file and no `AGENT_DONE` marker appeared. After the 900 s timeout: `agent_unfinished`, run `failed` (917.65 s), no release, no deploy, no `mark_build_complete`. Facts and hypotheses: `evidence/e2e-smoke/pipeline-on-antigravity/README.md` |
| Pipeline on, **deterministic agent doubles** | agents and GitHub are scripted test doubles; everything else real | `evidence/e2e-doubles/` | **Passed**, but **simulated agents, not a model-backed run.** Happy path: 14/14 client steps; every stage ok; release 1.0.0 deployed as a process; change order rebuilt and switched to 2.0.0. Also kill switch, budget (runs), deadline (time), wrong builder (`verdict_failed`, no release) and restart mid-build (resumed without repeating finished stages) |

In every pipeline-on attempt with a real agent path the harness stopped honestly. It produced no release, did not deploy, did not report the build complete, and failed the order. Ledgers are in `evidence/e2e-smoke/pipeline-on-attempts/`.

**What is proven, and how:**
- **Real components, pipeline off:** relay, world MCP, front door, store, desk, replay, refusal, webhook and change order.
- **Real components, pipeline on, real agent:** discovery and preflight; the kill switch and agent timeout with a real agent; honest failure with no release.
- **Pipeline stages with simulated agents:** analyse, plan, implement, freeze, checks, evaluate, release, app deploy, change-over switch, budgets, deadline and resume. These ran over the real relay, MCP, store and processes, but with **deterministic agent doubles**.

**Not proven with a real model:** any agent stage completing; hidden checks written by a model; a model-built version released or deployed. Planted bugs were not exercised at all, because the demo product defines none.

## Why no real agent completed a stage

- **Claude Desktop bridge** (`claude-desktop`). The installed app (Claude Desktop 18.35363.2) enforces, in its own code, that on a turn it continues by itself, a session may start only "where this one runs, in this project": any `cwd`, target, host or environment is refused. A relay session started by another session runs in exactly such a turn. That explains:
  - attempt 3's "session start not allowed in this turn";
  - attempt 4's "names another place".

  Separately, a relay started this way was refused by its own auto-mode safety classifier when it tried to start a session. `allowedWorkspaceFolders` is a restricting policy that drops folder grants outside it; it cannot authorize a folder. Probes:
  - a start from the owner's own user-started turn into a named workspace folder succeeded on `claude-haiku-5-5`;
  - a relay started from a session was refused.

  So the bridge works only with relays the owner starts by hand, each staying in its first turn. The harness does not work around this, and must not.
- **`claude -p` adapter** (`claude-code`). The standalone CLI is not logged in (`claude auth status`: `loggedIn: false`). The owner has ruled out an interactive login as part of this workflow.
- **Antigravity** (`antigravity`). Already signed in, it ran real Gemini models. The cheapest model, Flash Lite, did not complete analyse. Hydrogen Low on the builders would force a medium-or-higher model on checks, which the owner ruled out to protect quota. Haiku is not served through Antigravity: a `claude-haiku-4-5` request silently ran on `gemini-4-hydrogen-tiered-high`.

## Reproduce

Pipeline off: follow the three steps in [demo/simworld/README.md](../demo/simworld/README.md#run-it). That means the world, then the harness with `PIPELINE=0`, then `client ... script`. The client exits 0 when every check holds. The documented run also had discovery on: add `DISCOVERY=1 DISCOVERY_MODEL_SOURCE=api` and a model key to step 2, and after sourcing `harness.env` point `SSL_CERT_FILE` at the local CA concatenated with `certifi`'s bundle (the local CA alone breaks the model's HTTPS calls). Without these the run is the same except that no `requirements/` or `conversations/` are written.

Pipeline on adds the following to step 2:
- `PIPELINE=1`;
- `HARNESS_ROUTES`: the intended routes put analyse, plan and implement on `{"agent": "claude-code", "model": "haiku", "effort": "low", "accepts": ["claude-haiku-5-5"]}` and checks on Sonnet with `VDH_ALLOW_COSTLY=1`. These routes have **never run**, because the CLI is not logged in. The routes actually run are in the table above (`claude-desktop`, then `antigravity`);
- the bot GitHub settings from [LIVE_RUNBOOK.md](LIVE_RUNBOOK.md);
- `SSL_CERT_FILE` set to the local CA concatenated with `certifi`'s bundle, so that GitHub and model calls still verify.

It also needs a working agent path (see "Why no real agent completed a stage"). The double-backed variant needs none: `python -m demo.simworld.doubles scenario happy --out DIR` (see `evidence/e2e-doubles/README.md`).

## Limits

- The world is a stand-in, not Sim Hours. Its tool shapes follow the factory contract and the relay tools the harness uses, not captured Sim Hours fixtures.
- Synthetic answers are labelled `synthetic: true`. They are never client evidence, and discovery records from them are not owner-approved.
- Discovery in these runs used `DISCOVERY_MODEL_SOURCE=api` (Gemini) because the CLI was not logged in. That is a deviation from the planned Haiku-through-CLI discovery.
- **Same-user exposure, observed.** The Antigravity analyse agent's shell started in `/`, and it listed the harness checkout before its own workspace. Coding agents run as the harness's user and can read what that user can read (README, "Isolation"). These runs also put `HARNESS_WORKDIR` inside the checkout, which the bridge needed. Minimal mitigation: keep `HARNESS_WORKDIR` outside any checkout (its default is `~/.vdh-harness/work`), and run agents under a separate OS user where possible (the Linux image's `builder` user). Neither closes the same-user channel on a single-user Mac.
- The `Sim Hours run` column in the generated `RELEASES.md` files names the stand-in world's run, not a Sim Hours run.

## Live run with real models through the `api` agent (2026-12-18)

The same stand-in world and client, with every pipeline role on a real model: builders `openrouter:z-ai/glm-5.3:free` (analyse, plan,
implement), examiner `groq:openai/gpt-oss-120b` (a different model, never shown the code). Limits: `BUDGET_AGENT_RUNS=8`,
`BUDGET_SECONDS=3600`, `API_AGENT_MAX_CALLS=12`, `API_AGENT_MAX_OUTPUT_TOKENS=6000`, one bounded retry for transient errors only.
Evidence: `evidence/e2e-api/`.

| Run | What happened | Decision |
|---|---|---|
| `run-…3823fa` (build) | analyse, plan, implement (visible tests passed), freeze, 6 hidden checks written blind, all passed | **released**, commit pushed to the product repo |
| client deliveries on the released app | R1 basic and at the limit, R2 above the limit, R3 frozen and unknown, R4 503 recovered, duplicate request id, R1 3000: all as expected | — |
| | uncertain response lost (`req-008`): the app deferred, but did not name R4 and never retried the credit | **client check failed** (a real defect the pure-function checks cannot see) |
| `run-…df028e` (change order) | the first implement round failed the visible tests, the corrective round passed; the examiner's `checks.json` was not valid JSON | **refused** (`bad_checks`) |
| `run-…2f3bd2` (earlier) | the rules did not name the module and functions, so the blind examiner guessed `delivery:handle`; 4 of 4 checks failed | **refused** (`verdict_failed`) |

The last row found a defect: the demo product's rules now name `app.decide(...)` and `app.idempotency_key(request_id)`, as the
temperature example's rules name its function, so an examiner that never sees the code knows what to call. Earlier attempts in the same
session failed honestly and wrote nothing: Groq's free tier refused a large request (HTTP 429, 8000 tokens a minute), Gemini timed out,
answered 503 (overloaded), returned non-JSON, and ran out of output room while thinking (`MAX_TOKENS`); GLM did the same
(`finish_reason length`). Each led to one fix in the adapter (a response schema, JSON mode, a thinking or reasoning cap), never to a
silent switch of provider.

Usage recorded in the committed ledgers (`evidence/e2e-api/*.jsonl`): GLM 5.3 free 10 answered calls (40,071 in, 14,802 out, cost 0 as OpenRouter reports
it); gpt-oss-120b 2 (1,869 in, 1,938 out); Gemini 3.5 Flash Lite 1 (789 in, 324 out, plus 1,905 thinking). Attempts that failed before a ledger line are not
counted, and no committed file supports a total for them. Antigravity was not run (its quota is kept); the Claude Desktop bridge is parked (see the README).
