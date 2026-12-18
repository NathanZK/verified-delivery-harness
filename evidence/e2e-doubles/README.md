# End-to-end run with the pipeline ON, agents and GitHub as test doubles

**The coding agents and GitHub are deterministic test doubles. This is NOT a model-backed run: no model was called, no agent wrote any of this code, and no real GitHub repository exists. Nothing here is client evidence.**

Produced on 2026-12-18 by `python -m demo.simworld.doubles scenario NAME --out DIR` (code: `demo/simworld/doubles.py`, `demo/simworld/credit_app.py`; test: `tests/test_simworld_pipeline.py`). Each subdirectory is the `DIR/evidence` of one run.

## What is real and what is a double

| Real (the code under test) | Test double |
|---|---|
| Simworld relay and world MCP over HTTPS (local CA, `SSL_CERT_FILE`) | The four routed agents (`analyse`, `plan`, `implement`, `checks`): `tests/pipeline_support.ScriptAgent` writes fixed files. The builder copies `credit_app.py` (limit 2000 if the brief carries the change order); `checks` writes the fixed cases in `doubles.py` |
| Relay transport, front door handlers, Core, store (SQLite) | GitHub: `tests/pipeline_support.FakeGitHub` (REST in memory, real local bare git repos for the pushes). Its state is in memory only |
| Pipeline stages: preflight, analyse, plan, implement (visible pytest run by the harness), freeze, checks, evaluate (hidden checks run in fresh processes by the examiner), release | The model identity the agents report (`id-build`, `id-check`, accepted by a route written for the doubles) |
| Deploy: the released snapshot started as its own process (`apphost.py`), health check, traffic switch, drain | The persona answers and the client (synthetic, as in `demo/simworld/README.md`) |
| Change order: rebuild through the pipeline, new version beside the live one, switch, `report_change_live` | |

## Runs

| Dir | Scenario | Outcome |
|---|---|---|
| `happy/` | Full client script, 14 steps (`client_summary.json`, `ok: true`, 45.7 s). Order `order-b9759a` built by pipeline run `run-20261218T113645Z-f93d70` (all stages `ok`), released as 1.0.0, deployed as an app process; deliveries R1-R4 answered by 1.0.0 (a 503 retried, a lost answer re-sent with the same key, a replayed request id answered once); change order `change-fed8c0` rebuilt by run `run-20261218T113720Z-0ded46`, traffic switched to 2.0.0, deliveries after it served by 2.0.0 with limit 2000; every credit applied exactly once | Passed |
| `kill/` | Kill switch file written during `implement`. Order `order-ef7139`, run `run-20261218T113741Z-e39594` | `stopped: kill_switch`; order `failed`; no `mark_build_complete`; a delivery is refused as no product is registered |
| `budget/` | `BUDGET_AGENT_RUNS=2`. Order `order-8daadc`, run `run-20261218T113748Z-a3f0a9` | `stopped: budget_runs` at `implement` (the third agent run); order `failed`; nothing reported live |
| `wrong/` | Builder writes code that ignores the credit limit but passes its own visible tests. Order `order-1b3205`, run `run-20261218T113754Z-654a1b` | `evaluate` = `verdict_failed` (hidden R2 checks fail); no `release` stage, no push of a release, order `failed`, nothing reported live |
| `deadline/` | `BUDGET_SECONDS=2` and the builder double sleeps 4 s. Order `order-f701ed`, run `run-20261218T113800Z-6ccefa` | `stopped: budget_time`; order `failed`; nothing reported live |
| `crash/` | The harness process is killed (`os._exit`) inside `implement`, then started again on the same database, ledger and state directory. Order `order-5f2f49`, run `run-20261218T113820Z-22ce00` | Resumed from the store: `analyse` and `plan` ran once (not repeated; the repository, issues and initial commit steps were recorded and skipped), `implement` ran twice (the interrupted attempt and the resumed one), then freeze, checks, evaluate and release; order live as 1.0.0 across two harness pids; the first delivery after the restart was handled; `mark_build_complete` sent once |

Per directory: `scenario.json` (expectation, observed values, ledger stages), `ledger/` (the pipeline ledger, one line per stage and agent invocation), `pipeline/` (harness-only run evidence), `deliveries/`, `RELEASES.md`, `mold/`, `calls.jsonl` (every relay and world call, token and secret values redacted by the world as in `evidence/e2e-smoke/pipeline-off/`), `agent_invocations.jsonl` (each double's calls, with the harness pid), `diag.txt` (`scripts/diag.py` on the harness database), and `client_summary.json` for `happy/`.

## What this proves

- The pipeline, the release, the deploy of a pipeline-built app and the change-order switch work together over the real relay and HTTPS world: the commit in `deliveries/` is the released commit, served by the process started from the frozen snapshot, and the credits in the world carry the run-scoped key of the app's call.
- The gates hold on this transport: a wrong build is stopped by hidden checks the builder never saw, and a kill switch, an exhausted budget or an exceeded deadline fail the order without reporting anything live.
- A restart in the middle of a build resumes from the stored steps without repeating finished stages.

## What it does not prove

- Anything about a model or a real coding agent: analysis, planning and the code are fixed text, the checks are fixed cases, so nothing here says the agents can build the product, that the checks are good, or that the isolation by model identity works with real agents (it is exercised only with the doubles' recorded ids).
- GitHub: repository creation, issue and checks-file writes and pushes go to an in-memory double and local bare repositories. Its state is lost on restart, so the `crash/` run resumes through the harness's own stored steps only.
- The `planted` stage did not run: the demo product defines no planted bugs, so the stage is skipped by design.
- The isolation of builder and examiner by operating-system user (`isolated: false`: the harness is not root) and any behaviour of the Claude Desktop bridge or the `claude -p` adapter.
- Sim Hours itself: the world is the stand-in described in `demo/simworld/README.md`.

## Findings

- With the pipeline on, the harness passes the app's world calls to the live copy under a run-scoped key (`<len>.<run id>.credit:<request id>`), not the bare `credit:<request id>` the pipeline-off desk uses. The credit is still once per request. The simulated client script compared bare keys, so `demo/simworld/client.py` now strips the run scope before it counts credits (pipeline-off results are unchanged). This is the harness's scoping, not a defect found.
- The app, not the harness, re-sends an unanswered credit: with the pipeline on nothing in Core retries an app's uncertain call, so the double's app does so in a background thread with the same key.
