# Preparation steps 2–5: evidence record

> **Superseded in part.** This record describes the first end-to-end smoke (PR #23). The pipeline (README, "The build pipeline") replaced its environment variables with `HARNESS_ROUTES` and moved the hidden checks to AFTER the builder's tree is frozen; the isolation paragraph below is still accurate and the README states it more fully.

Branch `friday-prep-steps-2-5`. The design is in [ARCHITECTURE.md](ARCHITECTURE.md). Status per objective: **Verified**, **Partially verified**, **Not yet run**, **Out of scope**, **Retired**. "Local" means this Mac.

**Scope this week:** no Sim Hours sandbox; submission follows the interim process. Sandbox deployment, sandbox secret injection, the sandbox registry and Docker as an execution boundary are out of scope.

**Constraints that shape the design:**
- The harness holds no model key and makes no direct model-API call. Coding agents bring their own model access.
- No new subscriptions, API keys or paid services.
- No agent or model is a default: nothing assumes an entitlement.
- Antigravity was a smoke test of driving a coding agent. It is one experimental adapter, not a required backend.

## What this branch adds

- `harness/agent.py`: the provider-neutral coding-agent interface, plus one adapter (Antigravity, through `agentapi`). The adapter reads the models actually used from Antigravity's own store.
- `harness/build.py`: the builder stage. The agent writes code; the harness runs the visible tests, sends failures back (at most 3 rounds), and writes a ledger line per round.
- `harness/examiner.py`:
  - hidden checks written as data by an agent on a different model (refused when the models overlap);
  - verdict computed by the harness, one fresh process per case;
  - expected values never leave the harness; only counts are returned.
- `harness/gitops.py`: bot-identity GitHub. Identity is checked before every write; the checks store uses the contents API; commit, push by header, SHA read-back.
- `harness/smoke.py`: one end-to-end local run: checks → build → verdict → commit → push. `python -m harness.smoke`.
- `harness/isolation.py`: workspaces. When run as root on Linux with the image's users, it adds uid separation (inactive on a Mac).
- `Dockerfile`: a linux/amd64 image used in step 5 for the isolation tests.
- `scripts/`:
  - `agy_smoke.py` (step-2 evidence);
  - `check_bot_token.py` (read-only token check);
  - `isolation_demo.py` (in-image attack demo).

## GitHub credential (harness bot account)

The harness acts on GitHub only as its own account (`verified-delivery-bot-dev`), never as a person. Everything below was implemented and tested on this Mac against local servers; the only authenticated GitHub calls so far are the owner-approved permission probe (below).

**Verified by tests** (`tests/test_gitops.py`):

- **One source, no fallback.**
  - The token comes from `HARNESS_GITHUB_TOKEN` only.
  - `GITHUB_TOKEN` / `GH_TOKEN` are ignored. `gh` is never called. Git credential helpers are off (`-c credential.helper=`), and git reads no system or global config (`GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`), so a developer's `~/.gitconfig` and keychain login are never read, and never changed.
- **Identity before every write.**
  - `github_create_repo`, `github_create_issue` and `push_and_verify(token=…)` all call `check_identity()` first. It asks GitHub who owns the token and refuses unless the login equals `HARNESS_GITHUB_LOGIN`.
  - An App installation token is refused too. In the tests, a wrong owner never reaches the remote: the local git server saw no request.
- **The expected login is not an input.** It is read from the harness's own environment at check time, and no function has a parameter for it (tested by signature).
- **Push authentication:**
  - The token goes to that one git process as an `Authorization` header, through `GIT_CONFIG_COUNT/KEY/VALUE` environment variables. It is never placed in argv, a URL, a file, or `os.environ`; the harness's environment is unchanged after a push.
  - A real `git push` to a local HTTP server received the header, and it was in no argv and no error.
- **Only to github.com.** The token is sent only to `https://github.com` (`TOKEN_ORIGINS`). `http://`, look-alike hosts, other hosts, `file://`, ssh, and URLs carrying credentials are refused before any network call.
- **No leak through git's own machinery:**
  - Redirects are off (`http.followRedirects=false`).
  - Hooks are off (`core.hooksPath=/dev/null`); a planted `pre-push` hook did not run.
  - A planted `url.insteadOf` in the repo's config rewrote the URL, but the header (scoped to the original origin) was not sent, and the push failed.
  - Only the push and `ls-remote` get the header configuration, not `init`/`add`/`commit`.
- **What git inherits.** Git's environment drops `GIT_TRACE*`, `GIT_CURL_VERBOSE`, inherited `GIT_CONFIG_*` / `GIT_CONFIG_PARAMETERS`, and the other secrets (model key, signing secret, …).
- **Errors and logs.**
  - Errors are scrubbed of URL userinfo, the token and its base64 form, including a GitHub error that echoes the token.
  - httpx connection errors become scrubbed `GitError`s.
  - With DEBUG logging on, a real httpx request carrying the token logged nothing containing it.
- **Builder and examined code** get an allow-listed environment (`PATH`, `HOME`, `TMPDIR`), so the token is not in their environment. A coding agent such as Antigravity runs as the operator's macOS user, outside this allow-list; see Limitations.
- **Checks store** (`checks_put` / `checks_get`): identity checked before every read and write, reads go to memory only (tested with a fake GitHub; not yet run live).

**Verified live, and what is still assumed:**
- `POST /user/repos` permission:
  - **Verified live, with the owner's approval, on 2026-12-17** (`evidence/step3/repo-create-probe.json`, script `evidence/step3/repo_create_probe.py`).
  - The token's owner was checked first: `GET /user` returned `verified-delivery-bot-dev` (exact match).
  - Then one private repo was created: `POST /user/repos` returned **201**, creating `verified-delivery-bot-dev/vdh-permission-probe-20261217-131803`. Read back with `GET /repos/…` returned 200, owner `verified-delivery-bot-dev`, private.
  - GitHub's own response header on the create call was `X-Accepted-GitHub-Permissions: administration=write; repository_creation=write`. Per GitHub's troubleshooting docs, a semicolon separates alternative permission sets.
  - So **Repository creation: write is sufficient**; Administration: write is not required.
  - The repo still exists; deleting it awaits the owner's approval.
- **Contents: write** (checks store, pushes) and **Issues: write** are assumed, not yet exercised live. GitHub's endpoint table does not cover git push.

**Remaining risks:**
- **Local Docker** (only if the image is used): a token passed with `docker run -e` can be read by anyone with Docker access on this Mac (`docker inspect`).
- **Pushes without a token** (a remote URL given to `push_and_verify` with no `token`, e.g. the local bare repo used in testing) use whatever that URL carries. They don't go through the identity check, because they aren't the bot's GitHub identity.

**Owner's setup (macOS):** the token is kept in the login keychain under its own service name, never `gh:github.com`. `security` prompts for it and doesn't echo it:

```bash
security add-generic-password -U -a verified-delivery-bot-dev -s vdh-github-bot -w
```

Read-only token check (GET requests only; it cannot create, modify or delete anything). It prints only the identity, statuses, GitHub's structured errors and the `X-Accepted-GitHub-Permissions` header:

```bash
HARNESS_GITHUB_LOGIN=verified-delivery-bot-dev HARNESS_GITHUB_TOKEN="$(security find-generic-password -a verified-delivery-bot-dev -s vdh-github-bot -w)" .venv/bin/python scripts/check_bot_token.py
```

## Evidence

| Objective | Status | Evidence |
|---|---|---|
| Harness drives a coding agent (step 2) | **Verified (local)** | `evidence/step2/agy/result.json`: Antigravity, Gemini 4 Hydrogen (Low), 3 model calls, the agent's tests passed, and the harness's own re-run passed. 23.28 s. Usage raw, cost none reported. |
| End-to-end: checks → build → verdict → release, through the agent interface | **Verified (local, checks in memory, local bare remote)** | `evidence/e2e/smoke.json`, run `smoke-20261217T134154Z-d22f08`. The check-writer wrote 27 cases (215 s). The builder passed the harness's own test run in round 1 (23 s). Verdict 27/27, `isolated: false` (Mac). Commit `d39ce57` was pushed to a local bare repository and the read-back SHA matched. Total 239 s. No model key was used, and no GitHub write was made. |
| Builder and check-writer on different models | **Verified (local)** | From Antigravity's own records in the same run: the check-writer requested `pro` and ran `gemini-4-hydrogen-tiered-xhigh` (Gemini 4 Hydrogen XHigh); the builder requested `gemini-4-hydrogen-low` and ran `gemini-4-hydrogen`. Both models are within the existing plan, with no fallback. The run is refused when the two overlap (`tests/test_build.py`). |
| Examiner cannot be forged | **Verified (local)** | `tests/test_examiner.py`. Wrong code stays failed against: forged answer lines on every descriptor, `os._exit` before the real answer, monkeypatched `json`, `sys.exit` at import, shadowed `pytest` / `json` / `sitecustomize` / `conftest` / `pytest.ini`, hang, output flood, 1 MB nested JSON. A correct answer passes, including a correct value written by the code itself. Expected values never reach the examined process. |
| Examiner with uid separation (Linux image) | **Verified earlier (local Docker), now off the execution path** | `evidence/step4/container-examiner-tests.txt` (24 passed in the image), `evidence/step4/isolation_demo.json` (exit 0). In two image runs, the harness started inside the container failed correct code intermittently (3/3, then 1/3) under Rosetta emulation; the cause was not established. The agent cannot run in the container, so the image is not used this week. |
| Bot identity, token handling | **Verified (local)** | `tests/test_gitops.py`, 19 tests. Live: the owner-approved probe `evidence/step3/repo-create-probe.json`. |
| Hidden-check store in the bot's private repo | **Implemented; not yet run live** | `tests/test_gitops.py::test_checks_store_put_then_get_identity_first_and_no_disk` (fake GitHub). Needs a bot-owned private repo and the owner's go-ahead for the first live write. |
| Push and read-back | **Verified (local)** | Local bare repository (in the end-to-end run, and in tests). A push to GitHub with the bot token has not been run. |
| Direct model-API builder (`SIMHOURS_MODEL_*`, Groq stand-in) | **Retired** | Replaced by the agent interface. Historical evidence kept in `evidence/step2/simhours-path-standin/` and `evidence/step5/local-container-smoke.json`, including the gamed run where a model wrote a fake `pytest.py`, which is why the examiner never trusts pytest's own report. |
| Sandbox OCI image / registry | **Out of scope this week** | The image builds for linux/amd64 (`Dockerfile`), but no registry push. |

## Commands

```bash
.venv/bin/python -m pytest -q                                   # full suite (container-only tests skip on a Mac)
HARNESS_AGENT=antigravity HARNESS_BUILDER_MODEL=gemini-4-hydrogen-low HARNESS_EXAMINER_MODEL=pro \
  HARNESS_GIT_REMOTE=file:///path/to/bare.git EVIDENCE_DIR=evidence/e2e .venv/bin/python -m harness.smoke
```

## Limitations

- **Same macOS user.** The coding agent runs as the operator's own user. While the builder runs, it could read Antigravity's conversation history (which holds the check-writer's output), ask the Keychain for the bot token, or edit harness files. The design keeps the checks off disk during the build and gives the builder no credential; it does not claim operating-system isolation. See [ARCHITECTURE.md](ARCHITECTURE.md).
- **Ledger figures.** Antigravity reports no cost and only unlabeled usage counters, so the ledger's `tokens` and `cost_usd` are `null`, never estimated.
- **Model fallback.** A requested model the plan cannot use silently becomes the flash tier. The harness therefore checks distinctness on the models actually run.
- **Claude Code** is present on this Mac (bundled with the Claude desktop app, headless `-p` mode), but has no adapter yet and an unverified headless run.
- **The probe repository** `verified-delivery-bot-dev/vdh-permission-probe-20261217-131803` still exists; deleting it awaits the owner's approval.
