import json
import os
import sqlite3
import subprocess
import sys

import pytest

from harness import agent as agentmod, build as buildmod, examiner, isolation as iso, smoke
from harness.build import build, read_files

GOOD = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + 32\n"
BUGGY = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + 30\n"
TESTS = "from temperature import celsius_to_fahrenheit as f\ndef test_a():\n    assert f(100) == 212\n"
CASES = [{"call": "temperature:celsius_to_fahrenheit", "args": [-40], "expect": -40},
         {"call": "temperature:celsius_to_fahrenheit", "args": [37], "expect": 98.6, "tol": 1e-6}]


class FakeAgent:
    """Writes the given files (one dict per round) into the directory it is given, like a coding agent would."""
    name = "fake"

    def __init__(self, rounds, model="m-build"):
        self.rounds, self.model, self.prompts = list(rounds), model, []

    def run(self, prompt, workdir, title=""):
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
    assert [l.get("outcome") for l in lines[:2]] == ["tests_failed", "tests_passed"]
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
    with pytest.raises(ValueError, match="bad case"):
        examiner.write_checks("rules", FakeAgent([{"checks.json": json.dumps({"cases": [{"call": "nofn", "expect": 1}]})}], model="e"), ["b"])


def test_smoke_chain_end_to_end_with_fake_agents(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_WORKDIR", str(tmp_path / "work"))
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    builder = FakeAgent([{"temperature.py": GOOD, "test_temperature.py": TESTS}], model="m-build")
    checker = FakeAgent([{"checks.json": json.dumps({"cases": CASES})}], model="m-exam")
    ev = smoke.run(env={"HARNESS_GIT_REMOTE": f"file://{bare}", "EVIDENCE_DIR": str(tmp_path / "ev")}, builder=builder, checker=checker)
    assert ev.get("error") is None, ev.get("error")
    assert ev["checks_store"] == "memory" and ev["checks"]["cases"] == 2
    assert ev["verdict"]["passed"] and ev["push"]["verified"]
    assert "checks" not in " ".join(builder.prompts) and "98.6" not in builder.prompts[0].split("tests for it")[0]
    ws = iso.workspace(smoke.PRODUCT)
    assert "checks.json" not in os.listdir(ws)


def test_smoke_refuses_when_builder_and_examiner_ran_the_same_model(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_WORKDIR", str(tmp_path / "work"))
    builder = FakeAgent([{"temperature.py": GOOD, "test_temperature.py": TESTS}], model="same")
    checker = FakeAgent([{"checks.json": json.dumps({"cases": CASES})}], model="same")
    builder.model = "requested-other"                     # asked for another model, but the store says it ran "same"
    orig = builder.run
    builder.run = lambda p, w, title="": {**orig(p, w, title), "models_used": ["same"]}
    ev = smoke.run(env={}, builder=builder, checker=checker)
    assert "same model" in (ev.get("error") or "") and "verdict" not in ev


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
    with pytest.raises(agentmod.AgentError, match="available: \\['antigravity'\\]"):
        agentmod.make_agent("nope", "m1")


def test_smoke_has_no_default_agent_or_model(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_WORKDIR", str(tmp_path / "work"))
    ev = smoke.run(env={"HARNESS_AGENT": "antigravity"})
    assert "no coding agent configured" in ev["error"] and "HARNESS_BUILDER_MODEL" in ev["error"]


def test_visible_tests_ignore_stale_bytecode(tmp_path):
    # same size, same second: Python's pyc check cannot tell these apart
    ws = str(tmp_path)
    for code in (BUGGY, GOOD):
        open(os.path.join(ws, "temperature.py"), "w").write(code)
        open(os.path.join(ws, "test_temperature.py"), "w").write(TESTS)
        os.utime(os.path.join(ws, "temperature.py"), (1_000_000, 1_000_000))
        subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], cwd=ws, capture_output=True)  # the agent's own run leaves a pyc
    assert iso.visible_tests(ws)[0] == 0
