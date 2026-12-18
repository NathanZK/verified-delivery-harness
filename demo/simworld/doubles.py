"""The factory with PIPELINE=1 over the real simworld relay, where ONLY the coding agents and GitHub are deterministic test doubles.

NOT a model-backed run. No model call, no network beyond localhost, no GitHub, no credentials. The agents are `tests/pipeline_support.ScriptAgent`
subclasses that write fixed files; GitHub is `tests/pipeline_support.FakeGitHub` (REST by URL in memory, real local bare git repos for pushes).
Everything else is the real code: the relay transport, the world MCP over HTTPS, Core, the store, the pipeline stages (preflight, analyse, plan,
implement, freeze, checks, evaluate, planted, release), the deploy of the released app as a process, the change-order rebuild and traffic switch.

  python -m demo.simworld.doubles serve [--builder good|wrong] [--kill-in ROLE] [--crash-in ROLE] [--slow-implement S]     # the harness process
  python -m demo.simworld.doubles scenario NAME --out DIR     # NAME: happy | kill | budget | wrong | crash | deadline; starts the world and harness itself

`serve` reads the same environment as `python -m harness` (HARNESS_DB, EVIDENCE_DIR, SIMHOURS_RELAY_*, BUDGET_*, ...), run from the repository root.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
TESTS = '''from app import LIMIT_CENTS, decide, idempotency_key

OK = {"exists": True, "frozen": False}


def test_credit_within_the_limit():
    assert decide(1000, LIMIT_CENTS, OK)["action"] == "credit"


def test_frozen_or_unknown_is_refused():
    assert decide(1000, LIMIT_CENTS, {"exists": True, "frozen": True})["rule"] == "R3"
    assert decide(1000, LIMIT_CENTS, None)["rule"] == "R3"


def test_key_is_derived_from_the_request_id():
    assert idempotency_key("r-1") == "credit:r-1"
'''
OK_ACCT = {"exists": True, "frozen": False, "balance_cents": 10000}
CREDIT, R2, R3 = {"action": "credit", "rule": "R1"}, {"action": "reject", "rule": "R2"}, {"action": "reject", "rule": "R3"}
D = "app:decide"
CASES = {"cases": [  # the hidden checks the `checks` double writes: the rules of demo/simworld/product.py, one or more cases each
    {"call": D, "args": [1000, 5000, OK_ACCT], "expect": CREDIT, "covers": "R1"},
    {"call": D, "args": [5000, 5000, OK_ACCT], "expect": CREDIT, "covers": "R1"},
    {"call": D, "args": [2000, 2000, OK_ACCT], "expect": CREDIT, "covers": "R1"},
    {"call": D, "args": [5001, 5000, OK_ACCT], "expect": R2, "covers": "R2"},
    {"call": D, "args": [2001, 2000, OK_ACCT], "expect": R2, "covers": "R2"},
    {"call": D, "args": [1000, 5000, {"exists": True, "frozen": True}], "expect": R3, "covers": "R3"},
    {"call": D, "args": [1000, 5000, None], "expect": R3, "covers": "R3"},
    {"call": D, "args": [0, 5000, OK_ACCT], "expect": R3, "covers": "R3"},
    {"call": D, "args": [9999, 5000, None], "expect": R3, "covers": "R3"},                       # R3 wins over R2
    {"call": "app:idempotency_key", "args": ["req-9"], "expect": "credit:req-9", "covers": "R4"},
    {"call": D, "args": [1000, 5000, OK_ACCT], "expect": CREDIT, "repeat": 2, "covers": "R4"},   # a repeated decision never changes
]}
ROUTES = {"checks": {"agent": "fake", "model": "m-check", "accepts": ["id-check"]},
          **{r: {"agent": "fake", "model": "m-build", "accepts": ["id-build"]} for r in ("analyse", "plan", "implement")}}


def builder_files(prompt: str, wrong: bool = False) -> dict:
    """The correct app (or, `wrong`, one that ignores the credit limit but passes its own tests). A change order in the brief sets the limit."""
    src = open(os.path.join(HERE, "credit_app.py")).read()
    limits = re.findall(r"credit limit is (\d+) cents", prompt)
    if limits:
        src = src.replace("LIMIT_CENTS = 5000", f"LIMIT_CENTS = {int(limits[-1])}", 1)
    if wrong:
        src = src.replace('return {"action": "reject", "rule": "R2"} if amount_cents > limit_cents else {"action": "credit", "rule": "R1"}',
                          'return {"action": "credit", "rule": "R1"}', 1)
        assert "if amount_cents > limit_cents" not in src
    return {"app.py": src, "test_app.py": TESTS}


def make_agents(state_dir: str, builder="good", kill_in=None, crash_in=None, slow_implement=0.0) -> dict:
    from tests.pipeline_support import ScriptAgent
    control = os.path.join(state_dir, "control")
    log = os.path.join(state_dir, "agents.jsonl")

    def hook(role):
        def on_run(n, workdir, stop):
            with open(log, "a") as f:
                f.write(json.dumps({"role": role, "call": n, "pid": os.getpid(), "at": round(time.time(), 2)}) + "\n")
            if role == kill_in:
                os.makedirs(control, exist_ok=True)
                open(os.path.join(control, "KILL"), "w").close()                      # the operator's kill switch, engaged mid-stage
            if role == crash_in and not os.path.exists(os.path.join(state_dir, "crashed")):
                open(os.path.join(state_dir, "crashed"), "w").close()
                os._exit(9)                                                           # the harness process dies in the middle of the stage
            if role == "implement" and slow_implement:
                time.sleep(slow_implement)
        return on_run

    class Builder(ScriptAgent):
        def run(self, prompt, workdir, title="", stop=None):
            self.scripts = [builder_files(prompt, builder == "wrong")]
            return super().run(prompt, workdir, title, stop)
    return {"checks": ScriptAgent(model_id="id-check", scripts=[{"checks.json": CASES}], on_run=hook("checks")),
            "analyse": ScriptAgent(scripts=[{"docs/analysis.md": "analysis (scripted double)"}], on_run=hook("analyse")),
            "plan": ScriptAgent(scripts=[{"docs/plan.md": "plan (scripted double)"}], on_run=hook("plan")),
            "implement": Builder(on_run=hook("implement"))}


def make_pipeline(store, state_dir: str, **opts):
    from harness.agent import ADAPTERS
    from harness.pipeline import Pipeline, PipelineConfig
    from harness.router import load_routes
    from tests.pipeline_support import BOT, FakeGitHub
    for k, v in {"HARNESS_WORKDIR": os.path.join(state_dir, "work"), "HARNESS_GITHUB_LOGIN": BOT, "HARNESS_CHECKS_REPO": f"{BOT}/vdh-checks",
                 "HARNESS_ALLOW_GITHUB_WRITES": "1", "LEDGER_DIR": os.path.join(state_dir, "ledger"), "CONTROL_DIR": os.path.join(state_dir, "control")}.items():
        os.environ.setdefault(k, v)
    return Pipeline(PipelineConfig.from_env(), store, load_routes(ROUTES, list(ADAPTERS) + ["fake"]),
                    github=FakeGitHub(os.path.join(state_dir, "github")).gateway(), agents=make_agents(state_dir, **opts))


def serve(a) -> None:
    """What harness/__main__.py does, with the pipeline built from the doubles instead of Pipeline.from_env."""
    from harness.config import Config
    from harness.core import Core
    from harness.product import load_product
    from harness.relay import RelayRunner
    from harness.store import Store
    cfg = Config.from_env()
    assert cfg.transport == "relay" and cfg.pipeline, "TRANSPORT=relay and PIPELINE=1 are expected"
    os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
    store = Store(cfg.db_path)
    pipe = make_pipeline(store, a.state_dir, builder=a.builder, kill_in=a.kill_in, crash_in=a.crash_in, slow_implement=a.slow_implement)
    runner = RelayRunner(Core(cfg, store, load_product(os.environ["HARNESS_PRODUCT"]), pipeline=pipe), store, cfg)
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    runner.start()
    print("relay transport running (pipeline on, agents and GitHub are test doubles)", flush=True)
    try:
        done.wait()
    except KeyboardInterrupt:
        pass
    runner.stop()


# ---- orchestration: the real world server and the real harness process, driven by the simulated client ---------------------------------

PY = sys.executable


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Stack:
    """A world server process and a harness process under `root` (scratch). The harness can be stopped and started again on the same state."""

    def __init__(self, root: str, drop_ack=True, **env):
        self.root, self.env, self.world_dir = root, env, os.path.join(root, "world")
        self.certs = os.path.join(root, "certs")
        os.makedirs(root, exist_ok=True)
        subprocess.run(["bash", os.path.join(HERE, "certs.sh"), self.certs], check=True, capture_output=True)
        port = free_port()
        cmd = [PY, "-m", "demo.simworld.server", "--port", str(port), "--state-dir", self.world_dir, "--certs-dir", self.certs, "--reoffer-s", "0.4"]
        if drop_ack:
            cmd += ["--drop-first-ack-for", "deliver:acct-503"]
        self.world = subprocess.Popen(cmd, cwd=ROOT, stdout=open(os.path.join(root, "world.log"), "w"), stderr=subprocess.STDOUT)
        end = time.time() + 30
        while time.time() < end:
            try:
                socket.create_connection(("127.0.0.1", port), 0.5).close()
                if os.path.exists(os.path.join(self.world_dir, "secrets.json")):
                    break
            except OSError:
                time.sleep(0.2)
        else:
            raise RuntimeError("the world did not start")
        self.harness = None
        self.logs = 0

    def start_harness(self, *args, **env):
        e = {**os.environ, "TRANSPORT": "relay", "PIPELINE": "1", "HARNESS_PRODUCT": "demo.simworld.product:CreditDeskProduct",
             "HARNESS_DB": os.path.join(self.root, "harness", "harness.db"), "EVIDENCE_DIR": os.path.join(self.root, "harness", "evidence"),
             "REPO_DIR": ROOT, **self.env, **env}
        for line in open(os.path.join(self.world_dir, "harness.env")):
            k, _, v = line.strip().partition("=")
            e[k] = v.strip("'")
        self.logs += 1
        log = os.path.join(self.root, f"harness-{self.logs}.log")
        self.harness = subprocess.Popen([PY, "-m", "demo.simworld.doubles", "serve", "--state-dir", self.root, *args], cwd=ROOT, env=e,
                                        stdout=open(log, "w"), stderr=subprocess.STDOUT)
        end = time.time() + 60
        while time.time() < end and self.harness.poll() is None:
            if "relay transport running" in open(log).read():
                return
            time.sleep(0.2)
        raise RuntimeError("the harness did not start: " + open(log).read()[-800:])

    def stop_harness(self):
        if self.harness and self.harness.poll() is None:
            self.harness.terminate()
            try:
                self.harness.wait(10)
            except subprocess.TimeoutExpired:
                self.harness.kill()

    def stop(self):
        self.stop_harness()
        self.world.terminate()
        try:
            self.world.wait(10)
        except subprocess.TimeoutExpired:
            self.world.kill()

    def client(self):
        from demo.simworld.client import Client
        return Client(self.world_dir)

    def ledger(self) -> list:
        d = os.path.join(self.root, "ledger")
        return [json.loads(l) for f in sorted(os.listdir(d)) if f.endswith(".jsonl") for l in open(os.path.join(d, f))] if os.path.isdir(d) else []


def wait_terminal(c, order_id: str, total: float, every: float = 1.0) -> dict:
    end = time.monotonic() + total
    while True:
        st = c.status(order_id)
        if st.get("state") in ("live", "failed") or time.monotonic() >= end:
            return st
        time.sleep(every)


def run_scenario(name: str, root: str) -> dict:
    """Run one scenario end to end; returns {scenario, expect, observed, ok, ...}. Never raises on a scenario's own failure."""
    flags = {"kill": ["--kill-in", "implement"], "wrong": ["--builder", "wrong"], "crash": ["--crash-in", "implement"], "deadline": ["--slow-implement", "4"]}.get(name, [])
    env = {"budget": {"BUDGET_AGENT_RUNS": "2"}, "deadline": {"BUDGET_SECONDS": "2"}}.get(name, {})
    st = Stack(root, drop_ack=(name == "happy"))
    out = {"scenario": name, "agents_and_github": "deterministic test doubles; NOT a model-backed run"}
    try:
        st.start_harness(*flags, **env)
        c = st.client()
        if name == "happy":
            res = c.script(2.0, 300.0, 300.0)
            out.update(expect="the client script passes: order live via the pipeline as 1.0.0, deliveries served, change order rebuilt and switched to 2.0.0",
                       observed={"ok": res["ok"], "reasons": res["reasons"], "seconds": res["seconds"]}, ok=res["ok"])
        else:
            order = c.submit()["order_id"]
            if name == "crash":
                st.harness.wait(120)                                                  # the double ends the process mid-implement
                out["harness_exit_code"] = st.harness.returncode
                st.start_harness(*flags, **env)                                       # same database, same ledger: resume
            final = wait_terminal(c, order, 240)
            world = c.state()
            delivery = c.deliver("req-x", "acct-1", 1000) if final.get("state") != "live" else None
            out.update(order_id=order, final_status=final, mark_build_complete_calls=world["tool_calls"].get("world:mark_build_complete", 0),
                       build_reported=world["build"], delivery_while_not_live=delivery)
            if name == "crash":
                runs = [json.loads(l) for l in open(os.path.join(root, "agents.jsonl"))]
                per = {r: sum(1 for x in runs if x["role"] == r) for r in ("analyse", "plan", "implement", "checks")}
                stages = [(l["stage"], l["outcome"]) for l in st.ledger() if not l.get("summary")]
                d, pids = c.deliver("req-1", "acct-1", 1000), sorted({x["pid"] for x in runs})
                out.update(agent_invocations=per, stages=stages, harness_pids=pids, delivery_after_resume=d,
                           expect="live after a restart; analyse and plan not run again; the interrupted implement run once more",
                           ok=final.get("state") == "live" and per["analyse"] == 1 and per["plan"] == 1 and per["implement"] == 2 and d["status"] == "handled"
                           and len(pids) == 2 and world["tool_calls"].get("world:mark_build_complete") == 1)
            else:
                want = {"kill": "kill_switch", "budget": "budget_runs", "wrong": "verdict_failed", "deadline": "budget_time"}[name]
                reasons = [l.get("reason") for l in st.ledger() if l.get("summary")]
                out.update(expect=f"order failed, nothing reported live (no mark_build_complete), pipeline reason {want}", pipeline_reasons=reasons,
                           ok=final.get("state") == "failed" and not out["mark_build_complete_calls"] and not world["build"] and reasons == [want]
                           and delivery["status"] == "rejected")
        return out
    finally:
        out["ledger_stages"] = [(l["stage"], l["outcome"]) for l in st.ledger() if not l.get("summary")]
        st.stop()
        collect(root, out)


def collect(root: str, out: dict):
    """Copy the evidence worth keeping into <root>/evidence (never the keys, tokens or the world's secrets file)."""
    dst = os.path.join(root, "evidence")
    shutil.rmtree(dst, ignore_errors=True)
    os.makedirs(dst)
    ev = os.path.join(root, "harness", "evidence")
    if os.path.isdir(ev):
        shutil.copytree(ev, dst, dirs_exist_ok=True)
    if os.path.isdir(os.path.join(root, "ledger")):
        shutil.copytree(os.path.join(root, "ledger"), os.path.join(dst, "ledger"))
    for src, name in ((os.path.join(root, "world", "calls.jsonl"), "calls.jsonl"), (os.path.join(root, "world", "client_summary.json"), "client_summary.json"),
                      (os.path.join(root, "agents.jsonl"), "agent_invocations.jsonl")):
        if os.path.exists(src):
            shutil.copy(src, os.path.join(dst, name))
    db = os.path.join(root, "harness", "harness.db")
    if os.path.exists(db):
        r = subprocess.run([PY, os.path.join(ROOT, "scripts", "diag.py"), db], capture_output=True, text=True, cwd=ROOT)
        open(os.path.join(dst, "diag.txt"), "w").write(r.stdout + r.stderr)
    json.dump(out, open(os.path.join(dst, "scenario.json"), "w"), indent=1, default=str)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--state-dir", required=True)
    s.add_argument("--builder", choices=("good", "wrong"), default="good")
    s.add_argument("--kill-in"); s.add_argument("--crash-in")
    s.add_argument("--slow-implement", type=float, default=0.0)
    r = sub.add_parser("scenario")
    r.add_argument("name", choices=("happy", "kill", "budget", "wrong", "crash", "deadline"))
    r.add_argument("--out", required=True, help="scratch directory for the run; the evidence is collected under OUT/evidence")
    a = ap.parse_args(argv)
    if a.cmd == "serve":
        serve(a)
        return 0
    out = run_scenario(a.name, os.path.abspath(a.out))
    print(json.dumps({k: out[k] for k in ("scenario", "ok", "expect") if k in out}, indent=1))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
