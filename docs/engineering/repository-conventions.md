# Repository conventions

This document records the defaults that issues, pull requests, and reviews in
this repository rely on. It is intentionally short: it records defaults, not a
full contribution policy. The design rules in the [README](../../README.md) are
invariants; a change that relaxes one must say so explicitly in its issue.

## Repository structure and boundaries

- **Reusable harness:** the modules directly under `harness/` (transport,
  front door, store, world client, evidence, discovery). They talk to a
  product object and never import a product package.
- **Product:** a product is loaded by name (`HARNESS_PRODUCT=module:Class`,
  see `harness/product.py`); the harness never imports a product package
  directly. Product rules do not move into the reusable modules, and reusable
  modules do not grow product-specific branches. The stand-in demo product
  lives under `demo/`, outside `harness/`.
- **External boundary:** world tool calls, error classification and retries go
  through one client, `harness/world.py`; the factory contract is described in
  [TECHNICAL_SPEC.md](../../TECHNICAL_SPEC.md).
- **Tests:** `tests/`, with the in-memory world in `tests/fakes.py` and
  captured real responses and tool schemas in `tests/fixtures/`.
- **Local only, never committed:** secrets (`.env`; `.env.example` is the
  tracked template), runtime state (`data/`, `*.db`), and planning artifacts
  (`docs/staging/`, `docs/issues/`). These are git-ignored.

## Persistent state

`data/harness.db` is not a cache. It holds request and webhook dedupe records,
write-ahead rows for external effects, operation claims, and the policy
schedule. Deleting or rewriting it can cause an effect to be repeated.

- Tables are created with `CREATE TABLE IF NOT EXISTS`, which does not change
  an existing table. A schema change must keep an existing database usable,
  or the issue must state that state is reset and when.
- Never reset state during a live run.

## Issues, plans, and pull requests

Responsibilities are layered so that each artifact stays short:

- **Issue** ([template](../../.github/ISSUE_TEMPLATE/product-issue.md)):
  defines *what* and *why*: the problem, the goal, scope, invariants,
  concrete failure modes, observable acceptance criteria, and the evidence
  needed to close it. It does not prescribe internal architecture or test
  step sequences; suggestions go under the optional, non-binding
  implementation notes.
- **Spec and plan** (optional): when a change needs a technical design or a
  task breakdown, write it under `docs/staging/`. It is local working
  material and is not part of the pull request.
- **Pull request** ([template](../../.github/PULL_REQUEST_TEMPLATE.md)):
  states what changed, why, and how it was verified, in prose that can be
  understood without opening the issue.

## Scope control

Approved issue scope and these conventions take precedence over workflow
defaults. Do not create documentation, changelogs, or other artifacts solely
to satisfy a workflow unless the issue or an existing convention calls for
them. Do not mix unrelated changes into a branch.

If work added during a task turns out to be out of scope, remove it from that
change set. If it is already committed, amend or squash where practical
rather than leaving a standalone cleanup commit.

## Verification and evidence

### Evidence doctrine

- **Self-reports are not evidence.** "Passed" or "verified manually" is a
  claim. Review needs inspectable evidence: test runs, command output, stored
  diagnostics, or traces.
- **Behavioral tests.** Tests exercise the intended behavior through the code
  under test. They do not merely assert the implementation's own output, and
  they do not mock away the unit being tested.
- **Fakes are not the world.** The tests never contact Sim Hours. `tests/fakes.py`
  validates every call against captured real tool schemas, but passing against
  a fake shows only that the code matches what was captured. Behavior that
  depends on the live world needs evidence from a real run, or must be stated
  as unverified.
- **Attributable evidence.** Evidence identifies the revision it was produced
  from, and any fakes, fixtures, or limitations involved.

### Risk-informed verification

Verification effort scales with the change's risk and failure modes:

- **Routine changes:** `python -m pytest`, or a narrower selection such as
  `python -m pytest tests/test_store.py`. No linter, formatter, or type checker
  is configured.
- **Retries, duplicates, and restarts:** use the failure injection in
  `tests/fakes.py` ("503", "lost", "drop", "refuse"), duplicate deliveries, and
  a store reopened on the same database file to show that an effect happens
  exactly once.
- **External shapes:** add or update a captured fixture in `tests/fixtures/`
  from a real response rather than hand-writing the shape you expect.
- **Money, approvals, and security boundaries:** test the exact boundary
  values and the rejection paths (for example, a bad signature or an amount
  just above a limit), not only the accepted case.
- **Live runs:** only by following [LIVE_RUNBOOK.md](../LIVE_RUNBOOK.md), one
  step at a time, with the owner's explicit go-ahead.
  `python scripts/diag.py` and `python scripts/trace.py <ticket_id>` print the
  stored diagnostics and a delivery's trace for use as evidence.

## Reliability and safety

- **Write before acting.** Every external mutation carries an idempotency key
  and is recorded in the store before it is performed, so a retry, a duplicate
  event, or a restart cannot repeat it.
- **Classify failures.** A call that is known not to have run may be retried.
  A refusal is final. A lost response may already have taken effect: resolve
  it only by resending with the same idempotency key or by reading the result
  back, and if neither can confirm it, leave it for review rather than report
  success.
- **Unknown is not success.** Record unrecognised input shapes as diagnostics
  instead of guessing. Hand cases that cannot be decided safely to a person.
- **Secrets.** Secrets come from the environment (locally, the git-ignored
  `.env`). Never commit them, log them, or write them to diagnostics or
  evidence unredacted.

## Documentation

- Comments explain why, not what.
- When a change closes or opens a known gap, update "Known gaps" in the
  [README](../../README.md).
- When an assumption about the world's tools or errors changes, update
  [TECHNICAL_SPEC.md](../../TECHNICAL_SPEC.md).

## Git and commits

- Keep each branch to one issue or one focused change, branched from the
  latest `main`.
- Each pull request is one squashed commit: squash before review, and
  keep it to one commit when updating it, so `main` gets one commit per
  pull request.
- Prefer commit messages of the form `type(scope): summary`, for example
  `fix(world): ...`, `feat(discovery): ...`, `test: ...`, `docs: ...`.
- Stage files explicitly. Never commit `.env`, `data/`, or local planning
  artifacts.
