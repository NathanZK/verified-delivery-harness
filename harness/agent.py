"""Coding agents the harness drives, behind one small provider-neutral interface.

A coding agent is anything with
    name: str                       which harness ran the stage (recorded in the ledger)
    model: str                      the model requested for it
    run(prompt, workdir, title) -> record
where the agent works only in `workdir` and the record says what actually happened:
    {"harness", "requested_model", "models_used", "conversation_id", "finished", "seconds", "model_calls",
     "usage_raw", "cost_usd", ...}
`models_used` must come from the agent's own records, not from the request. The agent brings its own model access;
the harness holds no model key. The harness, not the agent, runs the tests, judges, commits and pushes.

One adapter exists, and it is experimental: Antigravity (Google's desktop agent, driven through its local `agentapi`),
demonstrated with the plan's free model access. No adapter is required or default; the operator picks one with
HARNESS_AGENT and names the models. Another agent (for example Claude Code's CLI, which is present on the development
Mac but not yet verified headless) is added as one more class with the same `run`, and one entry in ADAPTERS.

Antigravity specifics: a requested model that is unavailable silently runs on another model (observed: `claude-haiku-4-5` ran on `gemini-4-hydrogen-tiered-high`, not a cheaper tier), so the model is read back
from Antigravity's own conversation store. Its usage counters are unlabeled protobuf fields, kept raw; it reports no
cost, so cost is None, never estimated. Needs the desktop app running and signed in (local only).
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from typing import Protocol

AGENTAPI = os.path.expanduser("~/.gemini/antigravity/bin/agentapi")
HOME = os.path.expanduser("~/.gemini/antigravity")
DONE = "AGENT_DONE"          # the agent creates this file in its directory when finished


from harness.agentbase import ALLOW_COSTLY_ENV, COSTLY_ENV, AgentError, refuse_costly, run_cmd, spawn  # noqa: F401  (re-exported)
from harness.agent_api import ApiAgent
from harness.bridge import BridgeAgent
from harness.credentials import agent_env
from harness.claude_code import ClaudeCode


class CodingAgent(Protocol):
    name: str
    model: str

    def run(self, prompt: str, workdir: str, title: str = "harness", stop=None) -> dict: ...

# record (all adapters): harness, requested_agent, requested_model, models_used, identity_source ("execution_record" only when the
# model ids were read from the agent's own records; "none" otherwise), conversation_id, finished, stopped (reason or absent), seconds,
# model_calls, usage_raw, cost_usd


def _varint(b, i):
    r = s = 0
    while True:
        x = b[i]; i += 1; r |= (x & 0x7f) << s; s += 7
        if x < 0x80:
            return r, i


def decode(b, path=(), out=None, depth=0):
    """Schema-less protobuf walk: [(field.path, int|str)]. Returns None if b is not a message."""
    out = [] if out is None else out
    i, mine = 0, []
    try:
        while i < len(b):
            k, i = _varint(b, i); f, t = k >> 3, k & 7
            if f == 0:
                return None
            if t == 0:
                v, i = _varint(b, i); mine.append((path + (f,), v))
            elif t in (1, 5):
                i += 8 if t == 1 else 4
            elif t == 2:
                n, i = _varint(b, i); sub = b[i:i + n]; i += n
                if i > len(b):
                    return None
                inner = decode(sub, path + (f,), [], depth + 1) if depth < 40 and n else None
                if inner is not None:
                    mine.extend(inner)
                else:
                    try:
                        mine.append((path + (f,), sub.decode()))
                    except UnicodeDecodeError:
                        mine.append((path + (f,), f"<{n} bytes>"))
            else:
                return None
    except IndexError:
        return None
    out.extend(mine)
    return out


def env(home: str = HOME) -> dict:
    hubs = sorted(glob.glob(os.path.join(home, "daemon", "hub_*.json")))
    if not hubs:
        raise AgentError("Antigravity is not running (no daemon/hub_*.json)")
    with open(hubs[-1]) as fh:
        hub = json.load(fh)
    return {**agent_env(), "ANTIGRAVITY_LS_ADDRESS": f"127.0.0.1:{hub['httpPort']}", "ANTIGRAVITY_CSRF_TOKEN": hub["csrfToken"]}


def read_store(cid: str, home: str = HOME) -> dict:
    """What Antigravity itself recorded for a conversation: model per call, raw usage, command outputs, completion."""
    tmp = tempfile.mkdtemp(prefix="agy-store-")
    try:
        for f in glob.glob(os.path.join(home, "conversations", cid + ".db*")):
            shutil.copy(f, tmp)                         # read a copy: the app keeps writing the original
        db = sqlite3.connect(os.path.join(tmp, cid + ".db"))
        calls = []
        for (blob,) in db.execute("select data from gen_metadata order by idx"):
            d = decode(blob) or []
            calls.append({"model_id": next((v for p, v in d if p == (1, 19)), None),
                          "model_display": next((v for p, v in d if p == (1, 21)), None),
                          "usage_raw_fields_1_4": {".".join(map(str, p[2:])): v for p, v in d if p[:2] == (1, 4) and isinstance(v, int)}})
        outputs = []
        for (payload,) in db.execute("select step_payload from steps order by idx"):
            outputs += [v for p, v in decode(payload or b"") or [] if p[-1] == 1 and isinstance(v, str) and v.startswith("Command exited")]
        done = db.execute("select count(*) from steps where status != 3").fetchone()[0] == 0
        db.close()
        return {"model_calls": calls, "command_outputs": outputs, "all_steps_done": done}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class Antigravity:
    """agent.run(prompt, workdir) -> record. One new conversation per run."""
    name = "antigravity"

    def __init__(self, model: str, timeout: float = 900, poll: float = 3, settle: float = 8, home: str = HOME, runner=None):
        self.model, self.timeout, self.poll, self.settle, self.home, self.runner = model, timeout, poll, settle, home, runner or run_cmd

    def run(self, prompt: str, workdir: str, title: str = "harness", stop=None) -> dict:
        refuse_costly(self.model)
        marker = os.path.join(workdir, DONE)
        if os.path.exists(marker):
            os.unlink(marker)
        full = (f"{prompt}\n\nWork only inside the directory {workdir}. Do not ask questions. "
                f"When you are completely finished, create an empty file named {DONE} in {workdir}.")
        t0 = time.time()
        try:
            r = self.runner([AGENTAPI, "new-conversation", f"--model={self.model}", f"--title={title}", full],
                            capture_output=True, text=True, env=env(self.home), timeout=60)
        except subprocess.TimeoutExpired:                 # the conversation may exist; its id is lost (see the spec: orphan risk)
            raise AgentError("agentapi new-conversation timed out") from None
        try:
            cid = json.loads(r.stdout)["response"]["newConversation"]["conversationId"]
        except (ValueError, KeyError, TypeError):
            raise AgentError(f"agentapi did not start a conversation (exit {r.returncode}): {(r.stderr or r.stdout)[:300]}") from None
        finished, stopped = False, None
        while time.time() - t0 < self.timeout:
            stopped = stop() if stop else None
            if stopped:
                break
            if os.path.exists(marker):
                finished = True
                end = time.time() + self.settle         # let the agent record its final step; a stop still ends it at once
                while time.time() < end and not (stop and stop()):
                    time.sleep(min(self.poll, 0.2))
                break
            time.sleep(self.poll)
        if os.path.exists(marker):
            os.unlink(marker)
        if stopped:
            return {"harness": self.name, "requested_agent": self.name, "requested_model": self.model, "models_used": [], "identity_source": "none",
                    "conversation_id": cid, "finished": False, "stopped": stopped, "seconds": round(time.time() - t0, 2), "model_calls": 0,
                    "usage_raw": [], "cost_usd": None}
        try:
            store = read_store(cid, self.home)
        except (sqlite3.Error, OSError) as e:
            raise AgentError(f"conversation store unreadable: {type(e).__name__}") from None
        models = sorted({c["model_id"] or c["model_display"] for c in store["model_calls"] if c["model_id"] or c["model_display"]})
        return {"harness": self.name, "requested_agent": self.name, "requested_model": self.model, "models_used": models,
                "identity_source": "execution_record" if models else "none", "conversation_id": cid,
                "finished": finished, "seconds": round(time.time() - t0, 2), "model_calls": len(store["model_calls"]),
                "usage_raw": [c["usage_raw_fields_1_4"] for c in store["model_calls"]], "cost_usd": None,
                "all_steps_done": store["all_steps_done"], "command_outputs": store["command_outputs"][-5:]}


ADAPTERS = {"antigravity": Antigravity, "claude-code": ClaudeCode, "claude-desktop": BridgeAgent, "api": ApiAgent}      # another agent = one class with `run` + one entry here


def make_agent(kind: str, model: str, **kw) -> CodingAgent:
    """The configured adapter (HARNESS_AGENT), or AgentError naming the ones that exist."""
    if kind not in ADAPTERS:
        raise AgentError(f"unknown coding agent {kind!r}; available: {sorted(ADAPTERS)}")
    return ADAPTERS[kind](model, **kw)

