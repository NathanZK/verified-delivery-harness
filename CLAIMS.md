# Claims

Each claim, the file that backs it, what kind of proof that file is, and its limits. **Implementation** = code and automated tests with fakes.
**Execution** = a record of something that actually ran. A test passing does not show a production capability.

| # | Claim | Backing file | Proves | Limits |
|---|---|---|---|---|
| C1 | No product vocabulary in the generic harness; no default product | `tests/test_factory_contract.py`, `tests/test_product_seam.py` | implementation | |
| C2 | Two unrelated products are built, gated and released by the same code | `tests/test_factory_contract.py` | implementation | fixtures and doubles |
| C3 | Released files are the frozen and examined files | `tests/test_pipeline_seam.py`, `tests/test_pipeline_guards.py` | implementation | |
| C4 | Nothing releases through the pipeline without a passing verdict | `tests/test_pipeline_guards.py`; `evidence/e2e-api/run-20261218T160915Z-2f3bd2.jsonl` (refused) | both (local run) | `PIPELINE=0` releases without a gate |
| C5 | The check-writer's model differs from the builders' | `tests/test_router.py`; `evidence/e2e-api/*.jsonl` | both (local run) | |
| C6 | Checks are written after the freeze and never reach a builder prompt, workspace, ledger or issue | `tests/test_pipeline_happy.py`, `tests/test_pipeline_seam.py` | implementation | ordering only, no OS isolation |
| C7 | A real-model run built, passed 6 hidden checks and pushed a product commit | `evidence/e2e-api/run-20261218T163051Z-3823fa.*` | execution (stand-in world) | **the released app then failed the client check** (lost response never retried); `isolated: false` |
| C8 | Harness repeat requests, budgets, kill switch and resume | `tests/test_pipeline_guards.py`, `tests/test_store.py`, `tests/test_resilience.py`; `evidence/e2e-doubles/` | implementation; scripted-agent execution | |
| C9 | A change order deploys beside the old version and switches without dropping or doubling a delivery | `tests/test_deploy.py`, `evidence/e2e-doubles/` | implementation; scripted-agent execution | never run on Sim Hours; the one real-model change order was refused (`bad_checks`) |
| C10 | Ledger records time, model, tokens and cost per stage, and discovery | `tests/test_record_capture.py`, `tests/test_pipeline_happy.py` | implementation | no run has produced these records yet; older ledgers lack several fields |
| C11 | Every answer, including repeats and rejections, is recorded with run, product and version | `tests/test_record_capture.py`, `tests/test_deploy.py` | implementation | a request refused before it reaches `deliver` handling is not recorded |
| C12 | The mold marks each decision discovered, derived or default with a reason | `tests/test_record_capture.py`; `evidence/discovery-run/mold.md` | implementation (scripted example) | no real client has been interviewed by this version |
| C13 | The Wednesday run served 47 deliveries (two versions) | `deliveries/01a27fbb-d6f7-73c6-84a5-ebc392364ec0.jsonl` | execution (Sim Hours) | hand-written product, no pipeline, no ledger; the reported score of 83 has no record in this repository |
| C14 | A bot account can create product repositories with the described permission | `evidence/step3/repo-create-probe.json` | execution (one probe) | |
| C16 | Every case of a rule the product names high-risk runs at least twice, separately, and release needs both passes on record | `harness/examiner.py`, `harness/pipeline.py`, `tests/test_high_risk_checks.py` | implementation | the product chooses the rules; a discovered product names all; no run has produced this record yet; separate processes on one machine, side effects not observed |
| C15 | Wrong code stays failed under uid separation in the Linux image | `evidence/step4/container-examiner-tests.txt` | execution (earlier local Docker) | later image runs were intermittent under emulation |

## Gaps

**From the previous audit, and still true:**
1. **Wednesday has no stage records.** No ledger, cost, or timing for any stage; this cannot be recovered.
2. **No harness-created Halden repository or issues.** The product was hand-written inside this repository. The Wednesday mold is hand-written, gives
   no reason for its defaults, and labels some clear client answers DEFAULT.
3. **No Sim Hours run of the pipeline** has been recorded.
4. **No planted-bug record** for any product exists. The report runs for products that define planted bugs (the fixtures), or by hand with
   `scripts/planted.py`; a discovery-built product defines none.
5. **Repeated execution is only as good as the product's labels.** A hand-written product that omits `high_risk` gets no forced repeat, the factory
   cannot tell that a rule moves money, and neither run observes side effects. The runs are separate processes, not separate machines: code that
   writes outside its own directory (for example to `/tmp`) can see that file on the second run.
6. **No OS-level confidentiality** between builders and checks on a single-user machine.
7. **Without `PIPELINE=1`** a release is ungated.

**Also:** examined cases are Python `module:function` only; the `claude-code` adapter is unverified live; one harness process per database; app
processes have no OS isolation; after `run_ended` only that code is recognised as an expired run; `describe` reports no harnesses or models;
`tests/test_release_and_retries.py::test_a_mismatched_worker_fails_the_build_and_reports_no_hash` fails in a very long checkout path.

## Note to a client: what you would need to trust this

Do not rely on it to run your product unattended yet. (1) Read your mold: every line marked DEFAULT is our choice, not yours. (2) The factory judges
against those rules and nothing else; it cannot tell you they are complete. (3) Ask to see the hidden checks for your money rules, how many times they
ran, and whether they catch deliberately planted bugs. (4) Run it where the builders cannot read the harness's files. (5) Ask to see a recorded live run
on your own case: the one local real-model release passed its hidden checks and still lost a credit that it should have retried.
