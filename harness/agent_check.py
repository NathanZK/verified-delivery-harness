"""Capability check for one coding agent and model, before anything is built on it.

  python -m harness.agent_check ping  --agent claude-code --model haiku --effort low
  python -m harness.agent_check smoke --agent claude-code --model haiku --effort low

`ping` sends one line and prints requested vs actual model. `smoke` runs five checks, each reported pass/fail:
  access       the harness's own secrets are not in the child's environment, and a call succeeded
  noninteractive  it ran with no prompt and no terminal and exited by itself
  write        it created `smoke.txt` with fixed text in a temp directory, read back by the harness; nothing else appeared there
  identity     the actual model id came from the agent's own execution record (not the request); the id is printed as a candidate `accepts`
  failure      the valid call worked AND an unknown model and a missing directory produce errors, never a success and never another model
The result is saved to evidence/agent-checks/<utc>-<agent>-<model>[-<effort>].json and is where a route's `accepts` comes from.

Cost: a model whose id contains `sonnet` or `opus` is refused unless VDH_ALLOW_COSTLY=1 (the owner, once, deliberately); a second smoke run of the
same costly (agent, model, effort) is refused while its record exists, unless --force. `opus` is never smoke-tested. No pipeline, no GitHub, no ledger.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import tempfile
import time

from harness.agent import AgentError, make_agent
from harness.agentbase import ALLOW_COSTLY_ENV, refuse_costly

OUT = "evidence/agent-checks"
SMOKE_TEXT = "vdh-smoke-ok"
SMOKE_PROMPT = f"Create a file named smoke.txt in the current directory whose entire content is exactly: {SMOKE_TEXT}"


def _costly(model: str) -> bool:
    try:
        refuse_costly(model, {})                            # empty env: would it be blocked by default?
        return False
    except AgentError:
        return True


def _slug(s) -> str:
    return "".join(c if c.isalnum() or c in "._" else "-" for c in str(s))


def record_path(out_dir: str, agent: str, model: str, effort: str | None, stamp: str | None = None) -> str:
    stamp = stamp or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    return os.path.join(out_dir, f"{stamp}-{_slug(agent)}-{_slug(model)}{'-' + _slug(effort) if effort else ''}.json")


def _prior(out_dir, agent, model, effort):
    pat = record_path(out_dir, agent, model, effort, stamp="*")
    return glob.glob(pat)


def ping(factory) -> dict:
    a = factory()
    try:
        rec = a.run("Reply with the single word: pong", tempfile.mkdtemp(prefix="vdh-ping-"), title="ping")
    except AgentError as e:
        return {"ok": False, "error": str(e)[:300]}
    return {"ok": bool(rec.get("finished")), "requested_model": rec.get("requested_model"), "actual_models": rec.get("models_used"),
            "identity_source": rec.get("identity_source"), "seconds": rec.get("seconds"), "api_key_in_env": rec.get("api_key_in_env")}


def smoke(factory, bad_model_factory) -> dict:
    checks, detail = {}, {}
    a = factory()
    env_fn = getattr(a, "child_env", None)
    from harness.gitops import SECRET_ENVS
    env_ok = env_fn is None or not (set(env_fn()) & SECRET_ENVS)               # the harness's own secrets are never in the child's environment
    parent = tempfile.mkdtemp(prefix="vdh-smoke-")
    ws = os.path.join(parent, "ws")
    os.makedirs(ws)
    rec, err = None, None
    try:
        rec = a.run(SMOKE_PROMPT, ws, title="smoke")
    except AgentError as e:
        err = str(e)[:300]
    checks["access"] = bool(rec) and env_ok
    checks["noninteractive"] = bool(rec) and bool(rec.get("finished"))
    p = os.path.join(ws, "smoke.txt")
    got = open(p).read().strip() if os.path.isfile(p) else None
    checks["write"] = got == SMOKE_TEXT and sorted(os.listdir(ws)) == ["smoke.txt"] and os.listdir(parent) == ["ws"]
    checks["identity"] = bool(rec) and rec.get("identity_source") == "execution_record" and bool(rec.get("models_used"))
    detail.update(requested_model=getattr(a, "model", None), actual_models=(rec or {}).get("models_used"), identity_source=(rec or {}).get("identity_source"),
                  api_key_in_env=(rec or {}).get("api_key_in_env"), seconds=(rec or {}).get("seconds"), error=err, write_read_back=got)
    bad_ok, missing_ok = False, False
    try:
        r = bad_model_factory().run("Reply with the single word: pong", tempfile.mkdtemp(prefix="vdh-bad-"), title="bad-model")
        bad_ok = not r.get("finished") or not r.get("models_used")
    except AgentError:
        bad_ok = True
    try:
        factory().run("x", os.path.join(parent, "does-not-exist"), title="bad-dir")
    except AgentError:
        missing_ok = True
    checks["failure"] = bool(rec) and bad_ok and missing_ok                      # only meaningful when the valid call worked: otherwise every call "failed" for one reason
    return {"ok": all(checks.values()), "checks": checks, **detail}


def bridge(agent, ctx_factory) -> dict:
    """Capability check for the Claude Desktop bridge: one ordered invocation end to end through a LIVE orchestrator the owner started (a model call), judged from
    the app's own files. Tests pass fakes; nothing here runs against the real app by itself."""
    checks, detail = {}, {}
    ws = os.path.join(tempfile.mkdtemp(prefix="vdh-bridge-"), "ws")
    os.makedirs(ws)
    rec, err = None, None
    try:
        rec = agent.run(SMOKE_PROMPT, ws, title="bridge-check", ctx=ctx_factory())
    except AgentError as e:
        err = f"{getattr(e, 'code', None) or 'agent_error'}: {str(e)[:200]}"
    p = os.path.join(ws, "smoke.txt")
    got = open(p).read().strip() if os.path.isfile(p) else None
    checks["session_found_by_title_and_cwd"] = bool(rec) and bool(rec.get("session_id"))
    checks["prompt_and_nonce_matched"] = bool(rec) and bool(rec.get("conversation_id"))     # an altered prompt raises evidence_mismatch instead of returning
    checks["completion_rule"] = bool(rec) and bool(rec.get("finished"))
    checks["identity_from_transcript"] = bool(rec) and rec.get("identity_source") == "execution_record" and bool(rec.get("models_used"))
    checks["tokens_present"] = bool(rec) and bool((rec.get("tokens") or {}).get("output"))
    checks["workspace_write"] = got == SMOKE_TEXT
    detail.update(requested_model=getattr(agent, "model", None), actual_models=(rec or {}).get("models_used"), error=err, write_read_back=got,
                  seconds=(rec or {}).get("seconds"), evidence=(rec or {}).get("evidence"))
    return {"ok": all(checks.values()), "checks": checks, **detail}


def _bridge_ctx_factory(now=time.time):
    import hashlib
    kv = {}
    run_id = f"run-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{hashlib.sha256(os.urandom(8)).hexdigest()[:6]}"
    return lambda: {"run_id": run_id, "role": "implement", "stage": "bridge-check", "ordinal": 1, "deadline_epoch": now() + 600, "frozen": False,
                    "kv_get": lambda k, d=None: kv.get(k, d), "kv_set": kv.__setitem__}


def main(argv=None, factory_for=None, out_dir=OUT) -> int:
    ap = argparse.ArgumentParser(prog="harness.agent_check")
    ap.add_argument("cmd", choices=["ping", "smoke", "bridge"])
    ap.add_argument("--agent", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--effort")
    ap.add_argument("--force", action="store_true", help="repeat a costly smoke test that already has a record")
    ap.add_argument("--out", default=out_dir)
    a = ap.parse_args(argv)
    if "opus" in a.model.lower():
        print("refused: opus is never capability-tested here (manual, explicitly requested use only)")
        return 2
    costly = _costly(a.model)
    if costly and os.environ.get(ALLOW_COSTLY_ENV) != "1":
        print(f"refused: {a.model} is a costly model; the owner sets {ALLOW_COSTLY_ENV}=1 for one deliberate run")
        return 2
    if a.cmd == "smoke" and costly and _prior(a.out, a.agent, a.model, a.effort) and not a.force:
        print("refused: a smoke record for this costly model already exists (use --force to repeat)")
        return 2
    kw = {"effort": a.effort} if a.effort else {}
    if a.cmd == "bridge":
        if a.agent != "claude-desktop":
            print("refused: `bridge` checks the claude-desktop agent")
            return 2
        make_b = factory_for or (lambda model: (lambda: make_agent(a.agent, model, **kw)))
        res = bridge(make_b(a.model)(), _bridge_ctx_factory())
        return _save(res, a, out_dir=a.out)
    make = factory_for or (lambda model: (lambda: make_agent(a.agent, model, **kw)))
    if a.cmd == "ping":
        res = ping(make(a.model))
    else:
        res = smoke(make(a.model), make("vdh-no-such-model"))
    return _save(res, a, out_dir=a.out)


def _save(res, a, out_dir) -> int:
    res.update(agent=a.agent, model=a.model, effort=a.effort, at=time.time())
    os.makedirs(out_dir, exist_ok=True)
    path = record_path(out_dir, a.agent, a.model, a.effort)
    with open(path, "w") as fh:
        json.dump(res, fh, indent=1)
    print(json.dumps(res, indent=1)); print("record:", path)
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
