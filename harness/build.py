"""The builder stage: the harness drives a coding agent (harness/agent.py) in the product's workspace, then runs the
visible tests itself (the agent's own report is not evidence), and sends failures back, at most max_rounds times.

The agent brings its own model access; the harness holds no model key. Every round appends one ledger line: product,
stage, harness, the model the agent's own store recorded, raw usage, cost (None: the agent reports none, none is
estimated), seconds, outcome. The hidden checks are never in the workspace or the prompt.

Round outcome (the pipeline's stage-outcome names): ok | tests_failed | agent_error | agent_unfinished | model_substituted | stopped. Only
`tests_failed` goes round again. An agent that did not signal completion is `agent_unfinished` whatever the tests say, an agent that was stopped
is `stopped`, and `after_round(record)` (the pipeline's model-identity gate) runs after EVERY round and may end the stage by raising: a model
that is not acceptable never gets a second round. `stop()` returns a reason or None, is checked before each round and handed to the agent.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

SKIP_DIRS = {"__pycache__", ".pytest_cache", "node_modules"}
MAX_FILE = 1 << 20


@dataclass
class StageResult:
    ok: bool
    files: dict = field(default_factory=dict)
    test_exit: int | None = None
    test_output: str = ""
    rounds: int = 0
    ledger: list = field(default_factory=list)
    error: str = ""
    outcome: str = ""
    stopped: str = ""
    error_code: str = ""
    escalation: dict | None = None     # set when an escalation was considered: {"escalated", "reason", "refused"?}


def read_files_report(workspace: str) -> tuple[dict[str, str], list[tuple[str, str]]]:
    """The agent's text files, and what was left out and why. Left out silently by design: hidden paths (a .git/ planted by the agent would run code
    at commit) and caches. Left out but REPORTED, because shipping less than what ran would be a lie: links, non-regular files, files over MAX_FILE
    and files that are not UTF-8 (the freeze refuses a workspace that has any of these)."""
    files, dropped = {}, []
    for dirpath, dirs, names in os.walk(workspace, followlinks=False):
        keep = []
        for d in sorted(dirs):
            full = os.path.join(dirpath, d)
            if os.path.islink(full):
                dropped.append((os.path.relpath(full, workspace), "link"))
            elif d.startswith(".") or d in SKIP_DIRS:
                dropped.append((os.path.relpath(full, workspace), "hidden"))
            else:
                keep.append(d)
        dirs[:] = keep
        for n in sorted(names):
            p, rel = os.path.join(dirpath, n), os.path.relpath(os.path.join(dirpath, n), workspace)
            if n.startswith("."):
                dropped.append((rel, "hidden"))
            elif os.path.islink(p):
                dropped.append((rel, "link"))
            elif not os.path.isfile(p):
                dropped.append((rel, "not_regular"))
            elif os.path.getsize(p) > MAX_FILE:
                dropped.append((rel, "oversize"))
            else:
                try:
                    with open(p, encoding="utf-8") as fh:
                        files[rel] = fh.read()
                except UnicodeDecodeError:
                    dropped.append((rel, "non_utf8"))
    return files, dropped


def read_files(workspace: str) -> dict[str, str]:
    return read_files_report(workspace)[0]


TASK_FAILURES = ("tests_failed", "bad_answer")   # the model could not do the task; every other outcome (provider, identity, stop) is never escalated


def build(task: str, workspace: str, agent, run_tests, product: str = "smoke", max_rounds: int = 3,
          ledger_path: str | None = None, stop=None, after_round=None, on_line=None, escalate=None,
          keep_going: bool = False, escalate_times: int = 1, escalate_prompt=None) -> StageResult:
    """agent.run(prompt, workspace) -> record; run_tests(workspace) -> (exit, output).
    `escalate` (optional): (agent, after_round, reason_fn). Only then an unusable answer (AgentError code `bad_answer`) counts as a failed round
    instead of ending the stage, and when EVERY one of the max_rounds rounds ended in a task failure, ONE more round runs on that agent with
    the task, the current files and the last visible failure. reason_fn(evidence) -> None to allow it, or a reason it may not run (a
    budget). Without `escalate` the stage behaves exactly as before.
    `keep_going`: once a round's code has been tested, a later round that returns nothing usable is a failed round, not the end of the stage.
    `escalate_times` escalated rounds may run, each needing its own reason_fn approval; `escalate_prompt(res)` replaces their default prompt."""
    res, prompt, t0 = StageResult(ok=False), task, time.time()
    plan = [(agent, after_round, False)] * max_rounds + ([(escalate[0], escalate[1], True)] * escalate_times if escalate else [])
    failures: list = []
    for rnd, (ag, gate, escalated) in enumerate(plan, 1):
        if escalated:
            if len(failures) < max_rounds or any(f not in TASK_FAILURES for f in failures):
                break
        reason = stop() if stop else None
        if reason:                                        # stopped between rounds: no agent run, no escalation claim, no line
            res.outcome, res.stopped = "stopped", reason
            break
        if escalated:
            evidence = res.test_output[-3000:] if res.outcome == "tests_failed" else res.error[:500]
            refused = escalate[2](res.outcome)
            if refused:
                res.escalation = {"escalated": False, "reason": res.outcome, "refused": refused}
                break
            res.escalation = {"escalated": True, "reason": res.outcome}
            prompt = escalate_prompt(res) if escalate_prompt else (
                f"{task}\n\nAnother model could not complete this in {max_rounds} rounds; its files are in {workspace}. "
                f"Its last result ({res.outcome}):\n{evidence}\nFix the code or the tests.")
        res.rounds = rnd
        line = {"product": product, "stage": "implement", "round": rnd, "at": time.time(), "harness": getattr(ag, "name", "agent"),
                **({"escalated": True} if escalated else {})}
        try:
            rec = ag.run(prompt, workspace, title=f"{product}-implement-{rnd}", **({"stop": stop} if stop else {}))
        except Exception as e:                            # the agent failing is a stage outcome, not a crash
            code = getattr(e, "code", None) or ""
            bad = bool(escalate) and code == "bad_answer"
            line.update(outcome="bad_answer" if bad else "agent_error", error=f"{type(e).__name__}: {str(e)[:300]}", error_code=code or None, **getattr(e, "record", {}))
            res.ledger.append(line); res.error, res.outcome, res.error_code = line["error"], line["outcome"], code
            if on_line:
                on_line(line)
            if not bad and not (keep_going and code == "bad_answer" and res.test_exit is not None):
                break
            failures.append("bad_answer")
            prompt = f"{task}\n\nYour previous answer could not be used ({res.error[:300]}). Answer again, completely."
            continue
        line.update(requested_agent=rec.get("requested_agent"), requested_model=rec.get("requested_model"), model=rec.get("models_used"),
                    identity_source=rec.get("identity_source"), conversation_id=rec.get("conversation_id"),
                    model_calls=rec.get("model_calls"), usage_raw=rec.get("usage_raw"), tokens=rec.get("tokens"), cost_usd=rec.get("cost_usd"), evidence=rec.get("evidence"),
                    seconds=rec.get("seconds"), agent_finished=rec.get("finished"))
        if rec.get("stopped"):
            line.update(outcome="stopped"); res.ledger.append(line); res.outcome, res.stopped = "stopped", rec["stopped"]
            if on_line:
                on_line(line)
            break
        if gate:
            try:
                gate(rec)
            except Exception as e:
                oc = getattr(e, "code", "agent_error")
                line.update(outcome=oc, error=f"{type(e).__name__}: {str(e)[:300]}"); res.ledger.append(line)
                res.outcome, res.error = oc, line["error"]
                if on_line:
                    on_line(line)
                break
        if not rec.get("finished"):
            line.update(outcome="agent_unfinished"); res.ledger.append(line); res.outcome = "agent_unfinished"
            res.error = "the agent did not signal completion"
            if on_line:
                on_line(line)
            break
        res.files = read_files(workspace)
        res.test_exit, res.test_output = run_tests(workspace)
        line.update(outcome="ok" if res.test_exit == 0 else "tests_failed", test_exit=res.test_exit,
                    **({} if res.test_exit == 0 else {"test_output": res.test_output[-3000:]}))
        res.ledger.append(line)
        res.outcome = line["outcome"]
        if on_line:
            on_line(line)
        if res.test_exit == 0:
            res.ok = True
            break
        failures.append("tests_failed")
        prompt = f"{task}\n\nThe tests in {workspace} fail when the harness runs them:\n{res.test_output[-3000:]}\nFix the code or the tests."
    if ledger_path:
        os.makedirs(os.path.dirname(ledger_path) or ".", exist_ok=True)
        with open(ledger_path, "a") as fh:
            for line in res.ledger:
                fh.write(json.dumps(line) + "\n")
            fh.write(json.dumps({"product": product, "stage": "implement", "summary": True, "ok": res.ok, "rounds": res.rounds,
                                 "seconds": round(time.time() - t0, 3), "cost_usd": None}) + "\n")
    return res
