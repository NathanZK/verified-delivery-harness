# Design

A short note on how the factory is shaped and why. The detail is in [TECHNICAL_SPEC.md](TECHNICAL_SPEC.md); section numbers below point there.

## Front door and request handling

One `Core` serves the Factory contract (`describe`, `submit_order`, `order_status`, `deliver`) over either of two transports: the Sim Hours relay
(the default: the harness connects out, persists each item, acknowledges, handles, persists the reply, then replies) or signed HTTPS. Orders and
deliveries are keyed by id, so a repeat returns the first answer. Each answer given, including repeats, rejections and timeouts, is one line in
`deliveries/<run>.jsonl`. When the world answers `run_ended`, that run's world tokens are not used again and its retry loop stops; the relay keeps
polling, because its key belongs to the endpoint, not to a run. Other token-expiry answers have not been observed and are not specially handled (§9).

## Discovery and the mold

With `DISCOVERY=1` a model with no tools asks the client's registered people one question at a time, within a question and time budget, keeping a
ledger of confirmed items (with a verbatim quote), assumptions, unresolved items and conflicts. The harness, not the model, then classes each
requirement; only client-stated, evidenced and unflagged derived items become rules. The mold (`mold/<name>.md`; `mold/discovered.md` for a product built
from discovery) is the product's own sections plus that record, each line marked DISCOVERED, DERIVED or DEFAULT with its reason. An operator may also
supply client answers from an earlier interview (each a checked rule), a never-quotable reference file, a list of optional statements and a list of
functions the build must provide (README, Run). The builder and the interviewer are given the world's scenario instructions; the builder also gets each
service tool's name and input schema, **not the shape of its result**. `conversations/` keeps every question and answer.

## Pipeline, routing and why

`preflight → analyse → plan → implement → freeze → checks → evaluate → planted bugs → release`. Each role is routed to an agent and model by
configuration (`HARNESS_ROUTES`); there is no default and no automatic choice of a cheaper or stronger model, except one optional, bounded
escalation of `implement`. The router judges the model that actually ran. The check-writer must be a different model from every other role, so the
examiner is a second opinion. Checks are written only after the builder's tree is frozen, so no examiner content exists while a builder runs. (§4–§7)

Before any test runs, every root module must import. After a failed verdict a bounded repair may run on the escalation route, and all checks are run
again (under learning release the strongest examined candidate is the one kept).

## Where the checks live, and what keeps builders from them

The examiner writes checks from the rules alone. They are stored at once in the **bot account's private checks repository**, named by
`HARNESS_CHECKS_REPO` (`verified-delivery-bot-dev/vdh-hidden-checks` in the current setup, `docs/SIM_HOURS_READINESS.md`), and read back into memory only
to evaluate. They are never written to a workspace, prompt, ledger or issue, and no agent is given the GitHub credential. Copies of the Friday checks, made after
those runs closed, are in `evidence/friday/checks/`; the gate's records are `pipeline/<run>.json`. **This is ordering and
credential separation, not operating-system isolation:** agents run as the harness's user and could read what that user can read. (§10)

Every rule id must be named by at least one case; the harness does not verify that the case tests it, and on Friday
three did not (CLAIMS.md). A product may name rules **high-risk** (`high_risk`, the only risk label): the harness attaches no
domain meaning to it, so "moves money" is the product's judgement. Every case of such a rule runs at least twice, each execution in its own process,
working directory and copy of the code; both outcomes are recorded, and, without learning release, release is refused unless every case has two distinct executions that passed. A
discovered product names all its rules high-risk, since nothing in the factory can rank an unseen client's rules. Other cases run once unless the
examiner asks for up to five. This detects a result that varies between identical calls; it cannot observe a repeated side effect. (§6)

## Gate, release and ledger

The examiner runs each case in a new process against a read-only copy of the frozen snapshot and compares in the harness. A release needs a passing
verdict, and the pushed commit is built from that same snapshot (§8). **The exception is `LEARNING_RELEASE=1`**, for simulated exercises only: no quality
result blocks a release, and the release, commit and report are marked LEARNING RELEASE with each defect. No code at all, the kill switch, the budget,
a substituted model, integrity refusals and infrastructure failures still stop it. The Friday releases were made this way (RESULTS.md). Stages, including failed agent, check and verdict stages, and each discovery write ledger lines:
time, the model that ran, tokens and cost only as the provider reported them. With `PIPELINE=0` there is no gate and no pipeline ledger.

## Deployment and the traffic channel

A product that declares an `app` entry point has each released snapshot run as its own local process. The harness health-checks it, records which
version is live, and passes every delivery to the live version over its own channel, attributing each answer to the version and commit that served it.
The app holds no world credentials: its world calls go back through the harness, which keeps idempotency keys and write-ahead in one place. A product
without `app` is answered by an in-process desk.

## Version routing and going live

A change order either activates a new version at a virtual time on the same code (version schedule), or rebuilds from the mold, starts the new
version beside the old, switches only when it is healthy, and lets the old one finish what it accepted before stopping it. **A delivery arriving during
the switch** takes a reference on whichever version is live at that instant, in one locked step (`Deployments.acquire` and `switch`,
`harness/deploy.py`): before the pointer moves the old version answers it, after that the new one does, and nothing is paused. The old process is stopped
once its references reach zero, or after 30 s, so an answer still running then is cut off. A rebuild is pushed to a new product repository. Process
isolation is an empty environment only. One Sim Hours run has exercised the rebuild and switch; the new version passed its checks and then handled no
delivery (CLAIMS.md), because a health check and hidden cases do not show behaviour on live responses.

## What the factory assumes about software

Only the product contract (§3): identity, rules with version and provenance, optional instructions and budget limits, and something that serves
deliveries. There is no default product, and absent or invalid inputs refuse the build.
