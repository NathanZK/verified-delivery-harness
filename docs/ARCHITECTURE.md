# Architecture: the harness, its coding agents and the examiner

> **Historical record.** The authoritative specification is [TECHNICAL_SPEC.md](../TECHNICAL_SPEC.md); where this file differs (the stage order, the credential boundary, the product seam) the specification wins. Section 13 of the specification lists the differences found and how they were resolved.

The smallest design that meets the Week 2 assignment's requirements for a home per product, a stage loop with routing,
and checks with a gate (requirements 3–5): the harness orchestrates; coding agents write code and checks; the harness,
not an agent, tests, judges, commits and pushes.

## Roles

| Role | What it is | Does | Never |
|---|---|---|---|
| **Harness** | This Python process (`harness/`) | Runs the stages, owns the workspaces, runs the visible tests, holds the checks and the GitHub token, computes the verdict, writes the ledger and evidence, commits and pushes | Writes product code itself |
| **Builder** | A coding agent behind `harness/agent.py`, routed by role in `HARNESS_ROUTES` (`harness/router.py`) | Writes code and its own tests in the product workspace | Sees the hidden checks, holds a GitHub credential, pushes |
| **Check-writer** | The `checks` route in `HARNESS_ROUTES`, on a **different model** from every other role (the router compares the models that actually ran) | Writes hidden checks as data (`checks.json`), only after the builder's tree is frozen, from the client's rules, in a scratch directory outside every workspace | Sees the implementation |
| **Examiner** | Harness code (`harness/examiner.py`) | Runs each check case in a fresh process against a read-only copy of the code, compares the answer in the harness, returns a verdict | Lets the code see an expected value, or trusts anything the code writes as a verdict |
| **Release** | Harness code (`harness/gitops.py`) | On a passing verdict: commits a harness-owned copy of the files and pushes, under the bot identity | Pushes code that did not pass |

## The agent interface

```
name: str; model: str
run(prompt, workdir, title) -> {"harness", "requested_model", "models_used", "conversation_id", "finished",
                                "seconds", "model_calls", "usage_raw", "cost_usd", ...}
```

- The agent works only in `workdir`. The harness does not trust the agent's account of what it did.
- `models_used` comes from the agent's own records, not from the request. Antigravity silently falls back to its flash tier when a requested model is unavailable, so requested and used can differ.
- The agent brings its own model access, so the harness holds no model key.
- Adapters are listed in `ADAPTERS` and routed per role by `HARNESS_ROUTES` (the pipeline, `harness/pipeline.py`; the older `harness/smoke.py` environment variables are gone). There is **no default agent and no default model**: the harness must not assume an entitlement the operator does not have (for example a paid tier).
- One adapter exists, and it is **experimental**: Antigravity, demonstrated with the plan's free model access. It is not a required backend.
- Another agent is one more class with the same `run`; nothing else changes. Claude Code's CLI is present on the development Mac (bundled with the Claude desktop app, headless `-p` mode), but no adapter exists for it, and a headless run has not been verified.
- Which agent and which two models to use is an open decision. It must be settled from capabilities actually verified with existing access: no new subscription, API key or paid service.

## Flow

> With `PIPELINE=1` the order of the stages is `preflight, analyse, plan, implement, freeze, checks, evaluate, release` (README, "The build pipeline"): the checks are written after the builder's tree is frozen into a snapshot, and the snapshot is both examined and released. Step 1 below describes the earlier smoke flow, where the checks were written first.

1. **Hidden checks.**
   - The check-writer gets the client's rules and writes `checks.json` in a scratch directory.
   - The harness validates the cases. It refuses them if the model the check-writer actually ran is one the builder requested or ran.
   - It then deletes the scratch directory.
   - With `HARNESS_CHECKS_REPO`, the cases go to the checks store (below) and the harness drops its copy until examination.
2. **Build.**
   - The builder agent works in the product workspace (`<workdir>/builder/<product>`, emptied first).
   - The harness runs the visible tests itself (`pytest`), and sends any failure output back to the agent. There are at most 3 rounds.
   - Each round writes a ledger line: product, stage, harness, requested model, models used, raw usage, cost `null`, seconds, outcome.
3. **Examination.**
   - After the builder's run has ended, the harness reads the checks (from the store: straight into memory), validates them, and copies the code read-only.
   - Each case runs in a new process, `python -I -S`, with an empty environment, no inherited file descriptors and resource limits. The process receives only the call and its arguments, never the expected value.
   - It must answer exactly one JSON line. The harness compares that answer with the expectation in its own process.
   - The builder learns only `{passed, cases, failed, isolated}`.
4. **Release.**
   - On a pass, the harness copies the files the agent wrote into a harness-owned repository. It skips hidden paths, links and caches, so an agent-planted `.git/` cannot run code.
   - It commits under the harness identity, then pushes to `HARNESS_GIT_REMOTE` on a per-run branch and reads the SHA back.
   - A ledger `release` line records the commit.

## Claude Desktop bridge

Agent `claude-desktop` (`harness/bridge.py`): the authenticated Claude Desktop app starts the coding-agent sessions, so no login or key is added. The harness writes an order into a spool (`bridge_spool.py`); an orchestrator session the owner started relays it with `start_session`/`stop_session`; the harness decides every result from the app's own records and transcripts (`bridge_evidence.py`), never from the orchestrator's acknowledgement. The pipeline's router, identity gate, ledger, budget, kill switch, verdict and release are unchanged; the bridge is one more adapter, plus a boundary object (`bridge_boundary.py`) the pipeline calls at `freeze`, at the handover to a second (examiner-phase) orchestrator, and at `scrub`.

What it establishes is a time ordering with evidence (`evidence/isolation/<run>.json`), not isolation: all actors run as one macOS user, every app session can read other sessions' transcripts through its pre-allowed session tools, the app's own delete needs a human approval card, and the app's records keep model-written summaries. The README section "The Claude Desktop bridge" lists exactly what is and is not claimed, and the verdict in the evidence is `bounded` unless the owner attests that the personal GitHub account cannot read the checks repository.

## Hidden-check store

A private GitHub repository owned by `verified-delivery-bot-dev`, written and read through the contents API (`gitops.checks_put` / `checks_get`):
- It is the brief's "store they hold no credentials for": the builder never receives the token.
- Every read and write first checks, with GitHub, that the token belongs to `HARNESS_GITHUB_LOGIN`.
- Reads go to memory only; nothing is written to disk.

## Credentials

- **Model access:** none held by the harness. Each coding agent brings its own.
- **GitHub (bot `verified-delivery-bot-dev`):**
  - **Source:** `HARNESS_GITHUB_TOKEN` or a mode-600 `HARNESS_GITHUB_TOKEN_FILE` only (`harness/credentials.py`). There is no fallback to `GITHUB_TOKEN` / `GH_TOKEN`, `gh` or any git credential helper, and git reads neither system nor global config.
  - **Identity first:** every write (repo, issue, checks, push) first checks the token's owner against `HARNESS_GITHUB_LOGIN`.
  - **Pushes:** the token is sent to git as an HTTP header through environment variables, only for `https://github.com`. It is never in argv, a URL, a file or `os.environ`. Redirects and hooks are off.
  - **Errors** are scrubbed of the token and its base64 form.
- **On this Mac:** the token is stored in the login keychain under `vdh-github-bot` and passed in at launch (see `docs/STEPS_2_5.md`).
- **Fine-grained permissions:**
  - **Verified by a live probe:** Repository creation (write) is enough for `POST /user/repos`. GitHub answered `administration=write; repository_creation=write`, which are alternatives.
  - **Not yet verified live:** Contents (write) for the checks store and pushes, and Issues (write) for issues.

## Trust boundaries and assumptions

- **Enforced by the harness, and tested:**
  - Checks never enter the product workspace or the builder's prompt.
  - Expected values never reach the examined process.
  - A forged answer line, an early `os._exit`, a monkeypatched `json`, a shadowed `pytest`/`json`/`sitecustomize`, a hang or a flood cannot produce a pass.
  - The verdict is computed in the harness.
  - The builder and check-writer must have run different models, by the agents' own records.
  - The token goes only to the bot account and github.com.
- **Assumed, not enforced by the operating system:** the builder runs as the same macOS user as the harness. While it runs it could, in principle:
  - read Antigravity's own conversation history, which contains the check-writer's output;
  - ask the Keychain for the token;
  - edit the harness's own files.

  The design keeps the checks off disk while the builder runs, and gives it no credential. It does not claim operating-system isolation.
- **Answers are values:** the examined code sees each case's arguments, and writing an answer line is the same as returning that value. A wrong implementation can pass a case only by producing the expected value.

## Limitations

- A requested model can silently become Antigravity's flash tier. That is why distinctness is checked on the models the agents actually ran, and a run is refused when they overlap.
- Antigravity reports usage as unlabeled counters and no cost, so the ledger's `tokens` and `cost_usd` stay `null`.
- Antigravity needs its desktop app running and signed in, so it is local only. Which of its models the free plan can run is not fully known: a model the plan cannot use falls back to the flash tier, which the distinctness check catches.
- The uid separation in `harness/isolation.py` (builder / examiner / subject users) applies only when the harness runs as root on Linux with those users (the `Dockerfile` image). On a Mac it is inactive, and every verdict says `isolated: false`.

## Non-goals (this week)

- The Sim Hours sandbox, its registry and secret injection.
- Docker as an execution boundary.
- More than one agent adapter.
- A second macOS account.
- Direct model-API calls from the harness.
- Hardening beyond the boundaries above.

## Acceptance criteria for implementation

1. A product's stages run through the agent interface. Every stage run has a ledger line with product, stage, harness, the models used (from the agent's records), usage, cost (or `null` with a reason), time, outcome and, for a release, the commit.
2. Hidden checks are written by a different model from the builder, verified from the agents' records. They are never in the builder's workspace or prompt, and live in the bot's private checks repository.
3. The verdict is computed by the harness from the checks it holds. Code under test cannot turn a wrong answer into a pass: the adversarial tests in `tests/test_examiner.py` stay green.
4. Nothing is released without a passing verdict. Each release commit is pushed and its SHA read back.
5. No step uses a personal credential, and no secret reaches argv, a log, an error, evidence, or the builder's environment.
