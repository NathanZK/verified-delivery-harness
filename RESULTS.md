# Results

Cost and time per stage, per accepted change and per delivery, and each routing change with its reason and effect. Every figure has a file behind it;
where none exists the cell says **not recorded**. Nothing is estimated. **No Sim Hours run has been recorded with a pipeline ledger yet.**

## Sim Hours run (to be filled from its records)

Fill from `python scripts/totals.py`, which reads `ledger/` and `deliveries/`. A run's total is its last summary line; stage seconds are counted once.

| Sim Hours run | Ledger | Stage | Model that ran | Seconds | Tokens in / out | Cost USD |
|---|---|---|---|---|---|---|
| *(no run yet)* | | | | | | |

| Accepted change (version) | Commit | Run seconds | Tokens in / out | Cost USD |
|---|---|---|---|---|
| *(no run yet)* | | | | |

| Deliveries | Served | Rejected | Repeat | Timeout | Seconds per delivery | Build cost ÷ deliveries |
|---|---|---|---|---|---|---|
| *(no run yet)* | | | | | | |

**What "cost per delivery" means here.** A released app has no model credentials and its desk makes no model call, so serving a delivery adds no model
cost. The per-delivery figure is the run's build cost divided by its distinct request ids (repeats and timeouts add lines, not deliveries); time per delivery is measured (`seconds` in the delivery record).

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

## Routing changes

No routing change has a measured before/after effect. The route differences between the runs above (examiner `gemini-3.5-flash-lite`, then
`openai/gpt-oss-120b`) changed at the same time as the product's rules, so no effect can be attributed to the model.

| Date | Change | Reason | Ledger before / after | Measured effect |
|---|---|---|---|---|
| *(none measured)* | | | | |
