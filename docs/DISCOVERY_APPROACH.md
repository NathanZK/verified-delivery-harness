# Requirements discovery: approach, evidence and limits

Issue [#22](https://github.com/NathanZK/verified-delivery-harness/issues/22). Research basis: [#18](https://github.com/NathanZK/verified-delivery-harness/issues/18),
[client-discovery-and-requirements-completeness.md](research/client-discovery-and-requirements-completeness.md). Code: `harness/discovery.py`,
`harness/requirements.py`, `harness/agent_model.py`.

## Where this stops: the human approval boundary

Discovery ends with a requirements record and a proposed specification (the mold). Nothing here approves, files or builds anything.

1. Discovery produces the requirements record and the proposed specification.
2. **Execution pauses for human review and approval.** A generated specification is never treated as approved.
3. A later, separate stage turns the *approved* specification into implementation issues. It is not part of #22 and does not exist yet.
4. **Execution pauses again** for human review of the generated issues.
5. Only after that approval may implementation proceed.

The pipeline (#20) consumes `rules` from a product; that seam is unchanged. A record's `judgement.verdict` is advice for the reviewer in step 2, not
approval: even `sufficient` means "nothing known is open", not "approved".

## The chosen approach

A ledger-first hybrid. The persisted ledger is the record, and the conversation fills it. This follows #18's recommendations 1 to 4, 7, 8 and 10 and the
amendments in its section 7 (an omission step before closure, a Delegated class), and deliberately selects no questionnaire.

| Stage | What it does | #18 basis |
|---|---|---|
| Interview | The existing adaptive loop: one question at a time, every answer recorded, a confirmed item must carry a quote that appears in its source | rec. 2, 10 |
| Derivation | Engineering requirements derived only from confirmed items; each names its trigger facts or is stored as unresolved | rec. 7, 8 |
| Omission | One question per journey that has no recorded exception path, taken from a reserved `ceil(cap / 4)` of the question cap | section 7 amendment (R15) |
| Verification | A separate call that may only demote an item, never promote or add | rec. 10 |
| Judgement | Computed by the harness from the ledger, never by a model | rec. 3, 4 |

Not selected, and why: question scoring by decision impact (#18 rec. 5 is a hypothesis with uncalibrated inputs); client approval of derived items (deferred);
document ingestion (no source exists yet).

### Provenance classes

Every requirement in the record carries one class, and its source (verbatim quote and where it came from) or its triggers.

| Class | Meaning | Becomes a hidden-check rule |
|---|---|---|
| `client_stated` | A verbatim quote found in the brief or a recorded answer | yes (`C-n`) |
| `evidence` | A verbatim quote found in a supplied document (`d<N>`) | yes (`E-n`) |
| `derived` | Engineering-derived; names the confirmed items that require it | yes (`D-n`) unless flagged `needs_client_decision` |
| `delegated` | The client said "you decide" (quote must contain such words); the factory decided | no (shown to the builder as a default) |
| `assumption` | A default nobody confirmed | no |
| `unresolved` | Open question | no |
| `conflict` | Two verified sources disagree | no |

Invariants the harness enforces (tests in `tests/test_discovery_provenance.py`, `tests/test_discovery_stages.py`): an inference cannot be stored as
`client_stated` (no quote, a quote not in the source, or a negative claim from a positive quote is downgraded); a derived item without a confirmed trigger
is stored as `unresolved`; a delegation needs words that delegate; the model's later updates never rewrite a confirmed item; verification can only lower
trust; a requirement an open conflict puts in doubt (named by the conflict's `disputes`, or resting on the same quote as one of its sources, or derived from such
a requirement) is excluded from the rules while it stays in the record with its provenance and a `disputed by` reason, and the conflict stays in the
judgement. Rule ids and rule text are fixed once when the record is frozen and are never recomputed, so a resumed run is judged against identical rules.

From the seven interviews of 2026-12-19 (`tests/test_discovery_postmortem.py`): once one person has given the same answer twice about one item, another wording is not sent to them; a carried answer echoed back adds no item; a stop without a valid coverage check is headlined `coverage NOT verified` with the count of unresolved items; the world's run instructions are shown to the interviewer as context and can never be quoted as the client's words.

### Completeness

Completeness is judged against a stated purpose, "the build can be specified without guessing any decision the client owns", and never claimed outright.
`judgement.verdict` is `undetermined` when the run was not `complete`, fell back to fixed questions, skipped a stage, or assessed no coverage;
`insufficient` when a question, conflict, flagged decision, unresolved area or unexplored journey remains; otherwise `sufficient`. The open questions are
recorded with the run in every case.

## Model access

Discovery's questioning runs through the coding agent by default (`DISCOVERY_MODEL_SOURCE=agent`, with `DISCOVERY_AGENT_MODEL` naming the model). **Migration:** `GEMINI_API_KEY` alone no longer selects the API provider; an existing API user must set `DISCOVERY_MODEL_SOURCE=api` explicitly, and there is no automatic fallback between the two. The agent
is started with `--tools ""` (the CLI's documented way to disable every built-in tool, read from `claude --help`, not exercised live), in an empty scratch
directory, with the ClaudeCode adapter's allowlisted environment, so the harness passes it no key. `ask_person` stays the only effect and is executed by
the harness. `DISCOVERY_MODEL_SOURCE=api` keeps the direct Gemini path (`GEMINI_API_KEY`). The source is chosen once per order and stored, so a restart cannot
switch it.

Configured source and verified identity are different facts. `providers.source` records what was configured; `providers.used` records the model the CLI's
own result named (`modelUsage`), or `<requested> (unverified)` when the result named none. Costly models (names containing `sonnet` or `opus`) are
refused unless `VDH_ALLOW_COSTLY=1`, as for every coding agent here.

## Known limits

- **Omissions are not reliably detected by any method** (#18). The omission pass asks about exception paths of journeys the interviewer itself identified; it
  cannot find what nobody thought to ask. The verdict says so in `limits`.
- `needs_client_decision` is set by the model; the harness cannot verify it. A derived item that costs the client something but is not flagged becomes a rule.
- Disputed requirements are excluded from rules, but the dispute is found only through what the conflict names (`disputes`) or quotes: two requirements that
  contradict each other without a recorded conflict are not detected.
- Rule text reaches the check-writer, and it includes a derived item's trigger quote (up to 200 characters of a client's own words). That is a verbatim
  quote, not the transcript, but it is untrusted text; the check-writer has no tools beyond writing `checks.json`.
- `sufficient` relies on the model tagging journeys: a run in which nothing is typed `journey` gets no omission questions.
- Defaults changed: `DISCOVERY_MODEL_SOURCE` defaults to `agent`, so an installation using `GEMINI_API_KEY` must set `DISCOVERY_MODEL_SOURCE=api`; with
  `omission` on, the interview gets `cap - ceil(cap / 4)` questions once a journey still needs an exception question (until then it may use the whole cap), and a complete run makes at least three more model calls.
- The prompt is one command-line argument (after `--`); a very large ledger could exceed the operating system's argument limit and degrade discovery.
- The verifier, the interviewer and the deriver are the same model; there is no independent second opinion yet.
- A confirmed item is a quote that exists and is not obviously unrelated (token overlap, number and negation checks). A quote can still be misread.
- Document evidence (`evidence` class) is supported and tested with fixture documents; nothing supplies a real document yet.
- Flagged derived items stay open decisions: there is no approval flow.
- The `--tools ""` flag and the CLI's result shape are taken from its help text and from the existing adapter; they have not been exercised against a live agent.
- **Tested** (fakes only): the provenance rules, stages, verdict, freeze and resume, rules, trace, adapter, and a scripted recorded run
  (`evidence/discovery-run/`, regenerated by `scripts/record_discovery_run.py`; nothing in it was said by a client). **Not validated against a real problem**:
  whether a real model interviews well, whether a real client's answers survive the quote checks, the quality of derived items, and the cost and latency of the
  extra stages.

## The first real experiment

Not run as part of #22. Do it by hand, in this order, and stop after step 6.

1. `python3.12 -m venv .venv && .venv/bin/pip install -e '.[dev]' && .venv/bin/python -m pytest` (everything must pass; one test in
   `tests/test_release_and_retries.py` checks the served-code path and can fail when the repository sits in a path it does not expect).
2. Write a product module that opts in, for example `my_product.py`:
   ```python
   from harness.product import NullProduct
   from harness.requirements import rules_from

   class MyProduct(NullProduct):
       name = "Experiment product"
       def rules(self, brief, findings):
           return rules_from((findings or {}).get("requirements"))
   ```
3. Make sure the coding agent is logged in on this machine (`claude` on `PATH`, or `CLAUDE_BIN`), then put the following in the git-ignored `.env`
   next to the settings in [LIVE_RUNBOOK.md](LIVE_RUNBOOK.md): `HARNESS_PRODUCT=my_product:MyProduct`, `DISCOVERY=1`,
   `DISCOVERY_MODEL_SOURCE=agent`, `DISCOVERY_AGENT_MODEL=haiku`, `DISCOVERY_MAX_QUESTIONS=20`, `DISCOVERY_DEADLINE_S=900`, `EVIDENCE_DIR=./evidence/real-run`.
   Leave `PIPELINE` unset and do not set `VDH_ALLOW_COSTLY`.
4. Start the harness as in the runbook (`set -a; source .env; set +a; .venv/bin/python -m harness`) and place one order with a real brief.
5. When the order has passed `discovering`, open `evidence/real-run/requirements/<order>.json`, `conversations/<order>.md` and `mold/*.md`.
6. Review by hand: every `client_stated` quote against the conversation; `providers.source` is `agent` and `providers.used` names a verified model (not
   `(unverified)`); each `derived` item's triggers; the verdict and its reasons; the open questions. Write the findings on #22.

Do not create implementation issues from the output, and do not treat the proposed specification as approved.
