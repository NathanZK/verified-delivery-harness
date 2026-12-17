---
name: Product issue
about: Minimal, reusable structure for a change to the delivery harness or a product it hosts
title: ""
labels: []
assignees: []
---

## Problem

What is broken, missing, risky, or friction-causing today, and why does it
matter now? Keep this to the observable symptom or gap and its consequence,
not a proposed solution.

## Goal

What should be true once this issue is done? Describe the desired outcome,
not the implementation.

## Scope

- In scope: <!-- the behavior, boundary, or component this issue changes -->
- Out of scope: <!-- related work that must not be done here, or "None" -->

## Constraints and invariants

- Behavior that must keep holding after this change (for example: an external
  effect must not repeat across retries, duplicate events, or restarts; a
  signature or authorization check must not be bypassed; an existing contract
  or architectural boundary must not be redesigned).
- Any other constraint this issue must respect (an external interface it must
  match, a dependency it must not add, an environment it must run in).

Include assumptions, dependencies, reproduction details, or exact
implementation paths only when materially relevant; do not prescribe a design
or file ownership merely to fill out the issue.

## Relevant failure modes

Where relevant, briefly describe each material, plausible failure mode: the
affected behavior, data, or invariant; the condition or mechanism that could
cause it; and the resulting failure or regression. Include the externally
visible consequence when one exists. A category label alone (such as
"concurrency" or "data integrity") is not a failure mode. For example: "The
same inbound event is delivered twice, both handlers observe that no effect
has been recorded, and the external action is performed twice."
If none are identified, write "None identified"; if an important mode is
uncertain, state what is uncertain rather than guessing. Do not invent
speculative risks or enumerate irrelevant categories. Any examples or cues
(such as retries and redelivery, restarts, persistence, external-service
errors or shape changes, secrets, or time) are optional prompts, not a
checklist. Do not use this section for acceptance criteria,
validation/testing, mitigations, or implementation steps.

## Acceptance criteria

- List observable, verifiable outcomes defining success. State what is checked,
  the relevant condition/state, and the expected result.
- State any essential task-specific verification methods (for example, a
  replay or restart test, a test that a forged or malformed input is rejected,
  or a run against the real external interface rather than only a fake).

## Implementation notes (optional, non-binding)

Suggestions, prior art, or known pitfalls. These are not acceptance criteria;
the implementer may choose a different approach that meets the criteria above.

## Validation and evidence

List applicable validation commands (or non-default/targeted checks). A passing
test suite does not by itself establish that every criterion has been
satisfied. Standard repository validation:

- `python -m pytest` (or narrower, targeted commands).

State the evidence needed to consider this done: for example, the specific
tests that cover each criterion, command output, or records or logs from a
real run. Where behavior depends on an external system, say whether evidence
from a fake is sufficient.
