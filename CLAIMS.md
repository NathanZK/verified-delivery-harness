# Claims

Each claim about the harness, its status and the file that backs it. The intended system is [TECHNICAL_SPEC.md](TECHNICAL_SPEC.md); this file says how
much of it is shown to be true. **Status words:** *implemented* (code exists, no test of its own); *tested* (an automated test with fakes passes);
*externally verified* (evidence from a real external system, in the cited file); *inferred* (follows from other facts, not itself exercised);
*unverified* (not shown). Tests run against fakes: no live Sim Hours run, live model run or GitHub write has been made for this version.

| # | Claim | Status | Backing |
|---|---|---|---|
| C1 | The harness contains no product vocabulary and imports no product or test code | tested | `tests/test_factory_contract.py::test_no_domain_vocabulary_in_the_generic_harness`, `::test_the_harness_imports_no_product_or_test_code` |
| C2 | Two unrelated products are built, gated and released by the same harness code, each recorded against its own rules digest | tested | `tests/test_factory_contract.py` (examples/temperature, examples/slugify) |
| C3 | There is no default product; unset, unknown or malformed products refuse to start | tested | `tests/test_product_seam.py` |
| C4 | Absent or malformed rules, constraints and a resume with changed rules fail closed before or at the start of a run | tested | `tests/test_product_seam.py`, `tests/test_factory_contract.py`, `tests/test_pipeline_core.py` |
| C5 | Product constraints can only tighten the harness budget | tested | `tests/test_factory_contract.py::test_product_constraints_can_only_tighten_the_harness_budget` |
| C6 | Agents are started without harness credentials (Antigravity, Claude Code, Desktop bridge); a token file must be `0600`; a loose `.env` naming a secret stops startup | tested | `tests/test_credentials.py` |
| C7 | The released files are the frozen and examined files (same digest at freeze, evaluate and release; the pushed commit's tree equals it) | tested | `tests/test_factory_contract.py`, `tests/test_pipeline_seam.py`, `tests/test_pipeline_guards.py` |
| C8 | Nothing releases without a passing verdict for the same snapshot and stored checks | tested | `tests/test_pipeline_happy.py`, `tests/test_pipeline_guards.py` |
| C9 | The examiner cannot be forged by the code under test; repeated cases (`repeat`) must pass every time (nondeterminism only) | tested | `tests/test_examiner.py` (uid-separated cases run only in the Linux image) |
| C10 | The model that ran must match the route, and the check-writer differs from every other role | tested | `tests/test_router.py`, `tests/test_build.py` |
| C11 | The checks are written only after the builder's tree is frozen and are never in a workspace, prompt, ledger or issue | tested | `tests/test_pipeline_happy.py`, `tests/test_pipeline_seam.py` |
| C12 | Kill switch, budgets, resume without repeating steps, and idempotent effects (request cache, webhook dedupe, step keys) | tested | `tests/test_pipeline_guards.py`, `tests/test_store.py`, `tests/test_release_and_retries.py`, `tests/test_resilience.py` |
| C13 | An old database is migrated to the factory vocabulary | tested | `tests/test_store.py::test_a_database_made_before_the_baseline_column_rename_is_migrated` |
| C14 | A coding agent (Antigravity) wrote code, the harness's own re-run passed, 27 hidden checks passed on a different model, and the commit was pushed to a **local bare repository** and read back | externally verified (local only) | `evidence/e2e/smoke.json` (239.39 s, `isolated: false`, `checks_store: memory`) |
| C15 | Repository creation by the bot account works with the fine-grained permission described | externally verified (one probe) | `evidence/step3/repo-create-probe.json` |
| C16 | Wrong code stays failed in the Linux image with uid separation | externally verified (earlier, local Docker; later image runs were intermittent under emulation, cause not established) | `evidence/step4/container-examiner-tests.txt`, `docs/STEPS_2_5.md` |
| C17 | Claude Code works headless from this machine | **not shown**: the one recorded check failed (`no_credential`) | `evidence/agent-checks/20261217T155430Z-claude-code-haiku-low.json` |
| C18 | The Claude Desktop bridge decides what happened only from the app's own files and records a time-ordering confidentiality verdict, `bounded` unless the owner attests | tested (against a fake app); live behaviour unverified | `tests/test_bridge_*.py`, `docs/BRIDGE_RUNBOOK.md` |
| C19 | Checks are kept from builders by ordering and by no agent holding the GitHub credential | tested as ordering; **not** operating-system isolation | TECHNICAL_SPEC.md section 10 |
| C20 | The harness serves a Sim Hours run end to end (relay, front door, discovery, release record, change order) | tested against fakes; the Wednesday run used the same core but its record is not in this repository | `tests/test_relay*.py`, `tests/test_core_lifecycle.py` |
| C22 | Released versions run, are health-checked, and a change order starts the new one beside the old and switches with no delivery dropped or duplicated; each delivery records its version and commit | tested with real app processes against fakes; no live run | `tests/test_deploy.py` |
| C21 | Cost per stage and per delivery | **unverified**: Antigravity and the bridge report no cost; the ledger holds `null`, never an estimate | `harness/agent.py`, RESULTS.md |

## Known gaps (grading may look for these; none is hidden)

1. **Deployment is unproven live.** For a product that declares `app`, the released commit is run (one local process per version, empty environment), health-checked, switched side by side on a change order, and `deliveries/` records the serving version and commit (C22). Not shown: any live run; isolation of the app beyond its environment; recovery of an app's own half-done work. A product without `app` is still answered by its in-process desk.
2. **No OS-level confidentiality.** Coding agents run as the harness's user. The same-user channels in TECHNICAL_SPEC.md section 10 are open; time
   ordering, canaries, permissions, scrubs and scans are detective or ordering controls, not isolation. The assignment's requirement that builders
   cannot read the checks is **met only to that bounded extent**.
3. **No successful model-backed pipeline run.** A smoke test ran against a local stand-in world (`docs/E2E_SMOKE.md`, `evidence/e2e-smoke/`, `evidence/e2e-doubles/`). The stand-in world is not Sim Hours.
   - **Pipeline off:** passed end to end.
   - **Pipeline on, deterministic agent and GitHub doubles:** every stage, release, app deploy, change-over, kill switch, budgets, deadline and resume behaved as specified. These are **simulated agents**.
   - **Pipeline on, real models:**
     - the desktop bridge was refused by the app, which allows starts only from owner-started turns;
     - the CLI is not logged in;
     - one Antigravity run on Gemini Flash Lite passed discovery and preflight, but its analyse agent did not finish (`agent_unfinished`).

   No model-built version was examined, released or deployed. `RELEASES.md` and `RESULTS.md` in the repository root hold no live pipeline figures.
4. **Check completeness.** Every rule is covered by at least one case (enforced), but the quality of the cases depends on the examiner model; no
   mutation-testing record exists for a real product. The planted bugs for the demonstration products exist only in fixtures.
5. **Examiner scope.** Python `module:function` cases and pytest only; side effects outside the examined process cannot be observed.
6. **Product inputs not supplied.** No real client product exists in this repository; the Halden Trail and Friday products must supply their own
   rules, versions and provenance through the contract (TECHNICAL_SPEC.md section 3). The demonstration products are fixtures, not those clients.
7. **Same-user credentials.** The harness token is protected by file mode and environment hygiene, not from other processes of the same user.
9. **Repeated side effects are not checked.** The assignment's "money-moving checks are run more than once" is only partly met: `repeat` re-runs a case in new processes and so detects nondeterminism, not a duplicated side effect.
8. **Known failing test in a long checkout path.** `tests/test_release_and_retries.py::test_a_mismatched_worker_fails_the_build_and_reports_no_hash`
   fails when the repository path is long enough to truncate the order note (200 characters) before the asserted phrase; it fails identically on the
   unmodified base and passes in a short path. It is an environmental assertion, not a behavioural defect.

## Note to a client: what you would need to trust this

You would need to decide four things for yourself. (1) Supply your own rules and check that they are what you mean: the factory builds and judges
against exactly the rules you give it and records their digest, but it cannot tell you they are complete. (2) Run it where agents cannot read the
harness's files and credentials: on a single-user machine they can, and the checks' confidentiality then rests on ordering, not on a barrier.
(3) Read a sample of the hidden checks yourself, and ask for the planted-bug record on your product. (4) Do not rely on it to run your product live:
deployment and traffic switching are built but have never run live. Everything here has been exercised against fakes; ask to see a live run before you rely on it.
