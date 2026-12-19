"""The build pipeline: one order becomes a released, traceable version in a product repository.

  preflight -> analyse -> plan -> implement -> freeze -> checks -> evaluate -> (planted bugs) -> release

The hidden checks are written only AFTER the builder's tree is frozen: copied to a harness-owned snapshot (what is examined AND what is released, one file set)
with its digest recorded. No check, examiner prompt or examiner transcript exists while any builder-side session can run. This is a time ordering, not an
operating-system boundary: coding agents run as the harness's own user (see README, Isolation).

Responsibilities are split three ways. The ROUTER (harness/router.py) says which agent and model serve a role and whether the model that
actually ran is acceptable. An ADAPTER (one class per coding agent, registered in harness/agent.py) runs one coding agent. This module is the HARNESS: it orders the
stages, writes the ledger, enforces budget, kill switch and model separation, judges the result and releases. It names no agent or model.

Decisions that matter (the spec is docs/staging/specs/2026-12-17-build-pipeline.md):
- The hidden checks are written by the `checks` role from the client's rules only, stored at once in the bot's private checks repository, and
  fetched back only to evaluate. They are never in a workspace, prompt, ledger, kv, issue or error text. The verdict is computed here; the
  builder learns nothing from it.
- Nothing is released without a passing verdict recorded for the same files (tree digest) and the same stored checks (blob sha).
- Every external effect (repo, issue, checks file, commit) is probed before it is done and recorded after, so a lost response or a crash
  never creates a second one; calling run() again resumes. Spend is counted before an agent starts, so a crash cannot undercount it.
- Run states: running -> released | failed | refused | stopped. `released` and `refused` are final; `failed` and `stopped` can be resumed.
- A stop (kill file, run budget, time budget) is checked before every stage and agent run and inside the agent's wait loop. The harness then
  does nothing further. It cannot cancel an agent conversation that is already running (see README, Isolation).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field

from harness import contract as ct
from harness import examiner, gitops, isolation as iso
from harness.agent import ADAPTERS, AgentError, make_agent
from harness.build import build, read_files, read_files_report
from harness.product import ProductError, rules_digest, validate_rules
from harness.router import ESCALATE, IdentityError, REQUIRED as REQUIRED_ROLES, RouteError, Routes, Separation, identity_check, load_routes
from harness.store import MICRO_USD, _to_micro_floor, scope

HARD_LOWCOST_USD = 0.70
HARD_PREMIUM_USD = 0.30
HARD_PAID_CEILING_USD = 1.00
HARD_TIER_CAPS = {"lowcost": HARD_LOWCOST_USD, "premium": HARD_PREMIUM_USD}


def _validate_usd(name: str, val, hard_max: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name}: must be a finite number in [0, {hard_max:.2f}], got {val!r}")
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"{name}: must be finite, got {val!r}")
    if fval < 0:
        raise ValueError(f"{name}: must be >= 0, got {fval}")
    if fval > hard_max:
        raise ValueError(f"{name}: {fval:.2f} exceeds hard ceiling ${hard_max:.2f}")
    return fval


def _parse_env_usd(env, key: str, default: float, hard_max: float) -> float:
    if key not in env or env[key] is None:
        return _validate_usd(key, default, hard_max)
    raw = env[key]
    if isinstance(raw, bool):
        raise ValueError(f"{key}: boolean value is not allowed ({raw!r})")
    if isinstance(raw, (int, float)):
        return _validate_usd(key, raw, hard_max)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{key}: invalid numeric value {raw!r}")
    try:
        parsed = float(raw.strip())
    except ValueError:
        raise ValueError(f"{key}: invalid numeric value {raw!r}") from None
    return _validate_usd(key, parsed, hard_max)

STAGE_OUTCOMES = ("ok", "tests_failed", "bad_answer", "agent_error", "agent_unfinished", "model_substituted", "verdict_failed", "git_error", "refused", "stopped")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_ACTIVE: set[str] = set()                      # runs in progress in this process (one harness process per database is assumed; see README)
_ACTIVE_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()                   # one pipeline run at a time per process: the examiner kills the builder role's processes, and Sim Hours allows one open run
FINAL_CODES = ("scrub_failed", "isolation_violation")    # outcomes that end a run for good (state `refused`); resume cannot reach a release from them
RUN_KEY = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")
CALL = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,120}:[A-Za-z_][A-Za-z0-9_]{0,60}")
SHADOW_NAMES = set(iso.SHADOWED) | {"sitecustomize", "usercustomize"}
INTEGRITY = ("model_substituted", "scrub_failed", "isolation_violation", "rules_changed")     # never passed over, learning release or not


def _is_code(path: str) -> bool:
    name = os.path.basename(path)
    return name.endswith(".py") and not name.startswith("test_") and not name.endswith("_test.py") and name != "conftest.py"


@dataclass
class PipelineConfig:
    ledger_dir: str = "ledger"
    control_dir: str = ""                      # holds KILL / KILL-<run_id>; default <iso.root_dir()>/harness/control
    evidence_dir: str = "."
    budget_seconds: float = 3600.0
    budget_runs: int = 12
    checks_repo: str = ""                      # owner/name of the bot's private checks repository
    owner: str = ""                            # account that owns the product repositories (default: the bot login)
    allow_writes: bool = False                 # the owner's go-ahead for writes to GitHub
    git_name: str = "verified-delivery-harness"
    git_email: str = "harness@invalid.local"
    max_rounds: int = 3
    noncritical_rules: tuple = ()              # RELEASE_NONCRITICAL_RULES=id,id: operator-named rules whose failed checks may ship; never a high-risk rule
    checks_see_signatures: bool = False        # CHECKS_SEE_SIGNATURES=1: the examiner is told function and argument names, nothing else
    interface: list = field(default_factory=list)  # HARNESS_INTERFACE_FILE (harness/contract.py): functions both the builder and the checks are held to
    extra: dict = field(default_factory=dict)
    # escalation (route `implement.escalate`): at most this many extra implement attempts per task (0 to 2); paid tiers only when allowed
    escalate_runs: int = 1
    allow_paid: bool = False
    allow_premium: bool = False
    lowcost_usd: float = HARD_LOWCOST_USD           # cumulative over all runs, per tier (hard ceiling: $0.70)
    premium_usd: float = HARD_PREMIUM_USD           # hard ceiling: $0.30
    paid_ceiling_usd: float = HARD_PAID_CEILING_USD # over all paid tiers together (hard ceiling: $1.00; $2 reserve stays inaccessible)
    paid_per_run: int = 2               # paid escalations per overall run (a Sim Hours run: its order and its change orders)
    learning_release: bool = False      # LEARNING_RELEASE=1, simulated exercises only: no quality result blocks a release; every defect is recorded and the release is marked

    def __post_init__(self):
        self.escalate_runs = min(2, max(0, int(self.escalate_runs)))
        self.lowcost_usd = _validate_usd("lowcost_usd", self.lowcost_usd, HARD_LOWCOST_USD)
        self.premium_usd = _validate_usd("premium_usd", self.premium_usd, HARD_PREMIUM_USD)
        self.paid_ceiling_usd = _validate_usd("paid_ceiling_usd", self.paid_ceiling_usd, HARD_PAID_CEILING_USD)
        self.paid_per_run = max(0, int(self.paid_per_run))

    @classmethod
    def from_env(cls, env=None) -> "PipelineConfig":
        e = os.environ if env is None else env
        def num(k, d, cast):
            try:
                v = cast(e.get(k) or d)
                return v if math.isfinite(v) else d
            except (TypeError, ValueError):
                return d
        return cls(ledger_dir=e.get("LEDGER_DIR", "ledger"), control_dir=e.get("CONTROL_DIR", ""), evidence_dir=e.get("EVIDENCE_DIR", "."),
                   budget_seconds=num("BUDGET_SECONDS", 3600, float), budget_runs=num("BUDGET_AGENT_RUNS", 12, int),
                   checks_repo=(e.get("HARNESS_CHECKS_REPO") or "").strip(), owner=(e.get("HARNESS_PRODUCT_OWNER") or e.get("HARNESS_GITHUB_LOGIN") or "").strip(),
                   allow_writes=e.get("HARNESS_ALLOW_GITHUB_WRITES") == "1", git_name=e.get("HARNESS_GIT_NAME", "verified-delivery-harness"),
                   git_email=e.get("HARNESS_GIT_EMAIL", "harness@invalid.local"),
                   escalate_runs=min(2, max(0, num("ESCALATE_MAX_RUNS", 1, int))), allow_paid=e.get("ESCALATE_ALLOW_PAID") == "1",
                   allow_premium=e.get("ESCALATE_ALLOW_PREMIUM") == "1",
                   noncritical_rules=tuple(x.strip() for x in (e.get("RELEASE_NONCRITICAL_RULES") or "").split(",") if x.strip()),
                   checks_see_signatures=e.get("CHECKS_SEE_SIGNATURES") == "1",
                   interface=ct.load(e["HARNESS_INTERFACE_FILE"]) if e.get("HARNESS_INTERFACE_FILE") else [],
                   lowcost_usd=_parse_env_usd(e, "ESCALATE_LOWCOST_USD", HARD_LOWCOST_USD, HARD_LOWCOST_USD),
                   premium_usd=_parse_env_usd(e, "ESCALATE_PREMIUM_USD", HARD_PREMIUM_USD, HARD_PREMIUM_USD),
                   paid_ceiling_usd=_parse_env_usd(e, "ESCALATE_PAID_CEILING_USD", HARD_PAID_CEILING_USD, HARD_PAID_CEILING_USD),
                   paid_per_run=max(0, num("ESCALATE_PAID_PER_RUN", 2, int)),
                   learning_release=e.get("LEARNING_RELEASE") == "1")


class GitHubGateway:
    """The GitHub calls the pipeline makes, over gitops (which checks the bot identity before every write). `http` may inject get/post/put."""

    def __init__(self, token: str | None = None, http: dict | None = None):
        self.token, self.http = token, http or {}

    def _tok(self):
        return self.token or gitops.token_from_env()

    def check_identity(self):
        return gitops.check_identity(self._tok(), get=self.http.get("get"))

    def get_repo(self, full):
        return gitops.github_get_repo(self._tok(), full, get=self.http.get("get"))

    def create_repo(self, name, org, description):
        return gitops.github_create_repo(self._tok(), name, org=org, post=self.http.get("post"), get=self.http.get("get"), description=description)

    def list_issues(self, full):
        return gitops.github_list_issues(self._tok(), full, get=self.http.get("get"))

    def create_issue(self, full, title, body):
        return gitops.github_create_issue(self._tok(), full, title, body, post=self.http.get("post"), get=self.http.get("get"))

    def checks_put(self, repo, path, data, message):
        return gitops.checks_put(repo, path, data, message, token=self._tok(), get=self.http.get("get"), put=self.http.get("put"), skip_equal=True)

    def checks_stat(self, repo, path):
        return gitops.checks_stat(repo, path, token=self._tok(), get=self.http.get("get"))

    def push(self, repo_dir, remote_url, branch="main"):
        self.check_identity()                                    # before every push, whatever the remote: the harness never pushes under an unverified identity
        token = self._tok() if remote_url.startswith("https://") else None
        return gitops.push_and_verify(repo_dir, remote_url, branch=branch, token=token, get=self.http.get("get"))


class Halt(Exception):
    """End the run in `state` for `reason` (a code; `detail` is free text, redacted before it is stored)."""

    def __init__(self, state: str, reason: str, detail: str = ""):
        super().__init__(f"{state}: {reason} {detail}")
        self.state, self.reason, self.detail = state, reason, detail


def tree_digest(files: dict) -> str:
    h = hashlib.sha256()
    for k in sorted(files):
        h.update(k.encode() + b"\0" + files[k].encode() + b"\0")
    return h.hexdigest()


class Ledger:
    """<dir>/<run_id>.jsonl, one JSON object per line. A (stage, attempt) already present is not written again; a partial last line is ignored."""

    def __init__(self, directory: str, run_id: str):
        os.makedirs(directory or ".", exist_ok=True)
        self.path = os.path.join(directory, f"{run_id}.jsonl")
        self.base: dict = {}                       # fields stamped on every stage line from here on (the rules digest and version the run is judged against)

    def lines(self) -> list:
        out = []
        if os.path.exists(self.path):
            for ln in open(self.path):
                try:
                    out.append(json.loads(ln))
                except ValueError:
                    pass
        return out

    def stage(self, line: dict):
        if any(not x.get("summary") and x.get("stage") == line["stage"] and x.get("attempt") == line["attempt"] for x in self.lines()):
            return
        self._append({**self.base, **line})

    def summary(self, line: dict):
        self._append({**self.base, **line, "summary": True})

    def _append(self, obj):
        lead = ""
        if os.path.exists(self.path) and os.path.getsize(self.path):
            with open(self.path, "rb") as fh:
                fh.seek(-1, os.SEEK_END)
                lead = "" if fh.read(1) == b"\n" else "\n"                   # a crash left a partial line: end it so this record is not lost with it
        obj = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **obj}      # when the line was written: the end of what it records
        with open(self.path, "a") as fh:
            fh.write(lead + json.dumps(obj, default=str) + "\n")


class _Run:
    def __init__(self, p: "Pipeline", spec: dict, run_id: str):
        self.p, self.spec, self.id = p, spec, run_id
        self.product, self.order, self.rules = spec["product"], spec["order_id"], spec["rules"]
        self.ledger = Ledger(p.cfg.ledger_dir, run_id)
        inputs = spec.get("inputs")                      # harness.product.ProductInputs when the product supplied them through the seam; optional for direct callers
        cons = dict(getattr(inputs, "constraints", None) or {})
        # a product's constraints can only tighten the harness's own budget, never raise it
        self.budget_seconds = min(p.cfg.budget_seconds, float(cons.get("budget_seconds", p.cfg.budget_seconds)))
        self.budget_runs = min(p.cfg.budget_runs, int(cons.get("budget_agent_runs", p.cfg.budget_runs)))
        self.instructions = getattr(inputs, "instructions", "") or ""
        self.high_risk = sorted(getattr(inputs, "high_risk", ()) or ())
        self.grounds = getattr(inputs, "evidence", None)      # rule id -> the client's quoted words; None: the rules are their own source
        self.seg_start = p.now()
        self.sep = Separation.restore(self.get("sep"))
        self.evidence: dict = {}

    def get(self, key, default=None):
        return self.p.store.kv_get(scope(self.id, key), default)

    def set(self, key, value):
        self.p.store.kv_set(scope(self.id, key), value)

    def spent(self) -> float:
        return float(self.get("spent_s", 0)) + (self.p.now() - self.seg_start)

    def bump(self, key) -> int:
        n = int(self.get(key, 0)) + 1
        self.set(key, n)
        return n


class Spend:
    """Cumulative paid-escalation spend per tier, kept atomically in SQLite across processes, runs and restarts.
    reserve() is called BEFORE every request and refuses one that the tier's budget, the combined hard ceiling, or an
    unresolved cost discrepancy blocks; settle() replaces the reservation with the provider's reported cost, keeps all of
    it when none was reported, and records a discrepancy + blocks further paid requests if reported exceeds reserved."""
    KEY = "escalate:spent_usd"

    def __init__(self, store, tier: str, cap: float, ceiling: float, run_id: str = "", model: str = ""):
        if tier not in HARD_TIER_CAPS:
            raise ValueError(f"escalation budget: unknown paid tier {tier!r}")
        self.store, self.tier = store, tier
        self.cap = _validate_usd("cap", cap, HARD_TIER_CAPS[tier])
        self.ceiling = _validate_usd("ceiling", ceiling, HARD_PAID_CEILING_USD)
        self.cap_micro = _to_micro_floor(self.cap)
        self.ceiling_micro = _to_micro_floor(self.ceiling)
        self.run_id, self.model = run_id, model
        self.last_reservation_id: str | None = None
        self.last_reserved_usd: float | None = None
        self.last_charged_usd: float | None = None

    def is_blocked(self) -> tuple[bool, str]:
        try:
            return self.store.escalation_blocked()
        except (sqlite3.Error, OSError) as e:
            return True, f"budget_lock_failed: {type(e).__name__}"

    def remaining(self) -> float:
        try:
            return round(self.store.escalation_remaining_micro(self.tier, self.cap_micro, self.ceiling_micro) / MICRO_USD, 6)
        except (sqlite3.Error, OSError):
            return 0.0

    def reserve(self, usd: float, reservation_id: str | None = None) -> str:
        res_id = reservation_id or f"res-{uuid.uuid4().hex}"
        try:
            status, detail, rem_micro = self.store.escalation_reserve(
                res_id, self.tier, usd, self.cap_micro, self.ceiling_micro, run_id=self.run_id, model=self.model
            )
        except (sqlite3.Error, OSError) as e:
            raise AgentError(f"escalation budget: atomic coordination failed ({type(e).__name__}); paid request refused", code="budget_lock_failed") from None
        if status == "blocked":
            raise AgentError(f"escalation budget: blocked pending reconciliation ({detail})", code="budget_reconciliation_required")
        if status == "duplicate":
            raise AgentError(f"escalation budget: duplicate reservation id {res_id!r} (status {detail})", code="budget_duplicate")
        if status == "invalid_amount":
            raise AgentError(f"escalation budget: {detail}", code="budget_usd")
        if status != "ok":
            raise AgentError(f"escalation budget: this request may cost ${usd:.4f}, the {self.tier} tier has ${rem_micro / MICRO_USD:.4f} left", code="budget_usd")
        self.last_reservation_id = res_id
        self.last_reserved_usd = round(float(usd), 6)
        return res_id

    def settle(self, reserved: float, reported, reservation_id: str | None = None) -> float:
        try:
            status, charged_micro, detail = self.store.escalation_settle(
                reservation_id, self.tier, reserved, reported, run_id=self.run_id, model=self.model,
                cap_micro=self.cap_micro, ceiling_micro=self.ceiling_micro
            )
        except (sqlite3.Error, OSError) as e:
            raise AgentError(f"escalation budget: settle failed ({type(e).__name__}); reservation preserved", code="budget_lock_failed") from None
        charged = round(charged_micro / MICRO_USD, 6)
        self.last_charged_usd = charged
        if reservation_id is not None:
            self.last_reservation_id = reservation_id
        self.last_reserved_usd = round(float(reserved), 6)
        if status == "discrepancy":
            raise AgentError(f"escalation budget: discrepancy recorded and paid requests blocked ({detail})", code="budget_discrepancy")
        return charged

    def reconcile(self, note: str = ""):
        try:
            self.store.escalation_reconcile(note)
        except (sqlite3.Error, OSError) as e:
            raise AgentError(f"escalation budget: reconcile failed ({type(e).__name__})", code="budget_lock_failed") from None


class CountedAgent:
    """Wraps a routed agent: stop check and run count BEFORE the agent starts; the agent's own wait loop polls the mid-stage stop."""

    def __init__(self, run: _Run, route, agent, stage: str | None = None):
        self.run_, self.route, self.agent, self.stage = run, route, agent, stage
        self.name, self.model = getattr(agent, "name", route.agent), route.model
        self.ordinals: list[int] = []

    def run(self, prompt, workdir, title="harness", stop=None):
        reason = self.run_.p.should_stop(self.run_, agent=True)
        if reason:
            return {"harness": self.name, "requested_agent": self.route.agent, "requested_model": self.route.model, "models_used": [],
                    "identity_source": "none", "finished": False, "stopped": reason, "seconds": 0, "model_calls": 0, "usage_raw": [], "cost_usd": None}
        n = self.run_.bump("agent_runs")                       # counted before it starts: a crash cannot undercount
        self.ordinals.append(n)
        kw = {}
        if getattr(self.agent, "wants_ctx", False):              # an adapter that needs to know which invocation this is (the Desktop bridge)
            run = self.run_
            kw["ctx"] = {"run_id": run.id, "role": self.route.role, "stage": self.stage or self.route.role, "ordinal": n,
                         "deadline_epoch": run.p.now() + max(0.0, run.budget_seconds - run.spent()),
                         "frozen": run.get("step:freeze") is not None, "kv_get": run.get, "kv_set": run.set}
        try:
            rec = self.agent.run(prompt, workdir, title=title, stop=lambda: self.run_.p.should_stop(self.run_, agent=False), **kw)
        finally:
            self.run_.p._end(self.run_)                           # elapsed time is stored after every invocation, so a crash cannot lose it
        rec.setdefault("requested_agent", self.route.agent)
        rec.setdefault("requested_model", self.route.model)
        return rec


class Pipeline:
    def __init__(self, cfg: PipelineConfig, store, routes: Routes | RouteError, github=None, agents: dict | None = None, now=time.time, boundary=None):
        self.cfg, self.store, self.routes, self.gh, self.agents, self.now = cfg, store, routes, github or GitHubGateway(), agents or {}, now
        self.boundary = boundary          # optional confidentiality boundary for agents that need one (harness/bridge_boundary.py); None = the plain freeze
        self.control = cfg.control_dir or os.path.join(iso.root_dir(), "harness", "control")

    @classmethod
    def from_env(cls, store, env=None, github=None, agents=None) -> "Pipeline":
        e = os.environ if env is None else env
        try:
            routes = load_routes(e.get("HARNESS_ROUTES", ""), ADAPTERS)
        except RouteError as err:
            routes = err
        cfg = PipelineConfig.from_env(e)
        boundary = None
        if isinstance(routes, Routes):
            makers = {r: getattr(ADAPTERS.get(routes.resolve(r).agent), "make_boundary", None) for r in REQUIRED_ROLES}
            if any(makers.values()):                                     # an adapter that needs a confidentiality boundary brings its own; the pipeline names none
                if not all(makers.values()):
                    routes = RouteError("bad_routes", "an adapter that needs a confidentiality boundary must serve every role (the freeze and handover cover all of them)")
                else:
                    boundary = next(iter(makers.values()))(cfg, e, iso.root_dir())
        return cls(cfg, store, routes, github=github, agents=agents, boundary=boundary)

    # ---- guiderails ------------------------------------------------------------------------------------------------

    def should_stop(self, run: _Run, agent: bool = False):
        try:                                                     # an unreadable control directory is not "no kill switch": fail closed
            names = set(os.listdir(self.control)) if os.path.isdir(self.control) else set()
        except OSError:
            return "kill_switch"
        if "KILL" in names or f"KILL-{run.id}" in names:
            return "kill_switch"
        if agent and int(run.get("agent_runs", 0)) >= run.budget_runs:
            return "budget_runs"
        if run.spent() >= run.budget_seconds:
            return "budget_time"
        return None

    def _begin(self, run: _Run, stage: str) -> int:
        reason = self.should_stop(run)
        if reason:
            raise Halt("stopped", reason)
        run.evidence.setdefault("stages", []).append(stage)
        return run.bump(f"starts:{stage}")

    def _end(self, run: _Run):
        run.set("spent_s", run.spent())
        run.seg_start = self.now()

    # ---- run -------------------------------------------------------------------------------------------------------

    def run(self, spec: dict, run_id: str | None = None, resume: bool = False) -> dict:
        order = (spec or {}).get("order_id")
        rk = (spec or {}).get("run_key")
        if not isinstance(order, str) or not order or not SLUG.match(str(spec.get("product", ""))) or (rk is not None and not (isinstance(rk, str) and RUN_KEY.match(rk))):
            return {"state": "refused", "reason": "bad_spec", "run_id": None, "release": None, "evidence_path": None}
        order = f"{order}|{rk}" if rk else order                  # a new Sim Hours run that reuses an order id is a NEW pipeline run (the run key is Core's run id)
        if isinstance(self.routes, RouteError):
            return {"state": "refused", "reason": self.routes.code, "detail": self.routes.detail[:200], "run_id": None, "release": None, "evidence_path": None}
        with _ACTIVE_LOCK:
            if order in _ACTIVE:
                return {"state": "busy", "reason": "busy", "run_id": None, "release": None, "evidence_path": None}
            _ACTIVE.add(order)
        try:
            with _RUN_LOCK:
                return self._run_locked(spec, run_id, resume, order)
        finally:
            with _ACTIVE_LOCK:
                _ACTIVE.discard(order)

    def _run_locked(self, spec, run_id, resume, order_key) -> dict:
        okey = scope(order_key, "run")
        prior = self.store.kv_get(okey)
        run_id = prior or run_id or f"run-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(self.now()))}-{hashlib.sha256(os.urandom(8)).hexdigest()[:6]}"
        self.store.kv_set(okey, run_id)
        run = _Run(self, spec, run_id)
        state = run.get("state")
        if state in ("released", "refused") or (state in ("failed", "stopped") and not resume):
            return run.get("outcome")
        if state == "running" and not resume:                       # a crash left it running with no live claim
            out = self._outcome(run, "failed", "internal_error", "the previous process ended while the run was in progress")
            run.set("state", "failed"); run.set("outcome", out)
            return out
        if run.get("start") is None:
            run.set("start", int(self.now()))
        run.set("state", "running")
        t0 = self.now()
        state, reason, detail, release = "failed", "internal_error", "", None
        try:
            release = self._execute(run)
            mark = release.get("learning")
            state = "released"
            reason = ("" if not mark else "learning_release_verdict_failed" if mark["failed"] else "learning_release_unexamined" if not mark["cases"]
                      else "learning_release_tests_failed" if mark.get("builder_checks") else "learning_release_with_defects")
        except Halt as h:
            state, reason, detail = h.state, h.reason, h.detail
        except RouteError as e:
            state, reason, detail = "refused", e.code, e.detail
        except IdentityError as e:
            state, reason, detail = "refused", "model_substituted", str(e)
        except examiner.ChecksRefused as e:                          # after the build: resumable, only the checks stage reruns against the frozen tree
            state, reason, detail = "failed", e.code, str(e)
        except gitops.GitError as e:
            state, reason, detail = "failed", "git_error", str(e)
        except AgentError as e:                                      # an adapter may carry a reason code
            reason = getattr(e, "code", None) or "agent_error"
            state, detail = ("refused" if reason in FINAL_CODES else "failed"), str(e)      # a scrub or isolation failure is FINAL: it is never resumed into a release
        except Exception as e:                                       # honest failure; the summary is still written
            state, reason, detail = "failed", "internal_error", f"{type(e).__name__}: {e}"
        finally:
            self._end(run)
        detail = gitops.redact_all(detail)[:200]
        out = self._outcome(run, state, reason, detail, release)
        run.ledger.summary({"run": run.id, "state": state, "reason": reason, "seconds": round(run.spent(), 2), "agent_runs": int(run.get("agent_runs", 0))})
        run.set("state", state); run.set("outcome", out)
        self._evidence(run, {"outcome": {k: v for k, v in out.items() if k != "evidence_path"}})
        return out

    def _outcome(self, run, state, reason, detail="", release=None) -> dict:
        return {"run_id": run.id, "state": state, "reason": reason, "detail": detail, "release": release, "evidence_path": self._evidence_path(run)}

    def _evidence_path(self, run) -> str:
        return os.path.join(self.cfg.evidence_dir, "pipeline", f"{run.id}.json")

    def _history(self, run, key, item):
        """Append to a list in the evidence: an earlier verdict or repair is never overwritten by a later one."""
        try:
            with open(self._evidence_path(run)) as fh:
                cur = json.load(fh).get(key) or []
        except (OSError, ValueError):
            cur = []
        self._evidence(run, {key: [*cur, item]})

    def _evidence(self, run, data: dict):
        """Harness-only evidence (per-rule detail, planted bugs). Never served, never in the order note."""
        path = self._evidence_path(run)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        cur = {}
        if os.path.exists(path):
            try:
                cur = json.load(open(path))
            except ValueError:
                cur = {}
        cur.update(data)
        cur.setdefault("run_id", run.id)
        tmp = f"{path}.tmp-{os.getpid()}"
        with open(tmp, "w") as fh:
            json.dump(cur, fh, indent=1, default=str)
        os.replace(tmp, path)                                    # never a half-written evidence file

    # ---- stages ----------------------------------------------------------------------------------------------------

    def _execute(self, run: _Run) -> dict:
        iso.setup()
        spec = run.spec
        try:                                                      # the pipeline does not trust its caller: the same validation the product seam applies
            validate_rules(spec.get("rules"))
        except ProductError as e:
            raise Halt("refused", e.code, str(e))
        digest = rules_digest(spec["rules"])
        if spec.get("inputs") is not None and spec["inputs"].digest != digest:      # what is recorded must be what is judged
            raise Halt("refused", "bad_rules", "the product inputs do not match the rules handed to the pipeline")
        first = run.get("rules_digest")
        if first is not None and first != digest:                 # a resume must judge the same criteria the run started with
            raise Halt("refused", "rules_changed", "the product's rules differ from those this run started with")
        if set(run.high_risk) - set(spec["rules"]):
            raise Halt("refused", "bad_risk", "a high-risk id is not one of the rules")
        first_risk = run.get("high_risk")
        if first_risk is not None and first_risk != run.high_risk:   # a resume cannot quietly lower how hard a rule is checked
            raise Halt("refused", "rules_changed", "the high-risk rules differ from those this run started with")
        run.set("high_risk", run.high_risk)
        allowed_rules = sorted(self.cfg.noncritical_rules)
        if run.get("noncritical_rules") not in (None, allowed_rules):   # nor widen what may fail, after seeing what did
            raise Halt("refused", "rules_changed", "the non-critical rules differ from those this run started with")
        run.set("noncritical_rules", allowed_rules)
        run.set("rules_digest", digest)
        interface = hashlib.sha256(ct.render(self.cfg.interface).encode()).hexdigest() if self.cfg.interface else ""
        if run.get("interface") not in (None, interface):         # the code and the checks must be written to one interface, across resumes too
            raise Halt("refused", "rules_changed", "the interface differs from the one this run started with")
        run.set("interface", interface)
        inputs = spec.get("inputs")
        record = inputs.record() if inputs is not None else {"rules_digest": digest, "rule_ids": sorted(spec["rules"])}
        run.ledger.base = {"rules_digest": digest, "rules_version": record.get("rules_version") or None}
        if spec.get("run_key"):                                   # the Sim Hours run (Core's run key is run_id or run_id:order_id): it names deliveries/<run>.jsonl
            run.ledger.base["sim_run"] = spec["run_key"].split(":")[0]
        if not self.cfg.allow_writes:
            raise Halt("refused", "writes_not_approved", "HARNESS_ALLOW_GITHUB_WRITES=1 is the owner's go-ahead for GitHub writes")
        if not self.cfg.checks_repo or "/" not in self.cfg.checks_repo:
            raise Halt("refused", "bad_routes", "HARNESS_CHECKS_REPO (owner/name) is required")
        if self.boundary is not None:
            self.boundary.residue_sweep(run)          # an earlier run's examiner session must be gone before any builder-side session starts
        if run.get("learning_release") not in (None, self.cfg.learning_release):   # nor relax the gate after seeing what failed
            raise Halt("refused", "rules_changed", "the learning-release setting differs from the one this run started with")
        run.set("learning_release", self.cfg.learning_release)
        repo = self._preflight(run)
        ws = iso.workspace(run.id)
        self._evidence(run, {"product_inputs": record})
        self._evidence(run, {"agent_isolation": "none: coding agents run as the harness's own user; only the visible tests and the examined code run under the builder/subject uids, and only in the Linux image as root"})
        for stage, prompt in (("analyse", lambda: self._prompt_analyse(spec)), ("plan", lambda: self._prompt_plan(spec, ws))):
            try:
                self._text_stage(run, stage, repo, ws, prompt())
            except Halt as h:
                if not self._tolerated(h):
                    raise
                self._defect(run, f"{stage}_failed: {h.reason}")
                run.set(f"step:{stage}", {"ok": False})
        self._implement(run, repo, ws)
        snap = self._freeze(run, ws)
        while True:
            try:
                self._checks(run, ws)
                self._evaluate(run, snap)
                break
            except Exception as h:
                if isinstance(h, Halt) and h.reason == "verdict_failed" and run.get("step:evaluate"):
                    if self._try_repair(run, ws):
                        snap = self._freeze(run, ws)          # every check, including those that passed, is run again on the repaired tree
                        continue
                    if not self._learning(run):
                        raise
                    self._restore_judged(run, ws, snap)
                    break
                # no verdict could be reached. A bridge examiner's cleanliness is an integrity property, never skipped.
                if self.boundary is not None or not self._tolerated(h) or (isinstance(h, Halt) and h.reason == "verdict_failed"):
                    raise
                why = getattr(h, "reason", None) or getattr(h, "code", None) or type(h).__name__
                self._defect(run, f"not_examined: {why}")
                run.set("step:evaluate", {"passed": False, "unexamined": True, "cases": 0, "failed": 0, "isolated": False,
                                          "tree_digest": run.get("step:freeze")["tree_digest"]})
                break
        if self.cfg.learning_release:
            self._restore_best(run, ws, snap)
        self._planted(run, snap)
        return self._release(run, repo, ws, snap)

    def _learning(self, run) -> dict | None:
        """The recorded FAILED verdict a learning release ships under, or None. Only a completed examination counts."""
        v = run.get("step:evaluate")
        return v if self.cfg.learning_release and v and v.get("passed") is False and v.get("cases") else None

    def _tolerated(self, e) -> bool:
        """A learning release carries on past this failure. The kill switch, the budget and integrity refusals never are."""
        return self.cfg.learning_release and not (isinstance(e, Halt) and (e.state == "stopped" or e.reason in INTEGRITY))

    def _defect(self, run, text: str):
        found = run.get("defects") or []
        if text not in found:
            run.set("defects", [*found, text])
            self._evidence(run, {"defects": [*found, text]})

    def _try_repair(self, run, ws) -> bool:
        try:
            return self._repair(run, ws)
        except Exception as e:
            if not self.cfg.learning_release or (isinstance(e, Halt) and e.state == "stopped"):
                raise
            self._defect(run, f"repair_error: {getattr(e, 'reason', None) or type(e).__name__}")    # its code is discarded
            return False

    def _restore_judged(self, run, ws, snap):
        if tree_digest(left := read_files(ws)) != tree_digest(read_files(snap)):
            self._keep(f"{snap}.abandoned-repair", left)     # evidence; what ships is what was judged
            self._keep(ws, read_files(snap))

    def _score(self, run, v) -> list:
        """How much validation a candidate has behind it: the gate, then hidden cases passed, then the builder's own tests."""
        allowed = bool(v.get("passed") or self._only_non_critical(run, v))
        return [int(allowed), v["cases"] - v["failed"], int(not run.get("build_failed"))]

    def _remember(self, run, rec, verdict, decision):
        """Keep the strongest examined candidate; a tie goes to the latest. A copy that cannot be kept is a defect: the verdict just recorded stands."""
        score, best = self._score(run, rec), run.get("best")
        if best is not None and score < best["score"]:
            return
        snap = self._snapshot_dir(run)
        try:                                                     # one directory per tree: a failed write never damages the candidate already kept
            self._keep(f"{snap}.best-{rec['tree_digest'][:16]}", read_files(snap))
        except OSError as e:
            self._defect(run, f"candidate_not_kept: {type(e).__name__}")
            return
        run.set("best", {"score": score, "evaluate": rec, "freeze": run.get("step:freeze"), "build_failed": run.get("build_failed"),
                         "verdict": verdict, "decision": decision})

    def _restore_best(self, run, ws, snap):
        """A repair with less validation behind it than an earlier candidate does not replace it, and neither does one no examiner saw. The earlier
        one ships with its own verdict. step:evaluate is written last, so a crash part way through redoes the whole restore."""
        best, cur = run.get("best"), run.get("step:evaluate")
        if not best or best["evaluate"]["tree_digest"] == cur["tree_digest"]:
            return
        score = self._score(run, cur)
        if not (best["score"] > score or cur.get("unexamined") and best["score"] == score):
            return
        files = read_files(f"{snap}.best-{best['evaluate']['tree_digest'][:16]}")
        if tree_digest(files) != best["evaluate"]["tree_digest"]:
            raise Halt("failed", "release_failed", "the kept candidate no longer matches its recorded digest")
        if tree_digest(current := read_files(snap)) == cur["tree_digest"]:       # not on a redo, when snap already holds the kept tree
            self._keep(f"{snap}.replaced", current)
        self._keep(snap, files)
        self._keep(ws, files)
        self._defect(run, "a later repair was not released: it had weaker results than this code")
        self._evidence(run, {"verdict": best["verdict"], "release_decision": best["decision"],
                             "restored_candidate": {"tree_digest": best["evaluate"]["tree_digest"], "replaced": cur["tree_digest"]}})
        run.set("build_failed", best["build_failed"])
        run.set("step:freeze", best["freeze"])
        run.set("step:evaluate", best["evaluate"])

    def _step(self, run, key, fn):
        done = run.get(f"step:{key}")
        if done is not None:
            return done
        v = fn()
        run.set(f"step:{key}", v)
        return v

    def _hline(self, run, stage, attempt, outcome, seconds=0.0, commit=None, **extra):
        run.ledger.stage({"run": run.id, "product": run.product, "order": run.order, "stage": stage, "role": None, "attempt": attempt,
                          "requested_agent": None, "requested_model": None, "harness": "harness", "model": None, "identity_source": None,
                          "conversation_id": None, "tokens": None, "usage_raw": None, "cost_usd": None, "seconds": round(seconds, 2),
                          "outcome": outcome, "commit": commit, **extra})

    # -- preflight

    def _preflight(self, run: _Run) -> dict:
        attempt, t0 = self._begin(run, "preflight"), self.now()
        try:
            self.gh.check_identity()
            repo = self._step(run, "repo", lambda: self._ensure_repo(run))
            order_issue = self._ensure_issue(run, "order", f"{run.product}: order {run.order}", f"Order `{run.order}`. Run `{run.id}`.\n\n{run.spec.get('brief', '')[:4000]}")
            init = self._step(run, "init_commit", lambda: self._initial_commit(run, repo, order_issue))
            if not (init.get("push") or {}).get("verified"):
                raise gitops.GitError("the initial commit could not be read back from the product repository")
            self._step(run, "preflight_file", lambda: self.gh.checks_put(
                self.cfg.checks_repo, f"{run.product}/{run.order}/{run.id}/preflight.json", {"run": run.id, "start": run.get("start")}, f"preflight {run.id}"))
        except gitops.GitError as e:
            self._hline(run, "preflight", attempt, "git_error", self.now() - t0, error=gitops.redact_all(str(e))[:200])
            raise Halt("failed", "preflight_failed", str(e))
        self._hline(run, "preflight", attempt, "ok", self.now() - t0, commit=init.get("commit"))
        self._end(run)
        return repo

    def _repo_name(self, run) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", run.order.lower()).strip("-")[:40] or "order"
        key = f"{run.order}|{run.spec.get('run_key') or ''}"      # one repository per (order, run): a reused order id in a new run never touches the first run's repository
        return f"vdh-{run.product}-{slug}-{hashlib.sha256(key.encode()).hexdigest()[:8]}"[:100]

    def _ensure_repo(self, run) -> dict:
        owner = self.cfg.owner
        if not owner:
            raise Halt("refused", "bad_routes", "HARNESS_GITHUB_LOGIN or HARNESS_PRODUCT_OWNER is required")
        name, marker = self._repo_name(run), f"vdh:order={run.order}" + (f":run={run.spec['run_key']}" if run.spec.get("run_key") else "")
        full = f"{owner}/{name}"

        def adopt(r):
            if r["owner"].lower() != owner.lower() or not r["private"] or r["description"] != marker:
                raise Halt("failed", "preflight_failed", f"{full} exists but is not this order's private repository")
            return {"full_name": r["full_name"], "html_url": r["html_url"], "clone_url": r["clone_url"]}
        found = self.gh.get_repo(full)
        if found:
            return adopt(found)
        login = (os.environ.get("HARNESS_GITHUB_LOGIN") or "").strip()
        try:
            c = self.gh.create_repo(name, None if owner.lower() == login.lower() else owner, marker)
            return {"full_name": c["full_name"], "html_url": c["html_url"], "clone_url": c["clone_url"]}
        except gitops.GitError:
            again = self.gh.get_repo(full)                       # a lost response, or a name taken by someone else
            if again:
                return adopt(again)
            raise

    def _ensure_issue(self, run, step, title, body) -> int:
        def make():
            repo = run.get("step:repo")
            marker = f"<!-- vdh:{run.id}:{step} -->"
            for i in self.gh.list_issues(repo["full_name"]):
                if marker in i["body"]:
                    return i["number"]
            return self.gh.create_issue(repo["full_name"], title, f"{body}\n\n{marker}")["number"]
        issues = self._step(run, "issues", lambda: {})
        if step not in issues:
            issues = {**issues, step: make()}
            run.set("step:issues", issues)
        return issues[step]

    def _clone(self, run) -> str:
        return os.path.join(iso.root_dir(), "harness", "products", run.product, run.id)

    def _ident(self):
        return self.cfg.git_name, self.cfg.git_email

    def _initial_commit(self, run, repo, order_issue) -> dict:
        d = self._clone(run)
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        sha = gitops.commit_all(d, f"Initialise product repository\n\nRefs #{order_issue}\nRun: {run.id}", *self._ident(), env=gitops.fixed_dates(run.get("start")))
        return {"commit": sha, "push": self.gh.push(d, repo["clone_url"])}

    # -- checks

    def _snapshot_dir(self, run) -> str:
        return os.path.join(iso.root_dir(), "harness", "frozen", run.id)

    def _freeze(self, run: _Run, ws: str) -> str:
        """The builder's tree becomes fixed. ONE file set (read_files_report) is copied to a harness-owned snapshot and its digest recorded; the verdict
        examines the snapshot and the release ships the snapshot, so what is judged is what is released. A workspace holding anything that file set would drop
        silently, or anything that would shadow the standard library when examined (and so be judged differently from how it ships), is refused."""
        snap = self._snapshot_dir(run)
        if run.get("step:freeze") is not None:
            return snap
        attempt, t0 = self._begin(run, "freeze"), self.now()
        facts = self.boundary.freeze(run, ws) if self.boundary is not None else {}   # verified quiet before the tree is read
        files, dropped = read_files_report(ws)
        bad = [(p, r) for p, r in dropped if r in ("link", "not_regular", "oversize", "non_utf8")]
        for p in files:
            top = p.split(os.sep)[0]
            if (top[:-3] if top.endswith(".py") else top) in SHADOW_NAMES:
                bad.append((p, "shadows_stdlib"))
        if bad:
            why = ", ".join(f"{p} ({r})" for p, r in bad[:5])
            if self.cfg.learning_release:                    # left out of what is judged and shipped, and said so
                for p, _ in bad:
                    if files.pop(p, None) is not None:
                        os.remove(os.path.join(ws, p))
            if not self.cfg.learning_release or not any(_is_code(p) for p in files):
                self._hline(run, "freeze", attempt, "refused", self.now() - t0, files=len(files))
                raise Halt("failed", "freeze_refused", "unsupported workspace content: " + why)
            self._defect(run, "left out of the release: " + why)
        shutil.rmtree(snap, ignore_errors=True)
        os.makedirs(snap, exist_ok=True)
        for rel, content in files.items():
            dst = os.path.join(snap, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "w", encoding="utf-8") as fh:
                fh.write(content)
        rec = {"tree_digest": tree_digest(files), "at": self.now(), "files": len(files)}
        run.set("step:freeze", rec)
        self._hline(run, "freeze", attempt, "ok", self.now() - t0, files=len(files))
        self._evidence(run, {"frozen": {**rec, "left_out_by_policy": sorted(p for p, r in dropped if r == "hidden")[:50], **facts}})
        self._end(run)
        return snap

    def _checks(self, run: _Run, ws: str | None = None):
        route = self.routes.resolve("checks")
        path = f"{run.product}/{run.order}/{run.id}/checks.json"
        if run.get("step:checks") is not None:
            return
        if run.get("step:freeze") is None:
            raise Halt("failed", "quiescence_failed", "the checks cannot be written before the builder's tree is frozen")
        attempt, t0 = self._begin(run, "checks"), self.now()
        if self.boundary is not None:
            self.boundary.handover(run)                          # a DIFFERENT orchestrator session takes the examiner phase
        stored = self.gh.checks_stat(self.cfg.checks_repo, path)
        info = None
        if stored:                                               # a crash after checks_put: reuse, never write them twice
            try:
                examiner.validate_cases(stored["data"].get("cases"))
                if not self.cfg.learning_release:
                    examiner.coverage(stored["data"]["cases"], run.rules)
                if not self.cfg.learning_release and self.cfg.interface and ct.check_cases(stored["data"]["cases"], self.cfg.interface):
                    raise examiner.ChecksRefused("bad_checks", "stored checks do not match the interface")
                info = {"blob_sha": stored["blob_sha"], "commit": None, "reused": True}
            except examiner.ChecksRefused:
                info = None
        cases = None
        if info is None:
            if self.boundary is not None:
                run.set("bridge:scrub_ok", None)                  # a new examiner is about to exist: any earlier clean scrub says nothing about it
            ca = CountedAgent(run, route, self._agent(route), stage="checks")
            canary = os.urandom(16).hex() if self.boundary is not None else None
            checks_started = self.now()

            def on_rec(rec):
                self._observe(run, "checks", "checks", route, rec, ca.ordinals[-1] if ca.ordinals else attempt, rec.get("seconds") or 0)
            try:
                seen = examiner.signatures(read_files(self._snapshot_dir(run))) if self.cfg.checks_see_signatures and not self.cfg.interface else None
                if seen is not None:
                    self._evidence(run, {"examiner_saw": seen})
                problems = [] if self.cfg.learning_release and self.boundary is None else None
                cases, _ = examiner.write_checks(run.rules, ca, on_record=on_rec, canary=canary, interface=seen, contract=self.cfg.interface, problems=problems)
                if problems:
                    self._defect(run, "checks_incomplete: " + "; ".join(problems[:5]))
            except examiner.ChecksRefused as e:
                self._hline(run, "checks_stored", attempt, "refused", error=e.code)
                raise
            except AgentError as e:                             # the examiner's own words can describe the cases: keep only the reason code
                code = getattr(e, "code", None) or "agent_error"
                run.ledger.stage({"run": run.id, "product": run.product, "order": run.order, "stage": "checks", "role": "checks",
                                  "attempt": ca.ordinals[-1] if ca.ordinals else attempt, "requested_agent": route.agent, "requested_model": route.model,
                                  "seconds": round(self.now() - t0, 2), "outcome": "agent_error", "error": code, "commit": None,
                                  "tokens": None, "cost_usd": None, **getattr(e, "record", {})})
                raise Halt("refused" if code in FINAL_CODES else "failed", code, "") from None
            t0 = self.now()                                       # the examiner's time is on its own `checks` line: never counted twice
            put = self.gh.checks_put(self.cfg.checks_repo, path, {"cases": cases}, f"checks for {run.product}/{run.order} ({run.id})")
            info = {"blob_sha": put.get("blob_sha"), "commit": put.get("commit"), "reused": False}
            if self.boundary is not None:
                self.boundary.scrub(run, ws, cases, canary, checks_started)    # raises on any leftover: the run is refused, final
            cases = None                                         # the harness keeps no copy
        elif self.boundary is not None and run.get("bridge:scrub_ok") is not True:
            # stored checks exist but no clean scrub is recorded (a restart between storing and scrubbing): the canary is gone, so it cannot be proved now
            raise Halt("refused", "scrub_failed", "stored checks exist without a recorded clean scrub; refusing to evaluate or release")
        run.set("step:checks", {"path": path, **info})
        self._hline(run, "checks_stored", attempt, "ok", self.now() - t0, commit=info.get("commit"))
        self._end(run)

    def _agent(self, route):
        a = self.agents.get(route.role)
        if a is not None:
            return a
        return make_agent(route.agent, route.model, **({"effort": route.effort} if route.effort else {}))

    def _observe(self, run, stage, role, route, rec, attempt, seconds):
        """Ledger line for one agent invocation, then the verdict on its identity. Raises Halt."""
        line = {"run": run.id, "product": run.product, "order": run.order, "stage": stage, "role": role, "attempt": attempt,
                "requested_agent": route.agent, "requested_model": route.model, "harness": rec.get("harness"), "model": rec.get("models_used"),
                "identity_source": rec.get("identity_source"), "conversation_id": rec.get("conversation_id"), "tokens": rec.get("tokens"),
                "usage_raw": rec.get("usage_raw"), "cost_usd": rec.get("cost_usd"), "seconds": rec.get("seconds"), "commit": None, "evidence": rec.get("evidence"),
                "model_calls": rec.get("model_calls")}
        def fail(outcome, state, reason, detail=""):
            run.ledger.stage({**line, "outcome": outcome, "error": gitops.redact_all(detail)[:200]})
            raise Halt(state, reason, detail)
        if rec.get("stopped"):
            fail("stopped", "stopped", rec["stopped"])
        if not rec.get("finished") and not rec.get("models_used"):
            fail("agent_unfinished", "failed", "agent_unfinished", "the agent did not signal completion")
        try:
            actual = identity_check(route, rec)
            run.sep.observe(role, actual)
            run.set("sep", run.sep.snapshot())
        except IdentityError as e:
            fail("model_substituted", "refused", "model_substituted", str(e))
        if not rec.get("finished"):
            fail("agent_unfinished", "failed", "agent_unfinished", "the agent did not signal completion")
        run.ledger.stage({**line, "outcome": "ok"})

    # -- analyse / plan

    def _prompt_analyse(self, spec) -> str:
        rules = "\n".join(f"[{k}] {v}" for k, v in spec["rules"].items())
        return (f"{spec.get('brief', '')}\n\nClient rules:\n{rules}\n\nAnalyse the work. Write docs/analysis.md: what must be built, the interfaces, "
                "and the edge cases. Do not write code.")

    def _prompt_plan(self, spec, ws) -> str:
        rules = "\n".join(f"[{k}] {v}" for k, v in spec["rules"].items())
        try:
            analysis = open(os.path.join(ws, "docs", "analysis.md"), encoding="utf-8").read()[:6000]
        except OSError:
            analysis = ""
        return f"{spec.get('brief', '')}\n\nClient rules:\n{rules}\n\nAnalysis:\n{analysis}\n\nWrite docs/plan.md: the small steps to build it with tests. Do not write code."

    def _text_stage(self, run, stage, repo, ws, prompt):
        if run.get(f"step:{stage}") is not None:
            return
        attempt, t0 = self._begin(run, stage), self.now()
        self._ensure_issue(run, stage, f"{run.product}: {stage}", f"Stage `{stage}` of run `{run.id}`.")
        route = self.routes.resolve(stage)
        ca = CountedAgent(run, route, self._agent(route), stage=stage)
        t0 = self.now()
        try:
            rec = ca.run(prompt, ws, title=f"{run.product}-{stage}")
        except AgentError as e:
            run.ledger.stage({"run": run.id, "product": run.product, "order": run.order, "stage": stage, "role": stage, "attempt": ca.ordinals[-1] if ca.ordinals else attempt,
                              "requested_agent": route.agent, "requested_model": route.model, "harness": None, "model": None, "outcome": "agent_error",
                              "error": gitops.redact_all(str(e))[:200], "commit": None, "tokens": None, "cost_usd": None,
                              "seconds": round(self.now() - t0, 2), **getattr(e, "record", {})})
            code = getattr(e, "code", None) or "agent_error"
            raise Halt("refused" if code in FINAL_CODES else "failed", code, str(e))
        self._observe(run, stage, stage, route, rec, ca.ordinals[-1] if ca.ordinals else attempt, self.now() - t0)
        run.set(f"step:{stage}", {"ok": True})
        self._end(run)

    # -- implement

    def _implement(self, run, repo, ws):
        if run.get("step:implement") is not None:
            return
        self._begin(run, "implement")
        self._ensure_issue(run, "implement", f"{run.product}: implement", f"Stage `implement` of run `{run.id}`.")
        route = self.routes.resolve("implement")
        ca = CountedAgent(run, route, self._agent(route), stage="implement")

        def gate(rec):
            actual = identity_check(route, rec)
            run.sep.observe("implement", actual)
            run.set("sep", run.sep.snapshot())
        task = self._prompt_implement(run, ws)
        written, esc = [], {}
        er = self.routes.optional(ESCALATE) if self.cfg.escalate_runs else None
        escalate = None
        if er:
            eagent = self._agent(er)
            eca = CountedAgent(run, er, eagent, stage="implement")

            def egate(rec):
                actual = identity_check(er, rec)
                run.sep.observe("implement", actual)
                run.set("sep", run.sep.snapshot())
            escalate = (eca, egate, lambda why: self._escalation_refused(run, er, eagent, why, esc))

        def write_line(bl):                                      # each round is in the ledger as soon as it ends: a crash mid-stage loses none
            i = len(written)
            written.append(bl)
            mine = eca.ordinals if bl.get("escalated") else ca.ordinals
            j = sum(bool(w.get("escalated")) for w in written[:i]) if bl.get("escalated") else i
            sp = esc.get("spend")
            extra = {"escalation": {
                **esc,
                "reservation_id": getattr(sp, "last_reservation_id", None) if sp else None,
                "reserved_usd": getattr(sp, "last_reserved_usd", None) if sp else None,
                "cost_usd": bl.get("cost_usd") if bl.get("cost_usd") is not None else (getattr(sp, "last_charged_usd", None) if sp else None),
                "tokens": bl.get("usage_raw"),
                "remaining_usd": sp.remaining() if sp else None,
            }} if bl.get("escalated") else {}
            extra.get("escalation", {}).pop("spend", None)
            run.ledger.stage({"run": run.id, "product": run.product, "order": run.order, "stage": "implement", "role": ESCALATE if bl.get("escalated") else "implement", **extra,
                              "attempt": mine[j] if j < len(mine) else i + 1, "requested_agent": bl.get("requested_agent") or (er.agent if bl.get("escalated") else route.agent),
                              "requested_model": bl.get("requested_model") or (er.model if bl.get("escalated") else route.model), "harness": bl.get("harness"), "model": bl.get("model"),
                              "identity_source": bl.get("identity_source"), "conversation_id": bl.get("conversation_id"), "tokens": bl.get("tokens"), "model_calls": bl.get("model_calls"),
                              "usage_raw": bl.get("usage_raw"), "cost_usd": bl.get("cost_usd"), "seconds": bl.get("seconds"), "outcome": bl.get("outcome"),
                              "commit": None, "evidence": bl.get("evidence"), "round": bl.get("round"), "test_output": gitops.redact_all(bl.get("test_output") or "") or None, "error": gitops.redact_all(bl.get("error") or "")[:200] or None})
        res = build(task, ws, ca, self._visible_tests, product=run.product, max_rounds=self.cfg.max_rounds,
                    stop=lambda: self.should_stop(run, agent=True), after_round=gate, on_line=write_line,
                    escalate=escalate, keep_going=True, escalate_times=self.cfg.escalate_runs,
                    escalate_prompt=lambda res: (f"{task}\n\nAnother model could not complete this in {self.cfg.max_rounds} rounds.\n\n"
                                                 + self._repair_package(run, ws, self._test_failures(res.test_output, res.error))))
        if res.escalation and not res.escalation["escalated"]:   # considered and refused: recorded, and the stage fails as it would have without it
            rem_usd = None
            if er.tier in HARD_TIER_CAPS:
                try:
                    rem_usd = Spend(self.store, er.tier, self.cfg.premium_usd if er.tier == "premium" else self.cfg.lowcost_usd,
                                    self.cfg.paid_ceiling_usd, run_id=run.id, model=er.model).remaining()
                except (ValueError, sqlite3.Error, OSError):
                    rem_usd = None
            run.ledger.stage({"run": run.id, "product": run.product, "order": run.order, "stage": "escalation", "attempt": 1, "outcome": "refused",
                              "reason": res.escalation["reason"], "refused": res.escalation["refused"], "tier": er.tier,
                              "requested_agent": er.agent, "requested_model": er.model, "remaining_usd": rem_usd})
        if res.ok:
            run.set("step:implement", {"ok": True, "rounds": res.rounds})
            self._end(run)
            return
        oc, err = res.outcome, res.error or ""
        if res.files:                                             # the last code that was actually tested, kept whatever happens next
            self._keep(self._snapshot_dir(run) + ".last-tested", res.files)
        if res.test_exit not in (None, 0):
            self._evidence(run, {"visible_tests": {"passed": False, "rounds": res.rounds, "exit": res.test_exit, "severity": "critical",
                                                   "why": "the builder's own tests cannot be classified, so they block",
                                                   "failing": re.findall(r"^FAILED (.+)$", res.test_output or "", re.M),
                                                   "output": gitops.redact_all((res.test_output or "")[-6000:])}})
        if self.cfg.learning_release and oc not in ("stopped", *INTEGRITY) and any(map(_is_code, files := res.files or read_files(ws))):
            if oc != "tests_failed" and res.files:
                self._keep(ws, res.files)       # what was tested is what gets judged and shipped, not what a later unusable answer left
            failing = [f.split(" - ")[0] for f in re.findall(r"^FAILED (.+)$", res.test_output or "", re.M)]
            run.set("build_failed", gitops.redact_all("\n".join(failing) or ("tests never ran" if res.test_exit is None else f"exit {res.test_exit}")).split("\n"))
            if oc != "tests_failed":
                self._defect(run, f"implement_{oc}")
            run.set("step:implement", {"ok": False, "rounds": res.rounds})
            self._end(run)
            return
        if oc == "stopped":
            raise Halt("stopped", res.stopped)
        if oc == "model_substituted":
            raise Halt("refused", "model_substituted", err)
        if oc == "bad_answer":
            raise Halt("failed", "bad_answer", err)
        if oc in ("agent_unfinished", "agent_error"):
            code = (res.error_code if oc == "agent_error" else None) or oc
            raise Halt("refused" if code in FINAL_CODES else "failed", code, err)
        raise Halt("failed", "tests_failed", f"the visible tests still fail after {res.rounds} round(s)")

    def _escalation_refused(self, run, route, agent, why, esc) -> str | None:
        """None when the one escalation attempt may run (and its budget is attached to the agent), else the reason it may not.
        One tier per configuration: an unaffordable tier is never replaced by a dearer one."""
        c, tier = self.cfg, route.tier
        task_key = scope(run.id, "escalations")
        is_paid = getattr(agent, "paid", None)
        spend = None
        overall = None
        cap_micro = ceiling_micro = 0
        if tier == "free":
            if callable(is_paid) and is_paid(route.model):
                return "free_tier_model_is_paid"
        else:
            if not c.allow_paid:
                return "paid_disabled"
            if tier == "premium" and not c.allow_premium:
                return "premium_disabled"
            if not route.max_price or not callable(getattr(agent, "cost_bound", None)):
                return "cost_unbounded"
            overall = f"escalate:paid_runs:{str(run.spec.get('run_key') or run.id).split(':')[0]}"
            spend = Spend(self.store, tier, c.premium_usd if tier == "premium" else c.lowcost_usd, c.paid_ceiling_usd,
                          run_id=run.id, model=route.model)
            cap_micro, ceiling_micro = spend.cap_micro, spend.ceiling_micro
        try:
            status, refused_reason, rem_micro = self.store.escalation_claim(
                task_key, overall, c.paid_per_run, c.escalate_runs, tier != "free", tier, cap_micro, ceiling_micro,
                run_id=run.id, model=route.model, trigger_reason=why,
            )
        except (sqlite3.Error, OSError):
            return "budget_lock_failed"
        if status != "ok":
            return refused_reason
        if spend is not None:
            agent.spend, agent.max_price = spend, route.max_price
        esc.update(tier=tier, reason=why, model=route.model, agent=route.agent, spend=spend,
                   budget_usd_before=round(rem_micro / MICRO_USD, 6) if rem_micro is not None else None)
        return None

    def _interface(self) -> str:
        return f"\n\n{ct.render(self.cfg.interface)}" if self.cfg.interface else ""

    def _visible_tests(self, ws):
        """The builder's tests, then the interface: code that lacks a mandatory function is a failed build even when its own tests pass."""
        code, output = iso.visible_tests(ws)
        lacking = ct.missing(read_files(ws), self.cfg.interface) if self.cfg.interface else []
        if code == 0 and lacking:
            return 1, output + "\n" + "\n".join(f"FAILED interface: {p}" for p in lacking)
        return code, output

    def _prompt_implement(self, run, ws) -> str:
        rules = "\n".join(f"[{k}] {v}" for k, v in run.rules.items())
        try:
            plan = open(os.path.join(ws, "docs", "plan.md"), encoding="utf-8").read()[:6000]
        except OSError:
            plan = ""
        return (f"{run.spec.get('brief', '')}\n\nClient rules:\n{rules}\n\nPlan:\n{plan}\n\nImplement it in this directory with pytest tests. "
                "The harness runs your tests itself and judges the result separately."
                + (f"\n\nProduct instructions:\n{run.instructions}" if run.instructions else "")
                + self._interface())

    # -- evaluate / planted / release

    def _fetch_checks(self, run) -> list:
        info = run.get("step:checks")
        stored = self.gh.checks_stat(self.cfg.checks_repo, info["path"])
        if not stored or stored["blob_sha"] != info["blob_sha"]:
            raise Halt("failed", "verdict_failed", "the stored checks changed since they were written")
        cases = examiner.validate_cases(stored["data"].get("cases"))
        if not self.cfg.learning_release:
            examiner.coverage(cases, run.rules)
        return cases

    def _evaluate(self, run, snap):
        if run.get("step:evaluate") is not None:
            return
        attempt, t0 = self._begin(run, "evaluate"), self.now()
        if self.boundary is not None and run.get("bridge:scrub_ok") is not True:
            raise Halt("refused", "scrub_failed", "no recorded clean scrub")
        frozen = run.get("step:freeze")
        try:
            cases = self._fetch_checks(run)
            runs = {}                                             # rule id -> the most times one of its cases is run; ids and counts only
            for c in cases:
                floor = examiner.HIGH_RISK_RUNS if c["covers"] in run.high_risk else 1
                runs[c["covers"]] = max(runs.get(c["covers"], 1), c.get("repeat", 1), floor)
            risky_cases = sum(c["covers"] in run.high_risk for c in cases)
            files = read_files(snap)                              # the frozen snapshot, never the live workspace
            if tree_digest(files) != frozen["tree_digest"]:
                raise Halt("failed", "verdict_failed", "the frozen snapshot no longer matches its recorded digest")
            v = examiner.examine(cases, snap, detail=True, high_risk=run.high_risk)
        except gitops.GitError as e:
            self._hline(run, "evaluate", attempt, "git_error", self.now() - t0)
            raise Halt("failed", "release_failed", f"checks could not be fetched: {e}")
        finally:
            cases = None
        digest = tree_digest(files)
        verdict = {"cases": v["cases"], "failed": v["failed"], "failed_rules": v.get("failed_rules"), "isolated": v["isolated"],
                   "runs_per_rule": runs, **({"high_risk": v.get("executions")} if run.high_risk else {})}
        self._evidence(run, {"verdict": verdict})
        for e in v.get("executions") or []:                       # one line per execution; its time is inside the `evaluate` line, so it carries none
            for n, x in enumerate(e["runs"], 1):
                run.ledger.stage({"run": run.id, "product": run.product, "order": run.order, "stage": "check_execution", "role": "harness",
                                  "attempt": f"{attempt}.{e['case']}.{n}", "case": e["case"], "rule": e["rule"], "execution": x.get("execution"),
                                  "pid": x.get("pid"), "outcome": "ok" if x["passed"] else "check_failed", "tree_digest": digest,
                                  "checks_blob_sha": run.get("step:checks")["blob_sha"]})
        rec = {"passed": v["passed"], "tree_digest": digest, "cases": v["cases"], "failed": v["failed"], "isolated": v["isolated"],
               "checks_blob_sha": run.get("step:checks")["blob_sha"]}
        if run.high_risk:
            rec.update(executions=v.get("executions"), high_risk_cases=risky_cases)
        allowed = v["passed"]
        if not v["passed"]:
            failures = []
            for i, c in v.get("failed_cases") or []:
                ok = self._may_fail(run, c["covers"])
                failures.append({"case": i, "rule": c["covers"], "call": c["call"], "severity": "non_critical" if ok else "critical",
                                 "reason": "named non-critical by the operator" if ok else
                                 "a high-risk rule" if c["covers"] in run.high_risk else "not named non-critical, so critical"})
            rec["failures"] = failures
            allowed = self._only_non_critical(run, rec)
        decision = {"attempt": attempt, "passed": v["passed"], "cases": v["cases"], "failed": v["failed"], "tree_digest": digest,
                    "released_despite_failed_checks": allowed and not v["passed"], "failures": rec.get("failures") or []}
        self._evidence(run, {"release_decision": decision})
        self._history(run, "verdict_history", decision)
        run.set("step:evaluate", rec)
        if self.cfg.learning_release:
            self._remember(run, rec, verdict, decision)
        self._hline(run, "evaluate", attempt, "ok" if v["passed"] else "verdict_failed", self.now() - t0, cases=v["cases"], failed=v["failed"])
        self._end(run)
        if not allowed:
            raise Halt("failed", "verdict_failed", f"{v['failed']} of {v['cases']} hidden check(s) failed")

    def _may_fail(self, run, rule) -> bool:
        return rule in self.cfg.noncritical_rules and rule not in run.high_risk

    def _only_non_critical(self, run, v) -> bool:
        """The stored verdict's failures may ship: every failed case is accounted for, and each rule is one the operator named (never high-risk)."""
        failures = v.get("failures") or []
        return bool(failures and len(failures) == v.get("failed") and all(self._may_fail(run, f.get("rule")) for f in failures))

    # -- critical-failure escalation

    @staticmethod
    def _keep(d, files):
        shutil.rmtree(d, ignore_errors=True)
        for rel, content in files.items():
            os.makedirs(os.path.dirname(os.path.join(d, rel)), exist_ok=True)
            with open(os.path.join(d, rel), "w", encoding="utf-8") as fh:
                fh.write(content)

    @staticmethod
    def _test_failures(output, error) -> str:
        return f"The builder's own tests fail. Exact output:\n{output[-6000:]}" if output else f"The last answer could not be used: {error}"

    def _repair_package(self, run, ws, failing: str) -> str:
        """What an escalated model gets. Never a hidden check's inputs or expected values: it could then write code to the check."""
        grounds = run.grounds or {}
        rules = "\n".join(f"[{k}] {v}" + (f"\n    client's words: {grounds[k]}" if grounds.get(k) else
                                          "\n    no client quote supports this rule: do not invent details for it" if run.grounds is not None else "")
                          for k, v in run.rules.items())
        history = "\n".join(f"- round {x.get('round')} ({x.get('requested_model')}): {x.get('outcome')} {x.get('error') or ''}".rstrip()
                            for x in run.ledger.lines() if x.get("stage") == "implement" and not x.get("summary"))
        return (f"Targeted repair. The code is in your working directory.\n\n{failing}\n\nFunctions:\n" + "\n".join(examiner.signatures(read_files(ws)))
                + f"\n\nClient rules and their evidence:\n{rules}\n\nEarlier attempts:\n{history}\n\nProduct instructions:\n{run.instructions}"
                + "\n\nMake the smallest change that fixes the failure. Keep everything else as it is, and return only the files you change. Never invent "
                  "business rules, identifiers, amounts, times or anyone's data. If a fix needs a fact you were not given, do not guess it: make the "
                  "code defer that case. Never delete, skip or weaken a test to make it pass."
                + self._interface())

    def _repair(self, run, ws) -> bool:
        """After a verdict blocked on critical checks: one escalated repair at a time, until the builder's tests pass on a repair (True: freeze and
        judge every check again) or no further attempt is allowed (False). The checks are never rewritten."""
        v = run.get("step:evaluate")
        if not v or v.get("passed") or self._only_non_critical(run, v):
            return False
        critical = [f for f in v.get("failures") or [] if not self._may_fail(run, f["rule"])]
        er = self.routes.optional(ESCALATE) if self.cfg.escalate_runs else None

        def refuse(why, **extra):
            self._history(run, "escalation", {"outcome": "not_run", "why": why, **extra})
            run.ledger.stage({"run": run.id, "product": run.product, "order": run.order, "stage": "escalation", "attempt": run.bump("escalation_refusals"),
                              "outcome": "refused", "refused": why, **extra})
            return False
        if not critical:
            return False
        if er is None:
            return refuse("no escalation route is configured")
        if self.boundary is not None:
            return refuse("escalation is not supported in bridge mode")
        if er.agent != "api" and er.agent in ADAPTERS and not iso.enforced():
            return refuse("an agent with file access could read the hidden checks", tier=er.tier, requested_model=er.model)
        if run.grounds is not None:
            unsupported = sorted({f["rule"] for f in critical if not run.grounds.get(f["rule"])})
            if unsupported:
                return refuse("missing client evidence: a person must settle these rules", rules=unsupported)
        eagent, note = self._agent(er), ""
        while True:
            if stopped := self.should_stop(run, agent=True):
                refuse(f"stopped: {stopped}")
                raise Halt("stopped", stopped)
            esc = {}
            why = self._escalation_refused(run, er, eagent, "verdict_failed", esc)
            if why:
                return refuse(why, tier=er.tier, requested_model=er.model)
            agent = CountedAgent(run, er, eagent, stage="implement")
            failed = "\n".join(f"- rule {f['rule']}: {f['call'] if CALL.fullmatch(f['call']) else 'a function'} did not produce what the rule requires (wrong value, "
                               "error or timeout)" for f in critical)
            t0, rec, error, outcome, output = self.now(), {}, None, "ok", ""
            package = self._repair_package(run, ws, f"Critical acceptance checks fail. Their inputs are not shown.\n{failed}{note}")
            tests = self._tests(ws)
            try:
                rec = agent.run(package, ws, title=f"{run.product}-repair")
                if rec.get("stopped"):
                    outcome = "stopped"
                elif not rec.get("finished"):
                    outcome = "agent_unfinished"
                else:
                    run.sep.observe("implement", identity_check(er, rec))
                    run.set("sep", run.sep.snapshot())
                    code, output = self._visible_tests(ws)
                    outcome = "ok" if code == 0 else "tests_failed"
            except IdentityError as e:
                outcome, error = "model_substituted", str(e)
            except AgentError as e:
                outcome, error, rec = "agent_error", f"{getattr(e, 'code', None) or ''}: {e}", getattr(e, "record", {})
            run.ledger.stage({"run": run.id, "product": run.product, "order": run.order, "stage": "implement", "role": ESCALATE,
                              "attempt": agent.ordinals[-1] if agent.ordinals else run.bump("escalation_refusals"), "requested_agent": er.agent,
                              "requested_model": er.model, "model": rec.get("models_used"), "tokens": rec.get("tokens"), "usage_raw": rec.get("usage_raw"),
                              "model_calls": rec.get("model_calls"), "cost_usd": rec.get("cost_usd"), "seconds": round(self.now() - t0, 2),
                              "outcome": outcome, "error": gitops.redact_all(error or "")[:200] or None,
                              "escalation": self._escalation_record(esc, rec)})
            after = self._tests(ws)
            snap = self._snapshot_dir(run)
            self._history(run, "escalation", {"outcome": outcome, "model": er.model, "tier": er.tier, "prompt": gitops.redact_all(package),
                                              "tests_changed": sorted(k for k in {*tests, *after} if tests.get(k) != after.get(k)),
                                              "test_output": gitops.redact_all(output[-3000:]), "error": gitops.redact_all(error or "")[:200]})
            if outcome == "model_substituted":
                raise Halt("refused", "model_substituted", error)
            if outcome == "stopped":
                raise Halt("stopped", rec["stopped"])
            if outcome == "ok":
                run.set("build_failed", None)      # the repair passed the builder's checks
                self._keep(f"{snap}.before-repair-{run.get('agent_runs')}", read_files(snap))     # a repair may do worse: the judged tree is kept
                run.set("step:evaluate", None)
                run.set("step:freeze", None)
                return True
            if outcome != "tests_failed" and not (error or "").startswith("bad_answer"):
                return False                                  # provider or unfinished: never retried elsewhere
            note = f"\n\nThe previous repair attempt ended: {outcome}.\n{output[-3000:] or error}"

    @staticmethod
    def _tests(ws) -> dict:
        return {k: v for k, v in read_files(ws).items() if os.path.basename(k).startswith("test_") or k.endswith("_test.py")
                or os.path.basename(k) in iso.CONFIG_FILES}

    @staticmethod
    def _escalation_record(esc, rec) -> dict:
        sp = esc.get("spend")
        return {**{k: v for k, v in esc.items() if k != "spend"}, "reservation_id": getattr(sp, "last_reservation_id", None),
                "reserved_usd": getattr(sp, "last_reserved_usd", None), "cost_usd": rec.get("cost_usd"), "remaining_usd": sp.remaining() if sp else None}

    def _planted(self, run, snap):
        """Which planted bugs the checks catch: evidence only. It informs and never gates: anything that goes wrong here (a bad mutant, a GitHub error fetching the
        checks) is recorded and the run goes on. Only a stop request (the kill switch or the budget) ends the run here."""
        mutants = run.spec.get("planted")
        if not mutants or run.get("step:planted") is not None:
            return
        self._begin(run, "planted")
        try:
            cases = self._fetch_checks(run)
            try:
                rep = examiner.planted_report(cases, snap, mutants, list(run.rules))
            finally:
                cases = None
            self._evidence(run, {"planted": rep})
        except Exception as e:                                   # includes Halt from a changed checks blob: the verdict step already judged that
            self._evidence(run, {"planted": {"skipped": f"{type(e).__name__}"}})
        run.set("step:planted", {"done": True})

    def _release(self, run, repo, ws, snap) -> dict:
        v = run.get("step:evaluate")
        learning, broken, lenient = self._learning(run), run.get("build_failed"), self.cfg.learning_release
        if not v or (v.get("passed") is not True and not self._only_non_critical(run, v) and not learning and not (lenient and v.get("unexamined"))):
            raise Halt("failed", "verdict_failed", "no passing verdict is recorded")      # the gate: release never trusts a caller's flag
        if not learning and not v.get("unexamined") and (problems := examiner.unproven_high_risk(v.get("executions"), run.high_risk, v.get("high_risk_cases"))):
            if not lenient:
                raise Halt("failed", "verdict_failed", "high-risk checks are not proven: " + "; ".join(problems[:5]))
            self._defect(run, "high-risk checks are not proven")
        defects = run.get("defects") or []
        marked = bool(learning or broken or defects)
        if self.boundary is not None and run.get("bridge:scrub_ok") is not True:
            raise Halt("refused", "scrub_failed", "no recorded clean scrub")
        attempt, t0 = self._begin(run, "release"), self.now()
        try:
            files = read_files(snap)
            if tree_digest(files) != v["tree_digest"]:
                raise Halt("failed", "release_failed", "the snapshot changed after it was evaluated")
            if tree_digest(read_files(ws)) != v["tree_digest"]:       # a lingering writer: fail closed even though the snapshot is what ships
                raise Halt("failed", "release_failed", "the workspace changed after it was frozen")
            info = run.get("step:issues")
            d = self._clone(run)
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d)
            dates = gitops.fixed_dates(run.get("start"))
            gitops.commit_all(d, f"Initialise product repository\n\nRefs #{info['order']}\nRun: {run.id}", *self._ident(), env=dates)
            for rel, content in files.items():
                dst = os.path.join(d, rel)
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with open(dst, "w", encoding="utf-8") as fh:
                    fh.write(content)
            models = sorted({m for x in run.ledger.lines() if x.get("stage") == "implement" for m in (x.get("model") or [])})
            caveat = "".join(f"\nFailed hidden check (non-critical): rule {f['rule']}, case {f['case']}: {f['reason']}" for f in v.get("failures") or [])
            if marked:
                verdict = (f"FAILED, {learning['failed']} of {learning['cases']} hidden checks failed" if learning
                           else "NOT EXAMINED" if v.get("unexamined") else "PASSED")
                caveat = (f"\nLEARNING RELEASE: examiner verdict {verdict}. Not a passing build."
                          + ("\nThe builder's own checks FAILED:" + "".join(f"\n- {x}" for x in broken) if broken else "")
                          + "".join(f"\nDefect: {x}" for x in defects)
                          + "".join(f"\nFailed hidden check: rule {f['rule']}, case {f['case']}" for f in (learning or {}).get("failures") or []))
            elif caveat:
                caveat = "\nReleased with non-critical failures:" + caveat
            sha = gitops.commit_all(d, f"Release {run.product}\n\nRefs #{info['implement']}\nRun: {run.id}\nOrder: {run.order}\nBuilt with: {', '.join(models)}{caveat}",
                                    *self._ident(), env=dates)
            push = self.gh.push(d, run.get("step:repo")["clone_url"])
        except gitops.GitError as e:
            self._hline(run, "release", attempt, "git_error", self.now() - t0)
            raise Halt("failed", "release_failed", str(e))
        except Halt:
            self._hline(run, "release", attempt, "git_error", self.now() - t0)
            raise
        if not push.get("verified") or push.get("remote_sha") != sha:
            self._hline(run, "release", attempt, "git_error", self.now() - t0, commit=sha)
            raise Halt("failed", "release_failed", "the pushed commit could not be read back")
        self._hline(run, "release", attempt, "ok", self.now() - t0, commit=sha)
        self._end(run)
        mark = {"cases": v["cases"], "failed": learning["failed"] if learning else 0, "rules": sorted({f["rule"] for f in (learning or {}).get("failures") or []}),
                **({"builder_checks": broken} if broken else {}), **({"defects": defects} if defects else {})} if marked else None
        if mark:
            self._evidence(run, {"learning_release": {**mark, "commit": sha}})
        return {**({"learning": mark} if mark else {}), "commit": sha, "remote_sha": push["remote_sha"], "repo_url": run.get("step:repo")["html_url"], "issue": info["implement"], "isolated": v["isolated"],
            "snapshot": snap, "tree_digest": v["tree_digest"]}             # what was judged and pushed: the deployer runs exactly this tree
