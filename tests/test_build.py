import json
import os
import sqlite3
import subprocess
import sys

import pytest

from harness import agent as agentmod, build as buildmod, examiner, isolation as iso
from harness.build import build, read_files

GOOD = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + 32\n"
BUGGY = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + 30\n"
TESTS = "from temperature import celsius_to_fahrenheit as f\ndef test_a():\n    assert f(100) == 212\n"
CASES = [{"call": "temperature:celsius_to_fahrenheit", "args": [-40], "expect": -40, "covers": "c2f"},
         {"call": "temperature:celsius_to_fahrenheit", "args": [37], "expect": 98.6, "tol": 1e-6, "covers": "c2f"}]


class FakeAgent:
    """Writes the given files (one dict per round) into the directory it is given, like a coding agent would."""
    name = "fake"

    def __init__(self, rounds, model="m-build"):
        self.rounds, self.model, self.prompts = list(rounds), model, []

    def run(self, prompt, workdir, title="", stop=None):
        self.prompts.append(prompt)
        for p, c in self.rounds.pop(0).items():
            os.makedirs(os.path.dirname(os.path.join(workdir, p)), exist_ok=True)
            with open(os.path.join(workdir, p), "w") as fh:
                fh.write(c)
        return {"harness": self.name, "requested_model": self.model, "models_used": [self.model], "conversation_id": "c1",
                "finished": True, "seconds": 0.1, "model_calls": 1, "usage_raw": [{"2": 5}], "cost_usd": None}


def pytest_in(ws):
    p = subprocess.run([sys.executable, "-B", "-P", "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=ws, capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def test_build_retries_with_test_output_and_ledgers_every_round(tmp_path):
    ws, ledger = str(tmp_path / "ws"), str(tmp_path / "l" / "stages.jsonl")
    os.makedirs(ws)
    a = FakeAgent([{"temperature.py": BUGGY, "test_temperature.py": TESTS}, {"temperature.py": GOOD}])
    r = build("task", ws, a, pytest_in, product="p", ledger_path=ledger)
    assert r.ok and r.rounds == 2 and "212" in a.prompts[1] and "fail" in a.prompts[1]
    lines = [json.loads(l) for l in open(ledger)]
    assert [l.get("outcome") for l in lines[:2]] == ["tests_failed", "ok"]
    assert lines[0]["harness"] == "fake" and lines[0]["model"] == ["m-build"] and lines[0]["cost_usd"] is None
    assert lines[-1]["summary"] and lines[-1]["ok"]


def test_build_gives_up_and_survives_agent_errors(tmp_path):
    ws = str(tmp_path / "ws"); os.makedirs(ws)
    r = build("t", ws, FakeAgent([{"temperature.py": BUGGY, "test_temperature.py": TESTS}] * 3), pytest_in)
    assert not r.ok and r.rounds == 3
    class Broken:
        name = "x"
        def run(self, *a, **k):
            raise agentmod.AgentError("Antigravity is not running")
    r = build("t", ws, Broken(), pytest_in)
    assert not r.ok and "not running" in r.error and r.ledger[0]["outcome"] == "agent_error"


def test_read_files_skips_hidden_links_and_caches(tmp_path):
    ws = tmp_path / "ws"; (ws / ".git").mkdir(parents=True); (ws / "__pycache__").mkdir(); (ws / "pkg").mkdir()
    (ws / ".git" / "config").write_text("[core]\nfsmonitor = evil")
    (ws / "__pycache__" / "x.pyc").write_text("x"); (ws / ".env").write_text("K=1")
    (ws / "a.py").write_text("A"); (ws / "pkg" / "b.py").write_text("B"); (ws / "bin").write_bytes(b"\xff\xfe\x00")
    os.symlink("/etc/passwd", ws / "link.py")
    assert read_files(str(ws)) == {"a.py": "A", os.path.join("pkg", "b.py"): "B"}


def test_write_checks_uses_a_scratch_dir_and_requires_a_different_model(tmp_path):
    seen = {}
    class Checker(FakeAgent):
        def run(self, prompt, workdir, title=""):
            seen["dir"] = workdir
            return super().run(prompt, workdir, title)
    cases, rec = examiner.write_checks("rules", Checker([{"checks.json": json.dumps({"cases": CASES})}], model="m-exam"), ["m-build"])
    assert cases == CASES and rec["models_used"] == ["m-exam"] and not os.path.exists(seen["dir"])
    with pytest.raises(ValueError, match="not distinct"):
        examiner.write_checks("rules", FakeAgent([{"checks.json": json.dumps({"cases": CASES})}], model="m-build"), ["m-build"])
    with pytest.raises(ValueError, match="malformed"):
        examiner.write_checks("rules", FakeAgent([{"checks.json": json.dumps({"cases": [{"call": "nofn", "expect": 1}]})}], model="e"), ["b"])


# ---- the Antigravity adapter, against a fake agentapi and a fake conversation store --------------------------------

def _meta(model_id):
    inner = b"\x9a\x01" + bytes([len(model_id)]) + model_id.encode()      # field 19, length-delimited
    return b"\x0a" + bytes([len(inner)]) + inner                           # field 1


def test_antigravity_adapter_reports_the_model_the_store_recorded(tmp_path):
    home = tmp_path / "agy"; (home / "daemon").mkdir(parents=True); (home / "conversations").mkdir()
    (home / "daemon" / "hub_1.json").write_text(json.dumps({"httpPort": 1, "csrfToken": "x"}))
    db = sqlite3.connect(home / "conversations" / "cid-1.db")
    db.execute("create table gen_metadata (idx int, data blob)"); db.execute("create table steps (idx int, status int, step_payload blob, metadata blob)")
    db.execute("insert into gen_metadata values (0, ?)", (_meta("flash-fallback"),)); db.execute("insert into steps values (0, 3, null, null)")
    db.commit(); db.close()
    work = tmp_path / "w"; work.mkdir()
    calls = []
    def runner(argv, **k):
        calls.append(argv)
        (work / agentmod.DONE).write_text("")
        return subprocess.CompletedProcess(argv, 0, json.dumps({"response": {"newConversation": {"conversationId": "cid-1"}}}), "")
    a = agentmod.Antigravity("gemini-4-hydrogen-low", poll=0.01, settle=0, home=str(home), runner=runner)
    rec = a.run("do it", str(work))
    assert rec["requested_model"] == "gemini-4-hydrogen-low" and rec["models_used"] == ["flash-fallback"]
    assert rec["finished"] and rec["all_steps_done"] and rec["cost_usd"] is None
    assert calls[0][2] == "--model=gemini-4-hydrogen-low" and str(work) in calls[0][-1]
    assert not (work / agentmod.DONE).exists()


def test_antigravity_not_running_is_an_agent_error(tmp_path):
    with pytest.raises(agentmod.AgentError, match="not running"):
        agentmod.env(str(tmp_path))


def test_make_agent_selects_an_adapter_by_name():
    a = agentmod.make_agent("antigravity", "m1")
    assert isinstance(a, agentmod.Antigravity) and a.model == "m1" and a.name == "antigravity"
    with pytest.raises(agentmod.AgentError, match="available: \\['antigravity', 'api', 'claude-code', 'claude-desktop'\\]"):
        agentmod.make_agent("nope", "m1")


def test_smoke_has_no_default_agent_or_model(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_WORKDIR", str(tmp_path / "work"))
    from harness import smoke
    from harness.store import Store
    ev = smoke.run(env={"HARNESS_AGENT": "antigravity", "HARNESS_PRODUCT": "examples.temperature.product:TemperatureProduct"}, store=Store(str(tmp_path / "s.db")))
    assert ev["state"] == "refused" and ev["reason"] == "bad_routes"


def test_visible_tests_ignore_stale_bytecode(tmp_path):
    # same size, same second: Python's pyc check cannot tell these apart
    ws = str(tmp_path)
    for code in (BUGGY, GOOD):
        open(os.path.join(ws, "temperature.py"), "w").write(code)
        open(os.path.join(ws, "test_temperature.py"), "w").write(TESTS)
        os.utime(os.path.join(ws, "temperature.py"), (1_000_000, 1_000_000))
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=ws, capture_output=True)  # the agent's own run leaves a pyc
    assert iso.visible_tests(ws)[0] == 0


# ---- stop, completion, per-round identity hook (revision 2) -------------------------------------------------------

def test_unfinished_agent_is_never_ok_even_when_tests_pass(tmp_path):
    ws = str(tmp_path / "ws"); os.makedirs(ws)
    a = FakeAgent([{"temperature.py": GOOD, "test_temperature.py": TESTS}])
    orig = a.run
    a.run = lambda p, w, title="": {**orig(p, w, title), "finished": False}
    r = build("t", ws, a, pytest_in)
    assert not r.ok and r.outcome == "agent_unfinished" and r.rounds == 1 and r.ledger[0]["outcome"] == "agent_unfinished"


def test_stopped_record_and_stop_between_rounds(tmp_path):
    ws = str(tmp_path / "ws"); os.makedirs(ws)
    class Stopper(FakeAgent):
        def run(self, prompt, workdir, title="", stop=None):
            return {**super().run(prompt, workdir, title), "finished": False, "stopped": "kill_switch"}
    r = build("t", ws, Stopper([{"a.py": "x"}]), pytest_in, stop=lambda: None)
    assert r.outcome == "stopped" and r.stopped == "kill_switch" and r.ledger[0]["outcome"] == "stopped"
    a = FakeAgent([{"temperature.py": BUGGY, "test_temperature.py": TESTS}] * 3)
    r = build("t", ws, a, pytest_in, stop=lambda: "budget_runs" if len(a.prompts) >= 1 else None)
    assert r.outcome == "stopped" and r.rounds == 1 and len(a.prompts) == 1       # no second agent run


def test_after_round_can_end_the_stage_before_the_next_round(tmp_path):
    ws = str(tmp_path / "ws"); os.makedirs(ws)
    class Bad(Exception):
        code = "model_substituted"
    def gate(rec):
        raise Bad("not acceptable")
    a = FakeAgent([{"temperature.py": BUGGY, "test_temperature.py": TESTS}] * 3)
    r = build("t", ws, a, pytest_in, after_round=gate)
    assert r.outcome == "model_substituted" and len(a.prompts) == 1 and not r.ok


def test_antigravity_honours_stop_and_maps_store_errors(tmp_path):
    home = tmp_path / "agy"; (home / "daemon").mkdir(parents=True); (home / "conversations").mkdir()
    (home / "daemon" / "hub_1.json").write_text(json.dumps({"httpPort": 1, "csrfToken": "x"}))
    work = tmp_path / "w"; work.mkdir()
    def runner(argv, **k):
        return subprocess.CompletedProcess(argv, 0, json.dumps({"response": {"newConversation": {"conversationId": "c9"}}}), "")
    a = agentmod.Antigravity("m", poll=0.01, settle=0, home=str(home), runner=runner, timeout=5)
    rec = a.run("x", str(work), stop=lambda: "kill_switch")
    assert rec["stopped"] == "kill_switch" and rec["finished"] is False and rec["models_used"] == []
    def done_runner(argv, **k):
        (work / agentmod.DONE).write_text("")
        return runner(argv, **k)
    with pytest.raises(agentmod.AgentError, match="unreadable"):
        agentmod.Antigravity("m", poll=0.01, settle=0, home=str(home), runner=done_runner, timeout=5).run("x", str(work))     # no conversation db yet
    def timeout_runner(argv, **k):
        raise subprocess.TimeoutExpired(argv, 60)
    with pytest.raises(agentmod.AgentError, match="timed out"):
        agentmod.Antigravity("m", home=str(home), runner=timeout_runner).run("x", str(work))
