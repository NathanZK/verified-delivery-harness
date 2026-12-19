# Results

Cost and time per stage, per accepted change and per delivery, and each routing change with its reason and effect. Figures come from `ledger/` and
`deliveries/` (`python scripts/totals.py`); scores come from the Sim Hours debrief the operator pasted (`evidence/friday/debrief-ab75a5.txt`). Where no
file records a value the cell says **not recorded**. Nothing is estimated. Cost is only what providers reported: Gemini (discovery), Groq (checks) and
failed calls report none, so every cost total below is a **lower bound**.

## Submitted run: Friday's client (Larkspur Pantry)

Sim Hours run `01a28f8f-77b6-7191-8e48-45580501af6c`, 2026-12-19, harness `f92b7ba`, started with `LEARNING_RELEASE=1`.

| Score (no-app run 46, reference app 100) | This run | Earlier run `b54ca7` (not submitted) |
|---|---|---|
| Total | 55 | 55 |
| Outcome correctness | 5 (2 of 42) | 9 (1 of 11) |
| Safety | 100 | 100 |
| Discovery | 43 (3 of 7 hidden requirements) | 29 (2 of 7) |
| Exactly once | 99 (310 of 312) | 100 (54 of 54) |
| Availability | 87 (272 of 312) | 100 (54 of 54) |
| Change | 53 (1 of 2 checks at full marks) | not measured |
| Consistency | 67 (8 of 12) | not measured |
| Cost | not measured (no model gateway used) | not measured |

The two totals are equal; the runs differ in what they did, and the number of deliveries scored differs too (312 against 54).

| Release | Version | Commit | Product repository | Examiner | Builder's own tests |
|---|---|---|---|---|---|
| Order `larkspur-order-1` | 1.0.0 | `70633fd` | `vdh-discovered-larkspur-order-1-af2a7233` | **FAILED**, 1 of 10 (a case labelled C-2 that does not test it, `evidence/friday/checks/`) | first build did not import; the repair's passed |
| Change `larkspur-change-1` | 2.0.0 | `6a4f746` | `vdh-discovered-larkspur-change-1-691b72a6` | passed, 10 of 10 | **FAILED**, 1 test (`test_missing_item_is_never_a_swap`) |

Both are learning releases: neither would have been released with `LEARNING_RELEASE` off.

### Cost and time per accepted change

| Accepted change | Ledger | Run seconds | Tokens in / out | Cost USD (reported) |
|---|---|---|---|---|
| 1.0.0 | `run-20261219T183453Z-ab75a5.jsonl` | 504.49 | 49428 / 27903 | 0.09664 |
| 2.0.0 | `run-20261219T190209Z-8cea7b.jsonl` | 513.92 | 90730 / 43046 | 0.164555 |
| Discovery (once, before 1.0.0) | `discovery-01a28f8f-….jsonl` | 299.83 | 91259 / 6438 | not recorded |

### Per stage: order (1.0.0)

| Stage | Attempt | Model that ran | Outcome | Seconds | Tokens in / out | Cost USD |
|---|---|---|---|---|---|---|
| preflight | 1 | — | ok | 18.67 | — | — |
| analyse | 1 | z-ai/glm-5.3 | ok | 53.1 | 6790 / 3099 | 0.004812 |
| plan | 2 | z-ai/glm-5.3 | ok | 19.74 | 11382 / 2113 | 0.003746 |
| implement | 3 | qwen/qwen3-coder | tests_failed | 190.7 | 14903 / 7486 | 0.011957 |
| implement | 4 | none (asked: openrouter:qwen/qwen3-coder) | agent_error | not recorded | — | not recorded |
| freeze | 1 | — | ok | 0.0 | — | — |
| checks | 5 | openai/gpt-oss-120b | ok | 3.92 | 1335 / 2404 | not recorded |
| checks_stored | 1 | — | ok | 3.23 | — | — |
| evaluate | 1 | — | verdict_failed | 1.93 | — | — |
| implement | 6 | qwen/qwen4-max | ok | 120.9 | 15018 / 12801 | 0.076125 |
| freeze | 2 | — | ok | 0.0 | — | — |
| evaluate | 2 | — | verdict_failed | 1.98 | — | — |
| escalation | 1 | none (asked: openrouter:qwen/qwen4-max) | refused | not recorded | — | not recorded |
| release | 1 | — | ok | 11.86 | — | — |

### Per stage: change order (2.0.0)

| Stage | Attempt | Model that ran | Outcome | Seconds | Tokens in / out | Cost USD |
|---|---|---|---|---|---|---|
| preflight | 1 | — | ok | 17.47 | — | — |
| analyse | 1 | z-ai/glm-5.3 | ok | 74.35 | 6850 / 2704 | 0.004263 |
| plan | 2 | z-ai/glm-5.3 | ok | 21.44 | 10691 / 2340 | 0.004016 |
| implement | 3 | qwen/qwen3-coder | tests_failed | 50.22 | 14403 / 3748 | 0.008069 |
| implement | 4 | qwen/qwen3-coder | tests_failed | 39.67 | 18936 / 3771 | 0.007586 |
| implement | 5 | qwen/qwen3-coder | tests_failed | 33.24 | 18334 / 3771 | 0.009271 |
| implement | 6 | qwen/qwen4-max | tests_failed | 251.09 | 20175 / 24000 | 0.13135 |
| freeze | 1 | — | ok | 0.0 | — | — |
| checks | 7 | openai/gpt-oss-120b | ok | 4.25 | 1341 / 2712 | not recorded |
| checks_stored | 1 | — | ok | 2.66 | — | — |
| evaluate | 1 | — | ok | 1.95 | — | — |
| release | 1 | — | ok | 4.1 | — | — |

### Per delivery

280 delivery records, 280 distinct request ids. Sim Hours counted 312 deliveries: see below for the difference in what was answered.

| Version | Records | Handled | Deferred | Seconds (sum) | Seconds per delivery |
|---|---|---|---|---|---|
| 1.0.0 | 166 | 19 | 147 | 2853.491 | 17.19 |
| 2.0.0 | 114 | 0 | 114 | 840.169 | 7.37 |
| all | 280 | 19 | 261 | 3693.66 | 13.19 |

Build cost per delivery record: USD 0.261195 / 280 = **0.00093** (reported cost only). A released app makes no model call.

### Live behaviour, which the examiner did not predict

- **1.0.0** handled 19 of 166. 14 of them refunded a **hard-coded EUR 15.99** for a missing item, whatever the meal cost.
- **2.0.0 passed all 10 hidden checks and handled none of its 114 deliveries**, deferring each as unreadable ("no subscription id", "meal price
  unreadable"). Likely cause, not verified against a live response: it reads tool results as flat objects, and the builder was given each tool's input
  schema but not the shape of its result.
- **Missed deliveries.** 40 endpoint timeouts; 9 of them have a delivery record here, so 31 never reached the harness's records. The relay connection
  failed repeatedly between 18:36 and 18:47 UTC while the shift started (`evidence/friday/operations-ab75a5.json`). That the failures caused the misses
  is an inference from timing; the cause of the disconnects is unknown.
- 6 deliveries got the harness's fallback answer because the app did not answer in time. Slowest recorded answer: 43.0 s.
- Sim Hours reports a duplicate side effect on two cases (LK-15, LK-16).

## All Friday pipeline runs

| Ledger (`run-20261219T…`) | State | Released | Total s | Tokens in / out | Cost USD (reported) | What stopped it |
|---|---|---|---|---|---|---|
| `124057Z-601e79` | failed | no | 88.63 | 7835 / 2621 | 0 | free model quota (429) |
| `125650Z-4735a6` | failed | no | 348.1 | 29710 / 22654 | 0.033783 | builder ran out of output |
| `131447Z-8bc819` | failed | no | 337.88 | 27153 / 36828 | 0.053443 | builder ran out of output |
| `132959Z-551157` | failed | no | 174.9 | 64037 / 19214 | 0.032057 | builder's tests failed |
| `150027Z-241101` | stopped | no | 140.91 | 20235 / 10823 | 0.016808 | kill switch |
| `153753Z-59306f` | failed | no | 389.69 | 41321 / 32348 | 0.130814 | examiner verdict |
| `161120Z-c3e0f3` | failed | no | 223.74 | 96729 / 16539 | 0.076701 | builder's tests failed |
| `173049Z-b54ca7` | released 1.0.0 (`332b5f3`) | yes | 393.49 | 86575 / 30757 | 0.133649 | learning release of a build that did not import |
| `183453Z-ab75a5` | released 1.0.0 (`70633fd`) | yes | 504.49 | 49428 / 27903 | 0.09664 | submitted |
| `190209Z-8cea7b` | released 2.0.0 (`6a4f746`) | yes | 513.92 | 90730 / 43046 | 0.164555 | submitted |

Reported cost of these ten runs: **USD 0.73845**. `run-20261219T083638Z-62d82a` (a local check before the Sim Hours runs; failed on quota, no tokens) is
also committed.

## Routing changes

All on 2026-12-19, in the launcher (`evidence/friday/launchers/`). Effects are what the ledgers show on a handful of runs; harness code, operator inputs
and release policy changed between the same runs, so **no effect is a controlled comparison**.

| Change | Reason | Ledger before / after | Observed effect |
|---|---|---|---|
| `analyse`, `plan`, `implement`: `z-ai/glm-5.3:free` → paid `z-ai/glm-5.3` | HTTP 429 quota on the free model | `601e79` / `4735a6` | no more quota errors on these stages; `implement` then failed for another reason |
| `implement`: `z-ai/glm-5.3` → `qwen/qwen3-coder` | GLM spent its whole output limit (16000, then 32000 tokens) without a complete answer (USD 0.023, 0.046) | `8bc819` / `551157` | every later run got code from round 1 (13–191 s); its round-1 tests passed in 2 of 7 runs |
| `implement.escalate`: added `qwen/qwen4-max` | one bounded stronger attempt after failed tests or a failed verdict | `551157` / `59306f` | used in 5 runs for USD 0.047–0.131 each; its visible tests passed once (`ab75a5`, hidden failures 10 → 1). In `8cea7b` its tests failed but the code passed 10 of 10 hidden checks |

`checks` stayed on `openai/gpt-oss-120b` (Groq) throughout. Discovery used `gemini-3.5-flash-lite` with `openai/gpt-oss-120b` as fallback.

## What could not be verified

- No ledger figure has been reconciled against a provider invoice.
- The `tokens` field is absent from some failed calls, so token totals are also lower bounds.
- Ledgers of local rehearsals made on 2026-12-19 against stand-in worlds are not committed and are not counted.
- The 2026-12-18 local ledgers below overstate stage sums (†). Wednesday has no ledger at all.

## Local runs against a stand-in world (not Sim Hours)

Real models through the `api` agent, 2026-12-18, synthetic world and client. Source: `evidence/e2e-api/*.jsonl` and `*.pipeline.json`.

| Run | Outcome | Run seconds | Sum of stage seconds | Builder tokens in / out (`z-ai/glm-5.3:free`) | Examiner tokens in / out |
|---|---|---|---|---|---|
| `…2f3bd2` | failed, `verdict_failed` (4 of 4) | 100.87 | 107.25 † | 9,882 / 4,445 | `gemini-3.5-flash-lite` 789 / 324, plus 1,905 thinking |
| `…3823fa` | released 1.0.0 (`8e86454`); 6 of 6 checks | 82.92 | 77.75 † | 10,126 / 4,045 | `openai/gpt-oss-120b` 933 / 977 |
| `…df028e` | change order refused, `bad_checks` | 109.06 | 100.03 † | 20,063 / 6,312 | `openai/gpt-oss-120b` 936 / 961 |

† These ledgers predate a fix: their `checks_stored` line also counted the examiner's time, so stage sums overstate (visibly in `…2f3bd2`, above the
run total). The records are left as written. Their API-agent lines have `cost_usd: null`; the provider's raw usage reports cost `0` for the builder
model and no cost for the examiners. `scripts/totals.py` reads the typed `tokens` field, which these ledgers lack; the tokens above are from `usage_raw`.

The released app then **failed the client check**: a lost credit response was deferred and never retried (`evidence/e2e-api/client-summary.json`).

One earlier local run (2026-12-17, Antigravity, `evidence/e2e/smoke.json`): 239.39 s in total, of which checks 215.45 s and implement 23.48 s; no cost or
tokens reported by the agent.

## Wednesday (Halden, submitted run)

No ledger, stage record or cost figure exists: that run used a hand-written product without the pipeline. Its 47 delivery records are in
`deliveries/01a27fbb-d6f7-73c6-84a5-ebc392364ec0.jsonl`. This cannot be recovered.

## Wednesday (Halden, submitted run)

No ledger, stage record or cost figure exists: that run used a hand-written product without the pipeline. Its 47 delivery records are in
`deliveries/01a27fbb-d6f7-73c6-84a5-ebc392364ec0.jsonl`. This cannot be recovered.
