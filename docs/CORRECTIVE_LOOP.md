# The corrective loop, and how it relates to loop engineering

**Question.** Anthropic's Claude Code team describes "loop engineering": agents repeating cycles of work until a stop condition is met, with
verification inside every cycle. Does this harness already have an equivalent corrective mechanism, and is anything worth adding?

**Answer.** The harness already implements the parts of that guidance that matter for an unattended factory, and in several places in a stricter
form than the guidance asks for. Two narrow gaps are real; neither justifies a new orchestration layer. Nothing was added for this comparison.

## Sources (Anthropic)

| Source | What it says that matters here |
|---|---|
| [Getting started with loops](https://claude.com/resources/articles/getting-started-with-loops) (Claude Code team, 30 Jun 2026) | A loop repeats work "until a stop condition is met"; goal loops suit verifiable exit criteria; a separate reviewer with fresh context is less biased; deterministic criteria beat judgement; cap the iterations |
| [Building agents with the Claude Agent SDK](https://claude.com/blog/building-agents-with-the-claude-agent-sdk) | The cycle is gather context, take action, verify work, repeat; rules-based checks first; LLM-as-judge is "generally not a very robust method" |
| [Building effective agents](https://www.anthropic.com/engineering/building-effective-agents) (Schluntz and Zhang 2024) | Ground truth from the environment at each step; evaluator-optimizer needs clear evaluation criteria; stop at a maximum number of iterations; pause for a human at checkpoints or blockers |
| [Effective harnesses for long-running agents](https://www.anthropic.com/engineering/effective-harnesses-for-long-running-agents) | State on disk (progress file, git, feature list), one feature at a time, no feature marked passing without end-to-end verification |

The phrase "loop engineering" is the Claude Code team's usage (2026); the 2024–25 posts describe the same idea as the agent loop and feedback loop.

## Comparison

| Loop-engineering element | This harness | Where | Verdict |
|---|---|---|---|
| Verify after acting, with ground truth | The harness itself re-runs the visible tests after every builder round; the builder's own claim of success is not read | `harness/build.py` | Present |
| Independent evaluator, fresh context | Hidden checks written by a different model (enforced on the model that actually ran), only after the builder's tree is frozen; each case runs in a new process; the harness computes the verdict | `harness/examiner.py`, `harness/router.py`, `harness/pipeline.py` | Present, stricter than the guidance (the evaluator cannot be the builder's model, and its content never reaches the builder) |
| Deterministic exit criteria over judgement | Release only on a passing verdict for the same tree digest and stored checks; every rule must have a check | `harness/pipeline.py` `_evaluate`, `_release` | Present |
| Stop conditions / iteration caps | `max_rounds` per stage, `BUDGET_AGENT_RUNS`, `BUDGET_SECONDS`, product constraints that can only tighten, a kill switch checked before every stage and agent run | `harness/pipeline.py`, TECHNICAL_SPEC §7 | Present |
| State that survives context loss | SQLite store (orders, steps, requests), JSONL ledger, resumable pipeline (`resume=True` repeats no finished step), restart recovery of orders, change orders and the live version | `harness/store.py`, `harness/pipeline.py`, `harness/core.py`, `harness/deploy.py` | Present |
| Guard against gaming the checks | Checks are not on disk or in a prompt while any builder session runs; planted-bug record shows whether the checks catch mutants | TECHNICAL_SPEC §6, §10 | Present (time ordering, not OS isolation; disclosed) |
| Human checkpoints at blockers | Unrecognised or unsafe cases go to a person (`with_person`), `failed`/`stopped` runs wait for an explicit resume, owner gates on GitHub writes and costly models | `harness/core.py`, `harness/pipeline.py`, README | Present |
| Feeding failures back into the next attempt | Within a stage: the failing visible-test output goes back to the builder in the next round. Across a failed verdict: the run ends `failed` and is not retried with the verdict's detail | `harness/build.py`; `harness/pipeline.py` | Deliberately partial (below) |
| Production failures become issues | Diagnostics and `deliveries/` are recorded; nothing turns them into issues for the next build | `harness/store.py` diag, `harness/evidence.py` | Gap (optional) |

## What is deliberately not closed

**A failed hidden-check verdict is not fed back to the builder.** Loop guidance would retry with the evaluator's feedback. Here that would turn
the hidden checks into a training signal the builder can fit, which is specification gaming. The builder therefore learns only from its visible tests; a failed verdict ends the run, and a person decides whether to
resume. This is a conscious trade of autonomy for the integrity of the gate.

## Gaps worth noting, not built

1. **Failures to issues (optional).** A small step would file a delivery error or a failed verdict as an issue in the
   product repository. Not built because it adds GitHub writes during live traffic.
2. **No cross-run learning.** Each order starts from its brief and discovery; a lesson from one run is not carried to the next except through the
   product's own rules.

## Evidence that the loop corrects in practice

`evidence/e2e-smoke/` holds the pipeline runs that ended without a release, each for a recorded reason:
- attempt 1: `orchestrator_lost`;
- attempt 2: stopped by the operator;
- attempts 3 and 4: `orchestrator_rejected` by the app;
- an Antigravity run stopped by the kill switch;
- a real Gemini Flash Lite run that ended `agent_unfinished` after the agent timeout.

`evidence/e2e-doubles/` shows, with **simulated agents**, the gate refusing a wrong build (`verdict_failed`), budget and deadline stops, and a resume after a crash.
