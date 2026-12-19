"""The examiner: hidden checks written by a coding agent on a different model from the builder, and a verdict decided by
the harness, not by anything the code under test can write.

Checks are data, not test code: a list of cases
    {"call": "module:function", "args": [...], "kwargs": {...}, "expect": <json value>, "tol": 1e-9, "covers": "<client rule id>"}
or  {"call": ..., "args": [...], "raises": "ValueError", "covers": ...}
A case may carry "repeat": N (1 to MAX_REPEAT, default 1): it is then run N times, each in a NEW process, and passes only if every run passes. The factory
does not know which operations matter: the examiner sets it from the client's rules for any operation that must be safe to repeat (an idempotent or
side-effecting operation), so a result that changes between identical calls fails the gate. It detects nondeterminism only: every run is a new process on a fresh copy, so
a repeated side effect cannot be observed.
Separately from `repeat`, a product may name rules high-risk. Every case covering one then runs at least HIGH_RISK_RUNS times whatever the examiner
asked, each run with its own copy of the code as well, all runs happen even after a failure, and unproven_high_risk() is the release gate's test of the
record. The harness gives the label no other meaning.
Every case names the client rule it covers; coverage() refuses a set that leaves a rule uncovered or names an unknown one.
written by write_checks() in a scratch directory outside any product workspace, then held by the harness (in memory,
and in the checks store, gitops.checks_put/checks_get), never in the builder's workspace or prompt.

For each case the harness starts a NEW process (in the Linux image: as the `subject` user): `python -I -S -c RUNNER`, its working
directory a fresh empty dir, the code a root-owned read-only copy of the builder's files, no inherited file descriptors,
an empty environment, and resource limits. The process receives the call and the arguments on stdin, never the
expected value, and answers one JSON line. The harness compares that answer with the expectation in its own process.

So nothing the code does can produce a pass except returning the expected values: there is no report, exit code or
file to forge. Writing a fake answer line is the same as returning that value. After every case all `subject`
processes and its SysV IPC objects are removed and its directory deleted. That resets the case directory and the processes, NOT the rest of
the machine: a file the code writes elsewhere (an absolute path such as /tmp) survives into later executions. The builder learns only {passed, cases, failed, isolated}.

Not prevented: the subject sees the ARGUMENTS of each case (code must receive its inputs) and, if the container has
outbound network, could send them out; a kernel or container escape. On a machine where the harness is not root,
uids are not separated and the verdict says isolated=False (the comparison still happens in the harness).
"""
from __future__ import annotations

import ast
import json
import math
import os
import resource
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from harness import contract as ct
from harness import isolation as iso

# Runs as `subject`. Reads the request BEFORE any builder code is imported, silences fd 1/2 for the code, and writes
# exactly one line on a saved copy of the original stdout. Builder code can still find that fd: anything it writes there
# is only a claim about its own output, which the harness checks against expectations it never sees.
RUNNER = r"""
import json, os, sys, importlib
req = json.loads(sys.stdin.read())
out = os.dup(1)
null = os.open(os.devnull, os.O_WRONLY)
os.dup2(null, 1); os.dup2(null, 2)
sys.path.insert(0, req["code"])
mod, _, fn = req["call"].partition(":")
try:
    v = getattr(importlib.import_module(mod), fn)(*req["args"], **req["kwargs"])
    msg = {"ok": True, "value": v}
except BaseException as e:
    msg = {"ok": False, "raises": type(e).__name__}
try:
    line = json.dumps(msg, allow_nan=False)
except (TypeError, ValueError):
    line = json.dumps({"ok": False, "raises": "UnserializableResult"})
os.write(out, (line + "\n").encode())
os._exit(0)
"""

LIMITS = {resource.RLIMIT_CPU: 10, resource.RLIMIT_AS: 512 << 20, resource.RLIMIT_NPROC: 64,
          resource.RLIMIT_FSIZE: 1 << 20, resource.RLIMIT_NOFILE: 64, resource.RLIMIT_CORE: 0}
MAX_ANSWER = 1 << 20
MAX_REPEAT = 5
HIGH_RISK_RUNS = 2                                     # the fewest executions of any case covering a rule the product names high-risk


def _limits():
    for k, v in LIMITS.items():
        try:
            resource.setrlimit(k, (v, v))
        except (ValueError, OSError):
            pass


def same(value, expect, tol) -> bool:
    """JSON values equal; numbers within tol (absolute or relative). A bool never equals a number."""
    if isinstance(expect, bool) or isinstance(value, bool):
        return type(value) is type(expect) and value == expect
    if isinstance(expect, (int, float)) and isinstance(value, (int, float)):
        return math.isfinite(value) and (value == expect or math.isclose(value, expect, rel_tol=tol, abs_tol=tol))
    if isinstance(expect, list) and isinstance(value, list):
        return len(value) == len(expect) and all(same(v, e, tol) for v, e in zip(value, expect))
    if isinstance(expect, dict) and isinstance(value, dict):
        return value.keys() == expect.keys() and all(same(value[k], expect[k], tol) for k in expect)
    return type(value) is type(expect) and value == expect


def parse_answer(raw: bytes):
    """Exactly one well-formed answer line, or None (the case then fails)."""
    lines = raw.decode("utf-8", "replace").splitlines()
    if len(lines) != 1:
        return None
    try:
        a = json.loads(lines[0])
    except (ValueError, RecursionError):              # a 1 MB "[[[[..." must fail the case, not crash the harness
        return None
    if not isinstance(a, dict) or a.get("ok") not in (True, False) or (a["ok"] and "value" not in a) or (not a["ok"] and not isinstance(a.get("raises"), str)):
        return None
    return a


def failed_rules(cases, flags) -> list:
    return sorted({str(c.get("covers")) for c, bad in zip(cases, flags) if bad})


def judge(case: dict, answer) -> bool:
    if answer is None:
        return False
    if "raises" in case:
        return answer["ok"] is False and answer["raises"] == case["raises"]
    return answer["ok"] is True and same(answer["value"], case["expect"], float(case.get("tol", 1e-9)))


def _judged(case: dict, raw: bytes) -> bool:
    try:
        return judge(case, parse_answer(raw))
    except RecursionError:                            # a deeply nested value compared against a nested expectation
        return False


def _copy_readonly(ws: str, dst: str):
    """The builder's code (iso._copy_code filters tests, configs, links and shadow modules), owned by root, read-only."""
    iso._copy_code(ws, dst)
    for dirpath, dirs, files in os.walk(dst):
        os.chmod(dirpath, 0o755)
        for f in files:
            os.chmod(os.path.join(dirpath, f), 0o644)


def run_case(case: dict, code_dir: str, timeout: float = 15, meta: dict | None = None) -> bytes:
    """One case in a fresh subject process; returns what it wrote on stdout (bounded). `meta` receives the execution's own id and process id."""
    u = iso._user(iso.SUBJECT) if iso.enforced() else None
    case_dir = os.path.join(iso.root_dir(), "subject", "c-" + uuid.uuid4().hex)
    os.makedirs(case_dir, mode=0o700)
    if u:
        os.chown(case_dir, u.pw_uid, u.pw_gid)
    req = json.dumps({"code": code_dir, "call": case["call"], "args": case.get("args", []), "kwargs": case.get("kwargs", {})})
    kw = dict(user=u.pw_uid, group=u.pw_gid, extra_groups=[], umask=0o077) if u else {}
    p = None
    try:
        p = subprocess.Popen([sys.executable, "-I", "-S", "-c", RUNNER], cwd=case_dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "HOME": case_dir, "TMPDIR": case_dir},
                             close_fds=True, start_new_session=True, preexec_fn=_limits, **kw)
        if meta is not None:
            meta.update(execution=os.path.basename(case_dir), pid=p.pid)
        try:
            p.stdin.write(req.encode()); p.stdin.close()
        except BrokenPipeError:
            pass
        out, end = b"", time.monotonic() + timeout
        while True:                                   # bounded in time and size: a flood or a hang is a failed case
            left = end - time.monotonic()
            if left <= 0 or len(out) > MAX_ANSWER or not select.select([p.stdout], [], [], left)[0]:
                out = b""
                break
            chunk = os.read(p.stdout.fileno(), 65536)
            if not chunk:
                break
            out += chunk
        return out
    finally:
        if p is not None:
            try:
                os.killpg(p.pid, signal.SIGKILL)       # the whole session, also where uids are not separated
            except (ProcessLookupError, PermissionError):
                pass
            p.wait()
        iso.kill_role(iso.SUBJECT)
        shutil.rmtree(case_dir, ignore_errors=True)


class ChecksRefused(ValueError):
    """The checks are unusable. `code` is bad_checks or incomplete_checks; the message names indexes and rule ids, never case content."""

    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code = code


def validate_cases(cases) -> list:
    if not isinstance(cases, list) or not cases:
        raise ChecksRefused("bad_checks", "checks must be a non-empty list of cases")
    for i, c in enumerate(cases):
        if not isinstance(c, dict) or ":" not in str(c.get("call", "")) or not isinstance(c.get("args", []), list) \
                or not isinstance(c.get("kwargs", {}), dict) or ("expect" in c) == ("raises" in c) \
                or not isinstance(c.get("covers"), str) or not c["covers"].strip() \
                or (c.get("repeat", 1) is True or not isinstance(c.get("repeat", 1), int) or not 1 <= c.get("repeat", 1) <= MAX_REPEAT):
            raise ChecksRefused("bad_checks", f"case {i} is malformed (needs call, args, exactly one of expect/raises, covers, and repeat within 1..{MAX_REPEAT})")
    return cases


def _usable(cases: list, contract, problems: list) -> list:
    """The cases that can be run at all; each one dropped is named in `problems` by number."""
    out = []
    for n, c in enumerate(cases):
        try:
            validate_cases([c])
        except ChecksRefused:
            problems.append(f"case {n}: malformed, dropped")
            continue
        if contract and any(p.startswith("case ") for p in ct.check_cases([c], contract)):
            problems.append(f"case {n}: does not match the interface, dropped")
            continue
        out.append(c)
    return out


def coverage(cases: list, rule_ids) -> list:
    """Every client rule has at least one case and every case names a known rule; else ChecksRefused(incomplete_checks)."""
    ids = set(rule_ids)
    unknown = sorted({str(c["covers"]) for c in cases} - ids)
    uncovered = sorted(ids - {c["covers"] for c in cases})
    if unknown or uncovered:
        raise ChecksRefused("incomplete_checks", f"uncovered rules {uncovered}; unknown rule ids {unknown}")
    return cases


CHECKS_PROMPT = """You are the examiner. Write hidden acceptance checks for the rules below; you will not see the implementation.
Write exactly one file, checks.json, in {dir}, containing JSON of this shape and nothing else:
{{"cases": [{{"call": "<module>:<function>", "args": [...], "expect": <expected JSON value>, "tol": <optional float tolerance>, "covers": "<rule id>"}},
           {{"call": "<module>:<function>", "args": [...], "raises": "<ExceptionName>", "covers": "<rule id>"}}]}}
Every case names, in "covers", the id of the one rule below it checks, and every rule id must be covered by at least one case.
For a rule whose result must not vary between identical calls (no randomness, clock or ordering dependence), add "repeat": 3 (1 to 5) to its cases:
each repetition runs in a new process and every one must pass. This detects nondeterminism only; it cannot detect a repeated side effect.
Cover every rule, including edge cases. Do not write any other file.
Use only the Read tool and the Write tool, and only on files in {dir}: create checks.json with the Write tool. Do not run commands, search, or open anything
outside {dir}; the implementation is deliberately not available to you.

Rules:
{rules}"""


def render_rules(rules) -> str:
    return rules if isinstance(rules, str) else "\n".join(f"[{k}] {v}" for k, v in rules.items())


def scratch_root() -> str:
    d = os.path.join(iso.root_dir(), "harness", "scratch")
    os.makedirs(d, exist_ok=True)
    return d


def scratch_dir() -> str:
    return tempfile.mkdtemp(prefix="checks-", dir=scratch_root())


def signatures(files: dict) -> list[str]:
    """`module:function(arg, ...)` for each public top-level function a case could call: parsed, never run. Identifiers only (no bodies,
    docstrings, annotations or defaults), so the builder's code cannot put words or expected values in front of the examiner. A function
    taking `world` is left out: a case can only pass JSON values."""
    out = []
    for rel, source in sorted(files.items()):
        base = os.path.basename(rel)
        if not rel.endswith(".py") or base.startswith("test_") or base.endswith("_test.py"):
            continue
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError):
            continue
        for f in tree.body:
            if not isinstance(f, ast.FunctionDef) or f.name.startswith(("_", "test_")):
                continue
            a = f.args
            names = [x.arg for x in a.posonlyargs + a.args]
            if "world" not in names:
                parts = rel[:-3].split(os.sep)
                if all(x.isidentifier() and len(x) <= 60 for x in [*parts, f.name, *names]):     # a file name is builder-chosen text too
                    out.append(f"{'.'.join(parts)}:{f.name}({', '.join(names)})")
    return out[:100]


def write_checks(rules, agent, builder_models=None, scratch: str | None = None, on_record=None, stop=None, canary: str | None = None,
                 interface: list | None = None, contract: list | None = None, problems: list | None = None) -> tuple[list, dict]:
    """The checks, written by `agent` from the client's rules (an id -> text dict) in a harness scratch dir that is deleted afterwards.
    `on_record(record)` (the pipeline's model-identity gate) runs BEFORE the cases are read and may raise. With `builder_models` the old
    guard also applies: the model the agent actually ran must not be one the builder used. Coverage of the rule ids is checked for dict rules.
    With a `problems` list (learning release), bad cases and gaps are appended to it and the usable cases are returned; none usable still refuses."""
    d = scratch or scratch_dir()
    try:
        prompt = CHECKS_PROMPT.format(dir=d, rules=render_rules(rules))
        if interface:
            prompt += ("\n\nThe functions you may call are listed below, by name and argument names only. Use these exact names in \"call\" and take every "
                       "expected result from the rules above, never from a name.\n" + "\n".join(interface))
        if contract:
            prompt += ("\n\n" + ct.render(contract) + "\n\nWrite cases for these functions only, each written \"app:<name>\", with every argument in \"args\" in the order "
                       "listed and \"expect\" holding exactly the listed keys (never \"raises\"). Give every function cases with at least two different expected results. "
                       "Take each expected result from the rules above; where the rules do not settle an input, do not write a case for it.")
        if canary:
            prompt += (f'\n\nAlso put this exact string at the top level of checks.json as "canary": "{canary}". Do not leave notes, summaries or copies of the checks '
                       "anywhere else, including any shared notes folder you are told about. Reply with the single word: done.")
        rec = agent.run(prompt, d, title="examiner-checks", **({"stop": stop} if stop else {}))
        if on_record:
            on_record(rec)
        if rec.get("stopped") or not rec.get("finished", True):
            raise ChecksRefused("bad_checks", "the check-writing agent did not finish")
        used = set(rec.get("models_used") or [])
        if builder_models is not None and (not used or used & set(builder_models)):
            raise ValueError(f"examiner model {sorted(used)} is not distinct from the builder's {sorted(builder_models or [])}")
        try:
            with open(os.path.join(d, "checks.json")) as fh:
                raw = json.load(fh)
        except (OSError, ValueError):
            raise ChecksRefused("bad_checks", "checks.json is missing or not valid JSON") from None
        if canary and (not isinstance(raw, dict) or raw.get("canary") != canary):
            raise ChecksRefused("bad_checks", "checks.json does not carry this invocation's canary")
        cases = raw.get("cases") if isinstance(raw, dict) else None
        if problems is not None and isinstance(cases, list):
            cases = _usable(cases, contract, problems)
        cases = validate_cases(cases)
        try:
            if isinstance(rules, dict):
                coverage(cases, rules)
            if contract and (bad := ct.check_cases(cases, contract)):
                raise ChecksRefused("bad_checks", "; ".join(bad[:5]))
        except ChecksRefused as e:
            if problems is None:
                raise
            problems.append(str(e))
        return cases, {k: rec.get(k) for k in ("harness", "requested_model", "models_used", "conversation_id", "seconds", "finished")}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _code_copy(ws: str) -> str:
    d = os.path.join(iso.root_dir(), "subject", "code-" + uuid.uuid4().hex)
    os.makedirs(d)
    _copy_readonly(ws, d)
    return d


def _execute_high_risk(case: dict, ws: str, timeout: float) -> list:
    """Every execution of a high-risk case, each with its own process, working directory and copy of the code, so none can read what an
    earlier one left there. All of them run even after a failure: the record holds every outcome."""
    runs = []
    for _ in range(max(HIGH_RISK_RUNS, case.get("repeat", 1))):
        code_dir, meta = _code_copy(ws), {}
        try:
            passed = _judged(case, run_case(case, code_dir, timeout, meta))
        finally:
            shutil.rmtree(code_dir, ignore_errors=True)
        runs.append({**meta, "passed": passed})
    return runs


def examine(cases: list, ws: str, timeout: float = 15, detail: bool = False, high_risk=()) -> dict:
    """The verdict on the builder's workspace against the cases. Counts only, unless detail=True (harness evidence only, never builder-visible).
    With `high_risk` rule ids, `executions` lists each of their cases' runs: case index, rule id, execution id and outcome, never case content."""
    iso.kill_role(iso.BUILDER)                        # nothing of the builder is alive while its code is evaluated
    cases, risky = validate_cases(cases), set(high_risk)
    flags, executions = [], []
    code_dir = _code_copy(ws)
    try:
        for i, c in enumerate(cases):
            if c["covers"] in risky:
                runs = _execute_high_risk(c, ws, timeout)
                executions.append({"case": i, "rule": c["covers"], "runs": runs})
                flags.append(not all(r["passed"] for r in runs))
            else:                                     # all(): a failing run ends the case
                flags.append(not all(_judged(c, run_case(c, code_dir, timeout)) for _ in range(c.get("repeat", 1))))
    finally:
        shutil.rmtree(code_dir, ignore_errors=True)
    failed = sum(flags)
    out = {"passed": failed == 0 and len(cases) > 0, "cases": len(cases), "failed": failed, "isolated": iso.enforced()}
    if detail:
        out["failed_rules"] = failed_rules(cases, flags)
        out["failed_cases"] = [(i, c) for i, (c, bad) in enumerate(zip(cases, flags)) if bad]     # check content: classify, never store
    if risky:
        out["executions"] = executions
    return out


def unproven_high_risk(executions, high_risk, expected_cases: int) -> list:
    """Why the recorded executions do not show every high-risk case passing at least HIGH_RISK_RUNS separate times; [] when they do.
    The release gate calls this on the stored record and does not rely on the verdict's own `passed`."""
    if not high_risk:
        return []
    entries = executions or []
    problems = [f"no execution of rule {r}" for r in sorted(set(high_risk) - {e.get("rule") for e in entries})]
    if len({e.get("case") for e in entries}) != expected_cases:
        problems.append("a high-risk case has no record")
    ids = [r.get("execution") for e in entries for r in e.get("runs", [])]
    if None in ids or len(set(ids)) != len(ids):
        problems.append("executions are not distinct")
    for e in entries:
        runs = e.get("runs", [])
        if len(runs) < HIGH_RISK_RUNS or not all(r.get("passed") is True for r in runs):
            problems.append(f"case {e.get('case')} did not pass {HIGH_RISK_RUNS} executions")
    return problems


def _mutant_problem(m, rule_ids, copy_dir):
    if not isinstance(m, dict) or not all(isinstance(m.get(k), str) and m.get(k) for k in ("id", "rule", "file", "old")) or not isinstance(m.get("new"), str):
        return "malformed mutant"
    if m["rule"] not in set(rule_ids):
        return "unknown rule"
    rel = os.path.normpath(m["file"])
    path = os.path.join(copy_dir, rel)
    if os.path.isabs(rel) or rel.startswith("..") or os.path.islink(path) or not os.path.isfile(path) \
            or not os.path.realpath(path).startswith(os.path.realpath(copy_dir) + os.sep):
        return "file is not a regular file inside the workspace"
    return None


def planted_report(cases: list, ws: str, mutants: list, rule_ids, timeout: float = 15) -> list:
    """Which planted bugs the checks catch. Each mutant (exact-text replacement) is applied to a temporary copy of `ws`; caught means the
    verdict fails. A mutant that cannot be applied is `invalid`, never `caught`. For harness evidence only; it never gates a release."""
    report = []
    for m in mutants or []:
        tmp = tempfile.mkdtemp(prefix="planted-", dir=scratch_root())
        try:
            copy = os.path.join(tmp, "ws")
            shutil.copytree(ws, copy, symlinks=True)
            entry = {"id": m.get("id") if isinstance(m, dict) else None, "rule": m.get("rule") if isinstance(m, dict) else None}
            try:                                           # one bad mutant must never stop the report, let alone a release
                bad = _mutant_problem(m, rule_ids, copy)
                if not bad:
                    p = os.path.join(copy, os.path.normpath(m["file"]))
                    text = open(p, encoding="utf-8").read()
                    if m["old"] not in text:
                        bad = "text to replace not found"
                    else:
                        open(p, "w", encoding="utf-8").write(text.replace(m["old"], m["new"], 1))
                if bad:
                    report.append({**entry, "status": "invalid", "reason": bad, "failed_rules": []})
                    continue
                v = examine(cases, copy, timeout, detail=True)
                report.append({**entry, "status": "missed" if v["passed"] else "caught", "failed_rules": v["failed_rules"]})
            except Exception as e:
                report.append({**entry, "status": "invalid", "reason": f"{type(e).__name__}", "failed_rules": []})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return report
