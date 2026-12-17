"""A fake GitHub (REST by URL, real bare git repos for pushes), scripted fake agents and a rig that wires them to the pipeline. No network,
no real agent, no model."""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess

from harness import gitops
from harness.agent import ADAPTERS
from harness.pipeline import Pipeline, PipelineConfig, GitHubGateway
from harness.router import load_routes
from harness.store import Store

BOT = "vdh-bot"
GOOD = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + 32\n"
BUGGY = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + (32 if c in (100, -40) else 30)\n"      # passes its own tests, wrong elsewhere
TESTS = "from temperature import celsius_to_fahrenheit as f\ndef test_a():\n    assert f(100) == 212\n"
C2F = "temperature:celsius_to_fahrenheit"
EXPECT = 98.186
CASES = {"cases": [{"call": C2F, "args": [-40], "expect": -40, "covers": "c2f"},
                   {"call": C2F, "args": [36.77], "expect": EXPECT, "tol": 1e-6, "covers": "body"}]}
RULES = {"c2f": "celsius_to_fahrenheit converts C to F", "body": "body temperature is handled"}
ROUTES = {"checks": {"agent": "fake", "model": "m-check", "accepts": ["id-check"]},
          "analyse": {"agent": "fake", "model": "m-build", "accepts": ["id-build"]},
          "plan": {"agent": "fake", "model": "m-build", "accepts": ["id-build"]},
          "implement": {"agent": "fake", "model": "m-build", "accepts": ["id-build"]}}


class R:
    def __init__(self, status, data):
        self.status_code, self._d, self.headers = status, data, {}

    def json(self):
        return self._d


class FakeGitHub:
    def __init__(self, tmp, login=BOT):
        self.tmp, self.login, self.calls = str(tmp), login, []
        self.repos, self.issues, self.files, self.failures = {}, {}, {}, []   # failures: [(METHOD, regex, status)] consumed once
        self.lose = []                                                        # [(METHOD, regex)]: do the work, then lose the response

    # -- dispatch
    def _do(self, method, url, **kw):
        path = url.split("api.github.com", 1)[1].split("?")[0]
        self.calls.append((method, path))
        for f in list(self.failures):
            if f[0] == method and re.search(f[1], path):
                self.failures.remove(f)
                return R(f[2], {"message": "injected failure"})
        if path == "/user":
            return R(200, {"login": self.login, "type": "User"})
        m = re.match(r"^/repos/([^/]+/[^/]+)/contents/(.+)$", path)
        if m:
            return self._contents(method, m.group(1), m.group(2), kw)
        m = re.match(r"^/repos/([^/]+/[^/]+)/issues$", path)
        if m:
            full = m.group(1)
            if method == "GET":
                pm = re.search(r"[?&]page=(\d+)", url); page = int(pm.group(1)) if pm else 1
                return R(200, self.issues.get(full, [])[(page - 1) * 100:page * 100])
            lst = self.issues.setdefault(full, [])
            lst.append({"number": len(lst) + 1, "title": kw["json"]["title"], "body": kw["json"]["body"], "html_url": f"https://github.com/{full}/issues/{len(lst) + 1}",
                        "user": {"login": self.login}})
            return R(201, lst[-1])
        m = re.match(r"^/repos/([^/]+/[^/]+)$", path)
        if m:
            r = self.repos.get(m.group(1))
            return R(200, r) if r else R(404, {"message": "Not Found"})
        m = re.match(r"^/(?:user|orgs/([^/]+))/repos$", path)
        if m and method == "POST":
            owner = m.group(1) or self.login
            full = f"{owner}/{kw['json']['name']}"
            if full in self.repos:
                return R(422, {"message": "name already exists on this account"})
            bare = os.path.join(self.tmp, "remotes", full + ".git")
            os.makedirs(bare)
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", bare], check=True)
            self.repos[full] = {"full_name": full, "owner": {"login": owner}, "private": kw["json"]["private"], "description": kw["json"].get("description", ""),
                                "html_url": f"https://github.com/{full}", "clone_url": f"file://{bare}"}
            return R(201, self.repos[full])
        return R(404, {"message": f"unhandled {method} {path}"})

    def _contents(self, method, full, path, kw):
        key = (full, path)
        if method == "GET":
            f = self.files.get(key)
            return R(200, {"content": f["content"], "sha": f["sha"]}) if f else R(404, {"message": "Not Found"})
        body = kw["json"]
        old = self.files.get(key)
        if old and body.get("sha") != old["sha"]:
            return R(409, {"message": "sha mismatch"})
        n = (old["n"] + 1) if old else 1
        self.files[key] = {"content": body["content"], "sha": f"blob-{abs(hash(key)) % 10**6}-{n}", "n": n}
        self.commits = getattr(self, "commits", 0) + 1
        return R(201, {"commit": {"sha": f"commit-{self.commits}"}, "content": {"sha": self.files[key]["sha"]}})

    def _maybe_lose(self, method, url, **kw):
        r = self._do(method, url, **kw)
        path = url.split("api.github.com", 1)[1].split("?")[0]
        for f in list(self.lose):
            if f[0] == method and re.search(f[1], path):
                self.lose.remove(f)
                import httpx
                raise httpx.ReadTimeout("response lost")
        return r

    def get(self, url, **kw): return self._maybe_lose("GET", url, **kw)
    def post(self, url, **kw): return self._maybe_lose("POST", url, **kw)
    def put(self, url, **kw): return self._maybe_lose("PUT", url, **kw)

    def gateway(self):
        return GitHubGateway(token="test-token", http={"get": self.get, "post": self.post, "put": self.put})

    # -- inspection
    def writes(self): return [c for c in self.calls if c[0] in ("POST", "PUT")]
    def issue_count(self): return sum(len(v) for v in self.issues.values())
    def file(self, full, path): return json.loads(base64.b64decode(self.files[(full, path)]["content"]))
    def remote_log(self, full): return subprocess.run(["git", "--git-dir", self.repos[full]["clone_url"][7:], "log", "--format=%H%n%B%x00", "main"], capture_output=True, text=True).stdout


class ScriptAgent:
    """Writes the files its script says for each call, then reports a record like a real adapter would."""
    def __init__(self, name="fake", model_id="id-build", scripts=None, finished=True, source="execution_record", on_run=None, harness=None, models=None):
        self.name, self.model, self.scripts, self.finished, self.source, self.on_run = name, model_id, list(scripts or [{}]), finished, source, on_run
        self.harness, self.models, self.prompts, self.stops = harness or name, models, [], []

    def run(self, prompt, workdir, title="", stop=None):
        self.prompts.append(prompt)
        self.stops.append(stop)
        if self.on_run:
            self.on_run(len(self.prompts), workdir, stop)
        reason = stop() if stop else None
        if reason:
            return {"harness": self.harness, "models_used": [], "identity_source": "none", "finished": False, "stopped": reason}
        files = self.scripts[min(len(self.prompts) - 1, len(self.scripts) - 1)]
        for p, c in files.items():
            os.makedirs(os.path.dirname(os.path.join(workdir, p)) or workdir, exist_ok=True)
            open(os.path.join(workdir, p), "w").write(c if isinstance(c, str) else json.dumps(c))
        return {"harness": self.harness, "requested_agent": self.name, "models_used": self.models if self.models is not None else [self.model],
                "identity_source": self.source, "conversation_id": f"conv-{len(self.prompts)}", "finished": self.finished, "seconds": 0.01,
                "model_calls": 1, "usage_raw": [], "cost_usd": None}


class Rig:
    def __init__(self, tmp_path, monkeypatch, routes=None, cases=CASES, builder_files=None, planted=None, **cfg):
        monkeypatch.setenv("HARNESS_WORKDIR", str(tmp_path / "work"))
        monkeypatch.setenv("HARNESS_GITHUB_LOGIN", BOT)
        self.tmp = tmp_path
        self.gh = FakeGitHub(tmp_path)
        self.store = Store(str(tmp_path / "h.db"))
        self.checker = ScriptAgent(model_id="id-check", scripts=[{"checks.json": cases}])
        self.analyst = ScriptAgent(scripts=[{"docs/analysis.md": "analysis text"}])
        self.planner = ScriptAgent(scripts=[{"docs/plan.md": "plan text"}])
        self.builder = ScriptAgent(scripts=[builder_files or {"temperature.py": GOOD, "test_temperature.py": TESTS}])
        self.agents = {"checks": self.checker, "analyse": self.analyst, "plan": self.planner, "implement": self.builder}
        self.cfg = PipelineConfig(ledger_dir=str(tmp_path / "ledger"), control_dir=str(tmp_path / "control"), evidence_dir=str(tmp_path / "ev"),
                                  checks_repo=f"{BOT}/vdh-checks", owner=BOT, allow_writes=True, **cfg)
        self.routes = load_routes(routes or ROUTES, list(ADAPTERS) + ["fake"])
        self.spec = {"product": "temp", "order_id": "order-1", "brief": "Build a temperature converter.", "rules": dict(RULES), "planted": planted}
        self.now = [1_800_000_000.0]
        self.pipeline = self.make()

    def make(self):
        return Pipeline(self.cfg, self.store, self.routes, github=self.gh.gateway(), agents=self.agents, now=lambda: self.now[0])

    def run(self, **kw):
        return self.pipeline.run(self.spec, **kw)

    def ledger(self, run_id):
        p = os.path.join(self.cfg.ledger_dir, f"{run_id}.jsonl")
        return [json.loads(l) for l in open(p)] if os.path.exists(p) else []

    def stages(self, run_id):
        return [(l["stage"], l["outcome"]) for l in self.ledger(run_id) if not l.get("summary")]

    def kill(self, name="KILL"):
        os.makedirs(self.cfg.control_dir, exist_ok=True)
        open(os.path.join(self.cfg.control_dir, name), "w").write("")
