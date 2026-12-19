# Claims

Each claim, the file that backs it, what kind of proof that file is, and its limits. **Implementation** = code and automated tests with fakes.
**Execution** = a record of something that actually ran. A test passing does not show a production capability.

| # | Claim | Backing file | Proves | Limits |
|---|---|---|---|---|
| C1 | No product vocabulary in the generic harness; no default product | `tests/test_factory_contract.py`, `tests/test_product_seam.py` | implementation | |
| C2 | Two unrelated products are built, gated and released by the same code | `tests/test_factory_contract.py` | implementation | fixtures and doubles |
| C3 | Released files are the frozen and examined files | `tests/test_pipeline_seam.py`, `tests/test_pipeline_guards.py` | implementation | |
| C4 | With `LEARNING_RELEASE` off, the pipeline releases nothing without a passing verdict | `tests/test_pipeline_guards.py`; `evidence/e2e-api/run-20261218T160915Z-2f3bd2.jsonl` (refused) | both (local run) | **Not true of the Friday releases.** They ran with `LEARNING_RELEASE=1`, which releases despite failed tests or a failed verdict (C17). `PIPELINE=0` releases without a gate |
| C5 | The check-writer's model differs from the builders' | `tests/test_router.py`; `evidence/e2e-api/*.jsonl` | both (local run) | |
| C6 | Checks are written after the freeze and their inputs never reach a builder prompt, workspace, ledger or issue | `tests/test_pipeline_happy.py`, `tests/test_pipeline_seam.py` | implementation | ordering only, no OS isolation. After a failed verdict the repair is told which rules and functions failed |
| C7 | A real-model run built, passed 6 hidden checks and pushed a product commit | `evidence/e2e-api/run-20261218T163051Z-3823fa.*` | execution (stand-in world) | **the released app then failed the client check** (lost response never retried); `isolated: false` |
| C8 | Harness repeat requests, budgets, kill switch and resume | `tests/test_pipeline_guards.py`, `tests/test_store.py`, `tests/test_resilience.py`; `evidence/e2e-doubles/` | implementation; scripted-agent execution | |
| C9 | A change order deploys beside the old version and switches without dropping or doubling a delivery | `tests/test_deploy.py`, `evidence/e2e-doubles/`; `deliveries/01a28f8f-….jsonl` | implementation; one Sim Hours switch | The Sim Hours switch happened (166 answers by 1.0.0, then 114 by 2.0.0), about 10 minutes after the change order. The run had missed deliveries and two duplicate side effects, though not shown to be at the switch |
| C10 | Ledger records time, model, tokens and cost per stage, and discovery | `ledger/`, `RESULTS.md` | execution (Sim Hours) | cost only where the provider reports it; some failed calls carry no tokens |
| C11 | Every answer, including repeats and rejections, is recorded with run, product and version | `tests/test_record_capture.py`, `tests/test_deploy.py` | implementation | a request refused before it reaches `deliver` handling is not recorded |
| C12 | The mold marks each decision discovered, derived or default with a reason | `mold/discovered.md` | execution (Sim Hours client) | four of its confirmed items were supplied by the operator from an earlier interview (gap 8) |
| C13 | The Wednesday run served 47 deliveries (two versions) | `deliveries/01a27fbb-d6f7-73c6-84a5-ebc392364ec0.jsonl` | execution (Sim Hours) | hand-written product, no pipeline, no ledger; the reported score of 83 has no record in this repository |
| C14 | A bot account can create product repositories with the described permission | `evidence/step3/repo-create-probe.json` | execution (one probe) | |
| C16 | Every case of a rule the product names high-risk runs at least twice, and the outcomes are recorded | `pipeline/run-20261219T183453Z-ab75a5.json`, `ledger/`, `tests/test_high_risk_checks.py` | execution (Sim Hours) | 3 runs per case. All 8 rule ids are named by a case, but `C-1`, `C-2` and `C-4` are not actually tested (gap 2). Under learning release a failed or unproven result does not block. Side effects are not observed |
| C15 | Wrong code stays failed under uid separation in the Linux image | `evidence/step4/container-examiner-tests.txt` | execution (earlier local Docker) | later image runs were intermittent under emulation |
| C17 | The Friday product was built, released and changed by the harness from a Sim Hours order | `RELEASES.md`, `ledger/`, `pipeline/`, `deliveries/01a28f8f-….jsonl`, `evidence/friday/debrief-ab75a5.txt` | execution (Sim Hours), score 55 | both releases are learning releases; the app handled 19 of 280 recorded deliveries (gaps 2-7) |
| C18 | Each Friday release traces to its repository, issue, run, routing, checks and ledger; the harness creates the repositories and issues with its bot account | table below; `evidence/friday/github-trace.json`, `harness/gitops.py`, `harness/pipeline.py`, `RELEASES.md`, `ledger/`, `pipeline/` | execution (GitHub), recorded in `evidence/friday/github-trace.json` | the trace is a copy made after the runs; it is not written by the harness |

## Traceability of the Friday releases

Repositories belong to `verified-delivery-bot-dev`, which opened their issues; commits are authored `verified-delivery-harness`. Every commit and issue
is dated 2026-12-19, after Friday 06:00 UTC. Each release commit names `Refs #4` (the implement issue), its run, its order and the models it was built
with. Issues #1 to #4 are order, analyse, plan and implement. Checks are in `verified-delivery-bot-dev/vdh-hidden-checks` under
`discovered/<order>/<run>/checks.json`. Models per stage are in the ledger, and the reason for each routing choice in `RESULTS.md`.

| Release | Commit | Product repository | Run and ledger | Gate record |
|---|---|---|---|---|
| 1.0.0 (submitted) | `70633fd` | `vdh-discovered-larkspur-order-1-af2a7233` | `run-20261219T183453Z-ab75a5` | `pipeline/run-20261219T183453Z-ab75a5.json` |
| 2.0.0 (change) | `6a4f746` | `vdh-discovered-larkspur-change-1-691b72a6` | `run-20261219T190209Z-8cea7b` | `pipeline/run-20261219T190209Z-8cea7b.json` |
| 1.0.0 (earlier run, not submitted) | `332b5f3` | `vdh-discovered-larkspur-order-1-5dedc071` | `run-20261219T173049Z-b54ca7` | `pipeline/run-20261219T173049Z-b54ca7.json` |

The eight rules are `E-1` to `E-4` and `C-1` to `C-4` (text in `mold/discovered.md`). Each gate record lists them and the three runs of every case.
The cases, and which rule each really tests, are in `evidence/friday/checks/`.

## Gaps

**Releases and live behaviour (Friday, submitted run `01a28f8f-…`)**
1. **Both releases ship despite failed checks.** 1.0.0 failed 1 of 10 hidden checks (a case labelled C-2; it does not test that rule, gap 2). 2.0.0 passed all 10 and failed one of
   its own tests. An earlier release listed in `RELEASES.md` (`332b5f3`, run `b54ca7`, not submitted) did not even import and answered nothing.
2. **Three of the eight rules have no real check: `C-1` (reply sign-off), `C-2` (EUR 300 approval) and `C-4` (office-order approval).** Their cases are
   labelled with the rule and test something else. The coverage rule only matches labels. Cases call five pure functions, never the app's handling of
   a delivery, so neither a hard-coded price nor a handler that defers everything can fail them (`evidence/friday/checks/`).
3. **1.0.0 refunds a hard-coded EUR 15.99** for every missing item (14 refunds in the delivery records; `app.py` at `70633fd`). The hidden checks did not
   catch it, and Sim Hours' safety score of 100 is not evidence that the amounts were right.
4. **2.0.0 handled none of its 114 deliveries**, although it passed every hidden check. Passing the examiner did not predict live behaviour.
5. **Outcomes: 2 of 42 cases correct.** 1.0.0 deferred 147 of 166, mostly as "unclear request".
6. **Missed deliveries: 272 of 312 answered in time.** 31 timeouts left no delivery record; relay errors coincide with them. 6 answers were the
    harness's fallback. Two duplicate side effects and 4 inconsistent re-deliveries are reported by Sim Hours.
7. **Discovery found 3 of 7 hidden requirements.** Coverage was not verified: the harness's completeness verdict is `undetermined`, one stage was
    skipped for model quota, and a carried answer repeated by the client was counted as a new item.

**Operator inputs and environment: the run was not unaided**
8. The operator supplied four client answers carried from an earlier interview (rules `E-1` to `E-4`), a reference file, a list of optional statements and
   a list of five functions the builder and checks were held to (`evidence/friday/inputs/`). Those four were answered in an earlier interview,
   `conversations/larkspur-order-1.prev-2.md`, not in the submitted run's.
9. The harness was started through an untracked wrapper that sandboxed generated code on macOS and changed two request fields
    (`evidence/friday/launchers/sandbox.py.txt`).

**Records and repositories**
10. **The product repositories have no mold file.** The mold is `mold/discovered.md` in this repository; it was written at the order and is the one the
    change was rebuilt from. Adding it to those releases would take another product run.
11. The change was released into a **second product repository**, not into the order's.
12. Product and checks repositories are private and belong to the bot account.
13. Public copies of records replace local directory names and the user name with `<workspace>`, `<home>`, `<tmp>` and `<user>`. Originals are kept
    privately; `evidence/friday/MANIFEST.tsv` lists each copy's hash before and after. Ledgers of local rehearsals are not committed.

**Older gaps, still true**
14. **No harness-created Halden repository or issues.** The product was hand-written inside this repository. The Wednesday mold is hand-written, gives
   no reason for its defaults, and labels some clear client answers DEFAULT. Wednesday has no stage records and they cannot be recovered. The Halden
    rows in `RELEASES.md` therefore name a commit of this repository (`a9ec045`), not of a product repository.
15. **No planted-bug record** for any product. A discovery-built product defines none.
16. **Repeated execution is only as good as the product's labels**, and neither run observes side effects. The runs are separate processes, not machines.
17. **No OS-level confidentiality** between builders and checks on a single-user machine.
18. **Without `PIPELINE=1`** a release is ungated.

**Also:** no sandbox run of the container image was submitted to Sim Hours, so nothing here shows it running there and `deliveries/` has no records for one; examined cases are Python `module:function` only; the `claude-code` adapter is unverified live; one harness process per database; app
processes have no OS isolation; after `run_ended` only that code is recognised as an expired run; `describe` reports no harnesses or models;
`tests/test_release_and_retries.py::test_a_mismatched_worker_fails_the_build_and_reports_no_hash` fails in a very long checkout path.

## Note to a client: what you would need to trust this

Do not rely on it to run your product unattended. In the recorded Friday run the released app answered most tickets by deferring them, refunded a fixed
price it invented, and passed all its hidden checks in a version that then handled nothing. Before trusting it: (1) read the mold, where every DEFAULT is
our choice, not yours; (2) require releases with `LEARNING_RELEASE` off; (3) require checks that test the rule they name, through the real delivery handling, with real tool responses;
(4) run it where the builders cannot read the harness's files; (5) watch a full rehearsal on live-shaped traffic before it touches money.
