"""The builder stage: the harness drives a coding agent (harness/agent.py) in the product's workspace, then runs the
visible tests itself (the agent's own report is not evidence), and sends failures back, at most max_rounds times.

The agent brings its own model access; the harness holds no model key. Every round appends one ledger line: product,
stage, harness, the model the agent's own store recorded, raw usage, cost (None: the agent reports none, none is
estimated), seconds, outcome. The hidden checks are never in the workspace or the prompt.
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


def read_files(workspace: str) -> dict[str, str]:
    """The agent's text files: no hidden paths (a .git/ planted by the agent would run code at commit), no links, no caches."""
    files = {}
    for dirpath, dirs, names in os.walk(workspace, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS and not os.path.islink(os.path.join(dirpath, d)))
        for n in sorted(names):
            p = os.path.join(dirpath, n)
            if n.startswith(".") or os.path.islink(p) or not os.path.isfile(p) or os.path.getsize(p) > MAX_FILE:
                continue
            try:
                with open(p, encoding="utf-8") as fh:
                    files[os.path.relpath(p, workspace)] = fh.read()
            except UnicodeDecodeError:
                continue
    return files


def build(task: str, workspace: str, agent, run_tests, product: str = "smoke", max_rounds: int = 3,
          ledger_path: str | None = None) -> StageResult:
    """agent.run(prompt, workspace) -> record; run_tests(workspace) -> (exit, output)."""
    res, prompt, t0 = StageResult(ok=False), task, time.time()
    for rnd in range(1, max_rounds + 1):
        res.rounds = rnd
        line = {"product": product, "stage": "implement", "round": rnd, "at": time.time(), "harness": getattr(agent, "name", "agent")}
        try:
            rec = agent.run(prompt, workspace, title=f"{product}-implement-{rnd}")
        except Exception as e:                            # the agent failing is a stage outcome, not a crash
            line.update(outcome="agent_error", error=f"{type(e).__name__}: {str(e)[:300]}")
            res.ledger.append(line); res.error = line["error"]
            break
        line.update(requested_model=rec.get("requested_model"), model=rec.get("models_used"), conversation_id=rec.get("conversation_id"),
                    model_calls=rec.get("model_calls"), usage_raw=rec.get("usage_raw"), tokens=None, cost_usd=None,
                    seconds=rec.get("seconds"), agent_finished=rec.get("finished"))
        res.files = read_files(workspace)
        res.test_exit, res.test_output = run_tests(workspace)
        line.update(outcome="tests_passed" if res.test_exit == 0 else "tests_failed", test_exit=res.test_exit)
        res.ledger.append(line)
        if res.test_exit == 0:
            res.ok = True
            break
        prompt = f"{task}\n\nThe tests in {workspace} fail when the harness runs them:\n{res.test_output[-3000:]}\nFix the code or the tests."
    if ledger_path:
        os.makedirs(os.path.dirname(ledger_path) or ".", exist_ok=True)
        with open(ledger_path, "a") as fh:
            for line in res.ledger:
                fh.write(json.dumps(line) + "\n")
            fh.write(json.dumps({"product": product, "stage": "implement", "summary": True, "ok": res.ok, "rounds": res.rounds,
                                 "seconds": round(time.time() - t0, 3), "cost_usd": None}) + "\n")
    return res
