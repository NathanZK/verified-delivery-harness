"""Local end-to-end self-check: one small product through every stage the harness owns.

  check-writer agent (HARNESS_EXAMINER_AGENT or HARNESS_AGENT, HARNESS_EXAMINER_MODEL) writes hidden checks from the rules, in a scratch dir
    -> checks held in memory and, with HARNESS_CHECKS_REPO, stored in the bot's private checks repo; scratch deleted
  -> builder agent (HARNESS_AGENT, HARNESS_BUILDER_MODEL) writes code + tests in the product workspace
  -> the harness runs the visible tests itself; failures go back to the agent (at most 3 rounds)
  -> checks fetched back (from the store when used) -> examiner verdict, counts only
  -> commit (harness identity) -> push to HARNESS_GIT_REMOTE (bot token for https://github.com) -> read-back of the sha

Run:  python -m harness.smoke   (or HARNESS_SMOKE=1 beside the front door). Writes $EVIDENCE_DIR/smoke.json and prints
one `SMOKE {json}` line. There is no default agent or model; with HARNESS_AGENT=antigravity it needs the app running; GitHub steps need HARNESS_GITHUB_TOKEN/_LOGIN.
"""
from __future__ import annotations

import json
import os
import shutil
import time
import uuid

from harness import examiner, gitops, isolation as iso
from harness.agent import AgentError, make_agent
from harness.build import build

PRODUCT = "smoke-c2f"
TASK = ("Write temperature.py with a function celsius_to_fahrenheit(c: float) -> float, and test_temperature.py with pytest "
        "tests for it (0 -> 32, 100 -> 212, 37 -> 98.6 using pytest.approx).")
RULES = ("Module `temperature`, function `celsius_to_fahrenheit(c)`: converts degrees Celsius to degrees Fahrenheit, F = C * 9/5 + 32, "
         "returned as a number. It must be exact for integers and fractional values, including negative temperatures "
         "(for example the point where both scales agree) and body temperature.")
CHECKS_PATH = f"{PRODUCT}/checks.json"


def run(env=None, builder=None, checker=None) -> dict:
    env = dict(os.environ if env is None else env)
    run_id = f"smoke-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{uuid.uuid4().hex[:6]}"
    store = env.get("HARNESS_CHECKS_REPO", "").strip()
    ev = {"run_id": run_id, "started": time.time(), "isolation": iso.setup(), "checks_store": store or "memory"}
    try:
        # no default agent or model: nothing may assume an entitlement the operator does not have
        if builder is None or checker is None:
            need = [k for k in ("HARNESS_AGENT", "HARNESS_BUILDER_MODEL", "HARNESS_EXAMINER_MODEL") if not env.get(k)]
            if need:
                raise AgentError(f"no coding agent configured; set {', '.join(need)}")
            kind = env["HARNESS_AGENT"]
            builder = builder or make_agent(kind, env["HARNESS_BUILDER_MODEL"])
            checker = checker or make_agent(env.get("HARNESS_EXAMINER_AGENT") or kind, env["HARNESS_EXAMINER_MODEL"])
        ws = iso.workspace(PRODUCT)
        for n in os.listdir(ws):                             # a fresh workspace: nothing of an earlier run counts
            p = os.path.join(ws, n)
            shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
        ledger = os.path.join(iso.root_dir(), "harness", "ledger", "stages.jsonl")
        # 1. hidden checks, before the builder starts; distinctness is checked against the builder's requested model now
        #    and against the models it actually ran after the build
        cases, ev["checks"] = examiner.write_checks(RULES, checker, [builder.model])
        ev["checks"]["cases"] = len(cases)
        if store:
            ev["checks"]["stored"] = gitops.checks_put(store, CHECKS_PATH, {"cases": cases}, f"checks for {PRODUCT} ({run_id})")
            cases = None                                     # from here on the store is the only copy
        # 2. build
        t0 = time.time()
        res = build(TASK, ws, builder, iso.visible_tests, product=PRODUCT, ledger_path=ledger)
        used = sorted({m for line in res.ledger for m in (line.get("model") or [])})
        ev["build"] = {"ok": res.ok, "rounds": res.rounds, "test_exit": res.test_exit, "test_tail": res.test_output[-400:],
                       "files": sorted(res.files), "seconds": round(time.time() - t0, 2), "models_used": used,
                       "ledger": res.ledger, "error": res.error}
        same = set(used) & set(ev["checks"].get("models_used") or [])
        if same:
            ev["error"] = f"builder and examiner ran the same model {sorted(same)}"
            return ev
        if not res.ok:
            return ev
        # 3. verdict
        if store:
            cases = gitops.checks_get(store, CHECKS_PATH)["cases"]
        ev["verdict"] = examiner.examine(cases, ws)
        remote = env.get("HARNESS_GIT_REMOTE", "").strip()
        if not ev["verdict"]["passed"] or not remote:
            ev["push"] = {"skipped": "verdict failed" if remote else "no HARNESS_GIT_REMOTE"}
            return ev
        # 4. commit + push, from a harness-owned copy of the files (never the agent's workspace, which could hold .git)
        repo = os.path.join(iso.root_dir(), "harness", "products", PRODUCT)
        os.makedirs(repo, exist_ok=True)
        for f, content in res.files.items():
            dst = os.path.join(repo, f)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "w") as fh:
                fh.write(content)
        sha = gitops.commit_all(repo, f"smoke: celsius_to_fahrenheit\n\nRun: {run_id}\nStage: implement ({builder.name}, {', '.join(used)})",
                                env.get("HARNESS_GIT_NAME", "verified-delivery-harness"), env.get("HARNESS_GIT_EMAIL", "harness@invalid.local"))
        ev["commit"] = sha
        token = gitops.token_from_env(env) if remote.startswith("https://") else None
        ev["push"] = gitops.push_and_verify(repo, remote, branch=f"harness-{run_id}", token=token)    # one branch per run
        with open(ledger, "a") as fh:
            fh.write(json.dumps({"product": PRODUCT, "stage": "release", "run": run_id, "commit": sha, "verified": ev["push"]["verified"]}) + "\n")
    except Exception as e:                                # a self-check reports, it never takes the front door down
        ev["error"] = f"{type(e).__name__}: {gitops.redact(str(e))[:500]}"
    finally:
        ev["seconds"] = round(time.time() - ev["started"], 2)
        line = json.dumps(ev, default=str)
        print("SMOKE " + line, flush=True)
        out = env.get("EVIDENCE_DIR")
        if out:
            os.makedirs(out, exist_ok=True)
            with open(os.path.join(out, "smoke.json"), "w") as fh:
                fh.write(line)
    return ev


if __name__ == "__main__":
    run()
