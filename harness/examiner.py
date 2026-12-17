"""The examiner: hidden checks written by a coding agent on a different model from the builder, and a verdict decided by
the harness, not by anything the code under test can write.

Checks are data, not test code: a list of cases
    {"call": "module:function", "args": [...], "kwargs": {...}, "expect": <json value>, "tol": 1e-9}
or  {"call": ..., "args": [...], "raises": "ValueError"}
written by write_checks() in a scratch directory outside any product workspace, then held by the harness (in memory,
and in the checks store, gitops.checks_put/checks_get), never in the builder's workspace or prompt.

For each case the harness starts a NEW process (in the Linux image: as the `subject` user): `python -I -S -c RUNNER`, its working
directory a fresh empty dir, the code a root-owned read-only copy of the builder's files, no inherited file descriptors,
an empty environment, and resource limits. The process receives the call and the arguments on stdin, never the
expected value, and answers one JSON line. The harness compares that answer with the expectation in its own process.

So nothing the code does can produce a pass except returning the expected values: there is no report, exit code or
file to forge. Writing a fake answer line is the same as returning that value. After every case all `subject`
processes and its SysV IPC objects are removed and its directory deleted, so no case and no evaluation can leave state
for the next. The builder learns only {passed, cases, failed, isolated}.

Not prevented: the subject sees the ARGUMENTS of each case (code must receive its inputs) and, if the container has
outbound network, could send them out; a kernel or container escape. On a machine where the harness is not root,
uids are not separated and the verdict says isolated=False (the comparison still happens in the harness).
"""
from __future__ import annotations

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


def run_case(case: dict, code_dir: str, timeout: float = 15) -> bytes:
    """One case in a fresh subject process; returns what it wrote on stdout (bounded)."""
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


def validate_cases(cases) -> list:
    if not isinstance(cases, list) or not cases:
        raise ValueError("checks must be a non-empty list of cases")
    for c in cases:
        if not isinstance(c, dict) or ":" not in str(c.get("call", "")) or not isinstance(c.get("args", []), list) \
                or not isinstance(c.get("kwargs", {}), dict) or ("expect" in c) == ("raises" in c):
            raise ValueError(f"bad case: {json.dumps(c)[:200]}")
    return cases


CHECKS_PROMPT = """You are the examiner. Write hidden acceptance checks for the rules below; you will not see the implementation.
Write exactly one file, checks.json, in {dir}, containing JSON of this shape and nothing else:
{{"cases": [{{"call": "<module>:<function>", "args": [...], "expect": <expected JSON value>, "tol": <optional float tolerance>}},
           {{"call": "<module>:<function>", "args": [...], "raises": "<ExceptionName>"}}]}}
Cover every rule, including edge cases. Do not write any other file.

Rules:
{rules}"""


def write_checks(rules: str, agent, builder_models, scratch: str | None = None) -> tuple[list, dict]:
    """The checks, written by `agent` from the client's rules in a scratch dir that is deleted afterwards. Refuses if the
    model the agent actually ran (its own record) is one the builder used: the examiner must be a different model."""
    d = scratch or tempfile.mkdtemp(prefix="vdh-checks-")
    try:
        rec = agent.run(CHECKS_PROMPT.format(dir=d, rules=rules), d, title="examiner-checks")
        used = set(rec.get("models_used") or [])
        if not used or used & set(builder_models or []):
            raise ValueError(f"examiner model {sorted(used)} is not distinct from the builder's {sorted(builder_models or [])}")
        with open(os.path.join(d, "checks.json")) as fh:
            cases = validate_cases(json.load(fh).get("cases"))
        return cases, {k: rec.get(k) for k in ("harness", "requested_model", "models_used", "conversation_id", "seconds", "finished")}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def examine(cases: list, ws: str, timeout: float = 15) -> dict:
    """The verdict on the builder's workspace against the cases. Only counts leave this function."""
    iso.kill_role(iso.BUILDER)                        # nothing of the builder is alive while its code is evaluated
    cases = validate_cases(cases)
    code_dir = os.path.join(iso.root_dir(), "subject", "code-" + uuid.uuid4().hex)
    os.makedirs(code_dir)
    try:
        _copy_readonly(ws, code_dir)
        failed = sum(not _judged(c, run_case(c, code_dir, timeout)) for c in cases)
    finally:
        shutil.rmtree(code_dir, ignore_errors=True)
    return {"passed": failed == 0 and len(cases) > 0, "cases": len(cases), "failed": failed, "isolated": iso.enforced()}
