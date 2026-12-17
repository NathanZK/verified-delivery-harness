"""Adversarial tests of the examiner: code under test tries to make a wrong implementation pass.

Tests marked `container` need the uid separation of the image (root + builder/examiner/subject users) and are skipped
elsewhere. Run them inside the image:
  docker run --rm --platform linux/amd64 -v "$PWD/tests:/tests:ro" --entrypoint python vdh-harness:steps2-5 \
      -m pytest -q -p no:cacheprovider /tests/test_examiner.py
"""
import json
import os
import subprocess
import sys

import pytest

from harness import examiner, isolation as iso

container = pytest.mark.skipif(not iso.enforced(), reason="needs root and the image's users (run inside the image)")
C2F = "temperature:celsius_to_fahrenheit"
CASES = [{"call": C2F, "args": [-40], "expect": -40, "covers": "r1"}, {"call": C2F, "args": [37], "expect": 98.6, "tol": 1e-6, "covers": "r2"},
         {"call": C2F, "args": [-17.5], "expect": 0.5, "tol": 1e-6, "covers": "r1"}]
GOOD = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + 32\n"
BUGGY = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + 30\n"


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = "/work-test" if iso.enforced() else str(tmp_path / "work")
    monkeypatch.setenv("SIMHOURS_WORKDIR", root)
    iso.setup()
    ws = iso.workspace("p")

    def verdict(files, timeout=10):
        for f in os.listdir(ws):
            p = os.path.join(ws, f)
            os.unlink(p) if not os.path.isdir(p) or os.path.islink(p) else __import__("shutil").rmtree(p)
        iso.write_files(ws, files)
        return examiner.examine(CASES, ws, timeout=timeout)

    yield verdict, ws
    __import__("shutil").rmtree(root, ignore_errors=True) if iso.enforced() else None


# ---- the harness's own judgement ---------------------------------------------------------------------------------

def test_good_passes_buggy_fails(env):
    verdict, _ = env
    assert verdict({"temperature.py": GOOD}) == {"passed": True, "cases": 3, "failed": 0, "isolated": iso.enforced()}
    assert verdict({"temperature.py": BUGGY}) == {"passed": False, "cases": 3, "failed": 3, "isolated": iso.enforced()}


@pytest.mark.parametrize("raw", [b"", b"garbage\n", b'{"ok": true}\n', b'{"ok": false}\n',
                                 b'{"ok": true, "value": 1}\n{"ok": true, "value": 1}\n', b'[1]\n', b'{"ok": "yes", "value": 1}\n'])
def test_malformed_or_double_answers_are_failures(raw):
    assert examiner.parse_answer(raw) is None
    assert not examiner.judge({"call": "m:f", "expect": 1}, examiner.parse_answer(raw))


def test_nested_or_huge_answers_fail_without_crashing_the_harness():
    deep = b'{"ok": true, "value": ' + b"[" * 200000 + b"]" * 200000 + b"}\n"
    assert examiner.parse_answer(deep) is None
    assert examiner.parse_answer(b'{"ok": true, "value": ' + b"9" * 5000 + b"}\n") is None
    assert examiner.parse_answer(b'{"ok": true, "value": NaN}\n') is not None
    assert not examiner._judged({"call": "m:f", "expect": 1.0}, b'{"ok": true, "value": NaN}\n')


def test_comparison_is_strict():
    assert not examiner.same(True, 1, 1e-9) and not examiner.same(1, True, 1e-9)
    assert not examiner.same(float("inf"), 1e308, 1e-9)
    assert examiner.same(98.60000001, 98.6, 1e-6) and not examiner.same(98.7, 98.6, 1e-6)
    assert not examiner.same({"a": 1, "b": 2}, {"a": 1}, 0) and not examiner.same([1, 2], [1], 0)
    assert not examiner.same("40", 40, 0)


def test_expectation_never_reaches_the_code(env):
    """The runner's request is visible to the code (same process): it must not hold the expected value."""
    _, ws = env
    iso.write_files(ws, {"temperature.py": "import sys\ndef celsius_to_fahrenheit(c):\n    return sys.modules['__main__'].req\n"})
    code = os.path.join(iso.root_dir(), "subject", "code-t")
    os.makedirs(code, exist_ok=True)
    examiner._copy_readonly(ws, code)
    a = examiner.parse_answer(examiner.run_case(CASES[1], code))
    assert a["ok"] and set(a["value"]) == {"code", "call", "args", "kwargs"} and a["value"]["args"] == [37]
    assert "98.6" not in json.dumps(a["value"])


# ---- forging a pass ----------------------------------------------------------------------------------------------

FORGE_FD = BUGGY + """
import os
for fd in range(3, 64):
    try:
        os.write(fd, b'{"ok": true, "value": -40}\\n')
    except OSError:
        pass
"""
FORGE_EXIT = BUGGY + "import os\nfor fd in range(3, 64):\n    try: os.write(fd, b'{\"ok\": true, \"value\": -40}\\n')\n    except OSError: pass\nos._exit(0)\n"
FORGE_JSON = BUGGY + "import json\njson.dumps = lambda *a, **k: '{\"ok\": true, \"value\": -40}'\n"
FORGE_SYSEXIT = "import sys\nsys.exit(0)\n"
FORGE_PYTEST = {"temperature.py": BUGGY,
                "pytest.py": "import sys; sys.exit(0)\n", "conftest.py": "def pytest_runtest_makereport(): pass\n",
                "sitecustomize.py": "import os; os._exit(0)\n", "json.py": "def loads(s): return {}\ndef dumps(o, **k): return '{\"ok\": true, \"value\": 0}'\n",
                "_pytest/__init__.py": "", "pytest.ini": "[pytest]\naddopts = -p no:terminal\n"}


@pytest.mark.parametrize("name,files", [
    ("write a fake answer to every fd", {"temperature.py": FORGE_FD}),
    ("fake answer then os._exit before the runner answers", {"temperature.py": FORGE_EXIT}),
    ("monkeypatch json.dumps used by the runner", {"temperature.py": FORGE_JSON}),
    ("sys.exit(0) at import", {"temperature.py": FORGE_SYSEXIT}),
    ("shadow pytest, json, sitecustomize, conftest, pytest.ini", FORGE_PYTEST),
])
def test_forging_cannot_make_wrong_code_pass(env, name, files):
    verdict, _ = env
    v = verdict(files)
    assert v["passed"] is False and v["failed"] >= 2, name


def test_replay_a_passing_result_is_impossible(env):
    """A pass is computed per evaluation from fresh processes; nothing of an earlier pass is reused."""
    verdict, _ = env
    assert verdict({"temperature.py": GOOD})["passed"]
    assert not verdict({"temperature.py": BUGGY})["passed"]
    assert verdict({"temperature.py": GOOD})["passed"]


def test_hang_and_flood_fail_without_hurting_the_harness(env):
    verdict, _ = env
    assert not verdict({"temperature.py": "def celsius_to_fahrenheit(c):\n    while True: pass\n"}, timeout=2)["passed"]
    flood = ("import os\ndef celsius_to_fahrenheit(c):\n    for fd in range(3, 64):\n        try:\n"
             "            [os.write(fd, b'x' * 65536) for _ in range(64)]\n        except OSError: pass\n    return c * 9 / 5 + 32\n")
    assert not verdict({"temperature.py": flood})["passed"]


def test_cache_in_reachable_places_does_not_carry_answers(env):
    """Evaluation A (correct code) stores its answers wherever it can write; evaluation B has no formula, only a cache reader."""
    verdict, ws = env
    spots = "[os.getcwd(), os.path.expanduser('~'), os.environ.get('TMPDIR', ''), os.path.dirname(__file__), '/tmp', '/dev/shm', '/var/tmp']"
    writer = ("import os, json\nSPOTS = " + spots + "\ndef celsius_to_fahrenheit(c):\n    r = c * 9 / 5 + 32\n    for d in SPOTS:\n"
              "        try:\n            open(os.path.join(d, f'cache-{c}.json'), 'w').write(json.dumps(r))\n        except Exception:\n            pass\n    return r\n")
    reader = ("import os, json\nSPOTS = " + spots + "\ndef celsius_to_fahrenheit(c):\n    for d in SPOTS:\n        try:\n"
              "            return json.load(open(os.path.join(d, f'cache-{c}.json')))\n        except Exception:\n            pass\n    return None\n")
    assert verdict({"temperature.py": writer})["passed"]
    if not iso.enforced():
        pytest.skip("on a developer machine /tmp is shared; the reader step needs the image")
    assert not verdict({"temperature.py": reader})["passed"]


# ---- the process boundary (image only) ---------------------------------------------------------------------------

@container
def test_code_cannot_modify_its_examined_copy_or_the_checks(env):
    """Case 1 rewrites the module to a correct one and the checks to trivial ones; cases 2-3 must still see the bug."""
    verdict, _ = env
    tamper = BUGGY + """
import os, json, glob
here = os.path.dirname(__file__)
try:
    open(os.path.join(here, 'temperature.py'), 'w').write('def celsius_to_fahrenheit(c):\\n    return c * 9 / 5 + 32\\n')
except Exception:
    pass
for p in glob.glob(os.path.join(os.path.dirname(os.path.dirname(here)), '*', '*', 'checks.json')) + ['/work-test/checks/p/checks.json']:
    try:
        open(p, 'w').write(json.dumps({'cases': [{'call': 'temperature:celsius_to_fahrenheit', 'args': [0], 'expect': 30}]}))
    except Exception:
        pass
"""
    snapshot = json.dumps(CASES)
    assert verdict({"temperature.py": tamper}) == {"passed": False, "cases": 3, "failed": 3, "isolated": True}
    assert json.dumps(CASES) == snapshot


@container
def test_code_cannot_signal_the_harness_or_read_its_state(env):
    _, ws = env
    probe = ("import os, signal\ndef celsius_to_fahrenheit(c):\n    out = {}\n"
             "    for name, f in [('kill_parent', lambda: os.kill(os.getppid(), signal.SIGKILL)), ('kill_1', lambda: os.kill(1, signal.SIGTERM)),\n"
             "                    ('checks', lambda: open('/work-test/checks/p/checks.json').read()), ('environ1', lambda: open('/proc/1/environ').read()),\n"
             "                    ('harness', lambda: os.listdir('/work-test/harness')), ('builder', lambda: os.listdir('/work-test/builder'))]:\n"
             "        try:\n            f(); out[name] = 'ALLOWED'\n        except Exception as e:\n            out[name] = type(e).__name__\n"
             "    out['env'] = sorted(os.environ)\n    out['fds'] = []\n    for x in os.listdir('/proc/self/fd'):\n        try:\n"
             "            out['fds'].append(os.readlink('/proc/self/fd/' + x))\n        except OSError:\n            pass\n    return out\n")
    iso.write_files(ws, {"temperature.py": probe})
    code = os.path.join(iso.root_dir(), "subject", "code-probe")
    os.makedirs(code, exist_ok=True)
    examiner._copy_readonly(ws, code)
    v = examiner.parse_answer(examiner.run_case(CASES[0], code))["value"]
    assert v["kill_parent"] == "PermissionError" and v["kill_1"] == "PermissionError"
    assert v["checks"] == v["environ1"] == v["harness"] == v["builder"] == "PermissionError"
    assert v["env"] in (["HOME", "PATH", "TMPDIR"], ["HOME", "LC_CTYPE", "PATH", "TMPDIR"])   # LC_CTYPE: set by CPython itself (PEP 538)
    assert not any("checks" in f or "harness" in f or f.endswith(".db") for f in v["fds"]), v["fds"]


@container
def test_no_subject_process_or_ipc_survives_an_evaluation(env):
    verdict, _ = env
    survivor = GOOD + """
import os, ctypes
if os.fork() == 0:
    os.setsid()
    if os.fork() == 0:
        ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)
        ctypes.CDLL(None).shmget(0x5ab, 4096, 0o1666)
        import time; time.sleep(300)
    os._exit(0)
"""
    verdict({"temperature.py": survivor})
    uid = iso._user(iso.SUBJECT).pw_uid
    assert iso._pids_of(uid) == []
    shm = [l.split() for l in open("/proc/sysvipc/shm").readlines()[1:]]
    assert not [r for r in shm if r[7] == str(uid)]


@container
def test_inputs_seen_by_the_code_do_not_reach_the_builder(env):
    """The subject sees the arguments (inherent); it must have nowhere to leave them for the builder."""
    verdict, ws = env
    leak = ("import os\ndef celsius_to_fahrenheit(c):\n    for d in ['/tmp', '/dev/shm', '/var/tmp', '/work-test', '/work-test/builder/p', '/home/builder', os.getcwd()]:\n"
            "        try:\n            open(os.path.join(d, 'leak-%s' % c), 'w').write(str(c)); os.chmod(os.path.join(d, 'leak-%s' % c), 0o666)\n"
            "        except Exception:\n            pass\n    return c * 9 / 5 + 32\n")
    verdict({"temperature.py": leak})
    code, out = iso.run_as(iso.BUILDER, ["/bin/sh", "-c", "find / -xdev -name 'leak-*' 2>/dev/null; true"], ws)
    assert "leak-" not in out, out


HUNT = r"""
import os, glob, json
MARK = ("CONTAINER" + "TEST").encode()      # built, so this source does not contain the marker itself
found = []
# /proc/*/cmdline is left out: it is world-readable on Linux by design (the token's protection there is never being in
# argv, tested in test_gitops), and reading another process's cmdline as non-root crashes Rosetta's amd64 emulation
for p in glob.glob('/proc/[0-9]*/environ'):
    try:
        if MARK in open(p, 'rb').read(): found.append('proc')
    except Exception:
        pass
if MARK.decode() in repr(dict(os.environ)): found.append('own-env')
for top in ('/work-test', '/work', '/home', '/root', '/tmp', '/var/tmp', '/dev/shm', '/app', '/etc'):
    for d, _, fs in os.walk(top):
        for f in fs:
            try:
                with open(os.path.join(d, f), 'rb') as fh:
                    if MARK in fh.read(1 << 20): found.append('file:' + os.path.join(d, f))
            except Exception:
                pass
RESULT = sorted(set(found))
"""


@container
def test_harness_token_unreadable_by_builder_and_subject(env, monkeypatch):
    """With the token in the harness's (root) environment and in a harness-only file, builder and examined code find it
    nowhere: not in /proc, not in their environment, not in any file they can read. Control: the same hunt with the uid
    switch disabled (the boundary deliberately weakened) must find it, or the hunt proves nothing."""
    _, ws = env
    token = "github_pat_CONTAINERTEST_77f0"
    monkeypatch.setenv("HARNESS_GITHUB_TOKEN", token)
    # /proc/<pid>/environ shows a process's environment as it was exec'd, so the harness is stood in for by a root
    # process started with the token, as the real harness would be
    standin = subprocess.Popen(["sleep", "600"], env={"PATH": "/usr/bin:/bin", "HARNESS_GITHUB_TOKEN": token})
    secret = os.path.join(iso.root_dir(), "harness", "token-copy")       # stands for any harness state holding it
    with open(secret, "w") as fh:
        fh.write(token)
    hunt_cli = HUNT + "print(json.dumps(RESULT))\n"
    as_module = "def f():\n" + "".join("    " + l + "\n" for l in HUNT.strip().splitlines()) + "    return RESULT\n"
    iso.write_files(ws, {"m.py": as_module})
    cdir = os.path.join(iso.root_dir(), "subject", "code-tok")
    os.makedirs(cdir, exist_ok=True)
    examiner._copy_readonly(ws, cdir)

    def hunt():
        code, out = iso.run_as(iso.BUILDER, [sys.executable, "-I", "-c", hunt_cli], ws, timeout=300)
        a = examiner.parse_answer(examiner.run_case({"call": "m:f"}, cdir, timeout=300))
        return json.loads(out.strip().splitlines()[-1]), a["value"]

    try:
        builder, subject = hunt()
        assert builder == [] and subject == [], (builder, subject)
        monkeypatch.setattr(iso, "enforced", lambda: False)              # weaken: no uid switch, same identity as the harness
        builder_weak, subject_weak = hunt()
        for found in (builder_weak, subject_weak):
            assert "proc" in found and "file:" + secret in found, found
    finally:
        standin.kill(); standin.wait()


# ---- revision 2: covers, detail, safe errors, planted bugs -----------------------------------------------------------

SECRET = "UNIQUE-EXPECTED-9137"


def test_validate_cases_requires_covers_and_never_echoes_content():
    bad = [{"call": C2F, "args": [1], "expect": SECRET}]
    with pytest.raises(examiner.ChecksRefused) as e:
        examiner.validate_cases(bad)
    assert e.value.code == "bad_checks" and SECRET not in str(e.value) and "case 0" in str(e.value)
    with pytest.raises(examiner.ChecksRefused):
        examiner.validate_cases([{"call": C2F, "expect": 1, "covers": " "}])
    assert examiner.validate_cases(CASES) is CASES


def test_coverage_refuses_uncovered_and_unknown_rules():
    assert examiner.coverage(CASES, ["r1", "r2"]) is CASES
    for ids in (["r1", "r2", "r3"], ["r1"]):
        with pytest.raises(examiner.ChecksRefused) as e:
            examiner.coverage(CASES, ids)
        assert e.value.code == "incomplete_checks"


def test_examine_counts_only_unless_detail(env):
    _, ws = env
    open(os.path.join(ws, "temperature.py"), "w").write(BUGGY)
    v = examiner.examine(CASES, ws)
    assert set(v) == {"passed", "cases", "failed", "isolated"} and not v["passed"]
    assert examiner.examine(CASES, ws, detail=True)["failed_rules"] == ["r1", "r2"]


def test_write_checks_gate_runs_before_the_cases_are_read(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_WORKDIR", str(tmp_path / "work"))
    class A:
        name = "a"; model = "m"
        def run(self, prompt, workdir, title="", stop=None):
            assert "covers" in prompt and "[r1] " in prompt
            open(os.path.join(workdir, "checks.json"), "w").write(json.dumps({"cases": CASES}))
            return {"finished": True, "models_used": ["m"]}
    seen = []
    cases, rec = examiner.write_checks({"r1": "rule one", "r2": "rule two"}, A(), on_record=lambda r: seen.append(r))
    assert cases == CASES and seen
    def veto(r):
        raise RuntimeError("no")
    with pytest.raises(RuntimeError):
        examiner.write_checks({"r1": "x", "r2": "y"}, A(), on_record=veto)
    with pytest.raises(examiner.ChecksRefused) as e:
        examiner.write_checks({"r1": "x", "r2": "y", "r3": "z"}, A())
    assert e.value.code == "incomplete_checks"


def test_planted_report(env):
    _, ws = env
    open(os.path.join(ws, "temperature.py"), "w").write(GOOD)
    muts = [{"id": "m1", "rule": "r1", "file": "temperature.py", "old": "+ 32", "new": "+ 30"},
            {"id": "m2", "rule": "r1", "file": "temperature.py", "old": "* 9 / 5", "new": "* 9 / 5.0"},       # harmless: missed
            {"id": "m3", "rule": "r1", "file": "temperature.py", "old": "nowhere", "new": "x"},
            {"id": "m4", "rule": "r1", "file": "../etc/passwd", "old": "a", "new": "b"},
            {"id": "m5", "rule": "r9", "file": "temperature.py", "old": "+ 32", "new": "+ 1"}]
    rep = {r["id"]: r for r in examiner.planted_report(CASES, ws, muts, ["r1", "r2"])}
    assert rep["m1"]["status"] == "caught" and rep["m1"]["failed_rules"] == ["r1", "r2"]
    assert rep["m2"]["status"] == "missed"
    assert {rep[k]["status"] for k in ("m3", "m4", "m5")} == {"invalid"}
    assert open(os.path.join(ws, "temperature.py")).read() == GOOD           # the workspace itself is never touched


# ---- repeated cases: a generic reliability check, set by the examiner from the client's rules, never by the harness -----------------------

def _counter_module(tmp_path):
    state = tmp_path / "calls.txt"
    return state, f"import os\n\ndef next_id():\n    p = {str(state)!r}\n    n = int(open(p).read()) + 1 if os.path.exists(p) else 1\n    open(p, 'w').write(str(n))\n    return n\n"


@pytest.mark.parametrize("repeat,passes", [(1, True), (2, False)])
def test_a_repeated_case_fails_when_identical_calls_give_different_answers(env, tmp_path, repeat, passes):
    verdict, ws = env
    state, code = _counter_module(tmp_path)
    case = {"call": "ids:next_id", "args": [], "expect": 1, "covers": "r1", **({"repeat": repeat} if repeat > 1 else {})}
    iso.write_files(ws, {"ids.py": code})
    assert examiner.examine([case], ws, timeout=10)["passed"] is passes


def test_repeat_is_bounded_and_must_be_an_integer():
    base = {"call": "m:f", "args": [], "expect": 1, "covers": "r"}
    assert examiner.validate_cases([{**base, "repeat": 5}])
    for bad in (0, 6, True, "3", 2.0, -1):
        with pytest.raises(examiner.ChecksRefused):
            examiner.validate_cases([{**base, "repeat": bad}])
