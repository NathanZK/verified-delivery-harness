"""Regression tests for the adversarial review of the pipeline: each reproduces a failure that the first version had."""
import json
import os
import subprocess
import threading
import time

import pytest

from harness import examiner, gitops
from harness.agentbase import AgentError
from harness.claude_code import ClaudeCode, _tokens
from harness.pipeline import Ledger
from harness.store import scope
from tests.pipeline_support import BOT, CASES, GOOD, TESTS, Rig, ScriptAgent


def shipped_names(rig, run_id):
    full = next(r for r in rig.gh.repos if not r.endswith("vdh-checks") and rig.gh.repos[r].get("description", "").startswith("vdh:order"))
    bare = rig.gh.repos[full]["clone_url"][7:]
    out = subprocess.run(["git", "--git-dir", bare, "ls-tree", "-r", "--name-only", "main"], capture_output=True, text=True).stdout.split()
    return sorted(out)


# ---- F1: one file set is judged and shipped --------------------------------------------------------------------------

def test_a_file_the_release_would_drop_is_refused_at_the_freeze_before_any_check_exists(tmp_path, monkeypatch):
    """First version: a non-UTF-8 helper made the checks pass on code that shipped without it. Now the freeze refuses it."""
    rig = Rig(tmp_path, monkeypatch, builder_files={"temperature.py": "from helper import f\ndef celsius_to_fahrenheit(c):\n    return f(c)\n", "test_temperature.py": TESTS.replace("import celsius_to_fahrenheit as f", "import celsius_to_fahrenheit as f")})
    rig.builder.on_run = lambda n, wd, stop: open(os.path.join(wd, "helper.py"), "wb").write(b"# caf\xe9\ndef f(c):\n    return c * 9 / 5 + 32\n")
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "freeze_refused" and "helper.py (non_utf8)" in out["detail"]
    assert not rig.checker.prompts and not [k for k in rig.gh.files if k[1].endswith("checks.json")] and out["release"] is None


@pytest.mark.parametrize("make,reason", [("big", "oversize"), ("link", "link"), ("shadow", "shadows_stdlib")])
def test_oversize_links_and_stdlib_shadowing_files_are_refused_too(tmp_path, monkeypatch, make, reason):
    rig = Rig(tmp_path, monkeypatch)
    def hook(n, wd, stop):
        if make == "big":
            open(os.path.join(wd, "data.txt"), "w").write("x" * ((1 << 20) + 5))
        elif make == "link":
            os.symlink("/etc/hosts", os.path.join(wd, "hosts_link"))
        else:
            open(os.path.join(wd, "json.py"), "w").write("loads = lambda s: 0\n")
    rig.builder.on_run = hook
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "freeze_refused" and reason in out["detail"] and not rig.checker.prompts


def test_hidden_files_and_caches_are_left_out_consistently_and_the_shipped_tree_is_the_examined_tree(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    def hook(n, wd, stop):
        os.makedirs(os.path.join(wd, ".git"), exist_ok=True); open(os.path.join(wd, ".git", "config"), "w").write("[core]\nfsmonitor = evil")
        open(os.path.join(wd, ".env"), "w").write("K=1")
        os.makedirs(os.path.join(wd, "__pycache__"), exist_ok=True); open(os.path.join(wd, "__pycache__", "x.pyc"), "w").write("x")
    rig.builder.on_run = hook
    out = rig.run()
    assert out["state"] == "released", out
    assert shipped_names(rig, out["run_id"]) == ["docs/analysis.md", "docs/plan.md", "temperature.py", "test_temperature.py"]
    ev = json.load(open(out["evidence_path"]))
    assert ".env" in ev["frozen"]["left_out_by_policy"] and any(p.startswith(".git") for p in ev["frozen"]["left_out_by_policy"])


# ---- F2: a reused order id in a new run is a new build ---------------------------------------------------------------

def test_a_new_run_that_reuses_an_order_id_builds_again_and_never_returns_the_old_outcome(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.spec["run_key"] = "run-A"
    first = rig.run()
    assert first["state"] == "released" and len(rig.builder.prompts) == 1
    rig.spec.update(run_key="run-B", brief="A different client entirely.")
    second = rig.run()
    assert second["state"] == "released" and second["run_id"] != first["run_id"] and len(rig.builder.prompts) == 2
    assert second["release"]["repo_url"] != first["release"]["repo_url"]                    # its own repository: the first run's is untouched
    rig.spec["run_key"] = "run-A"
    again = rig.run()
    assert again["run_id"] == first["run_id"] and len(rig.builder.prompts) == 2             # the same run id returns its own recorded outcome
    rig.spec["run_key"] = "bad key with spaces"
    assert rig.run()["reason"] == "bad_spec"


def test_two_runs_of_the_same_order_id_wait_for_each_other_instead_of_failing_as_busy(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    started, results = [], {}
    def during(n, wd, stop):
        if not started:
            t = threading.Thread(target=lambda: results.setdefault("x", rig.pipeline.run(dict(rig.spec, run_key="run-other"))))
            t.start(); started.append(t)
            time.sleep(0.2)                                                  # the other run is now waiting at the single-flight lock, not refused
    rig.spec["run_key"] = "run-A"
    rig.analyst.on_run = during
    out = rig.run()
    started[0].join(30)
    assert out["state"] == "released" and results["x"]["state"] == "released" and results["x"]["run_id"] != out["run_id"]


# ---- F6: the planted-bug step never blocks a release -------------------------------------------------------------------

def test_a_failing_planted_report_is_recorded_and_the_release_goes_ahead(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, planted=[{"id": "p", "rule": "c2f", "file": "temperature.py", "old": "+ 32", "new": "+ 31"}])
    def boom(*a, **k):
        raise UnicodeDecodeError("utf-8", b"\xe9", 0, 1, "bad")
    monkeypatch.setattr(examiner, "planted_report", boom)
    out = rig.run()
    assert out["state"] == "released"
    assert "skipped" in json.load(open(out["evidence_path"]))["planted"]


def test_one_bad_mutant_is_invalid_and_the_others_are_still_reported(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, planted=[{"id": "ok", "rule": "c2f", "file": "temperature.py", "old": "+ 32", "new": "+ 31"}, {"id": "dir", "rule": "c2f", "file": "docs", "old": "a", "new": "b"}])
    out = rig.run()
    rep = {r["id"]: r["status"] for r in json.load(open(out["evidence_path"]))["planted"]}
    assert out["state"] == "released" and rep == {"ok": "caught", "dir": "invalid"}


# ---- F8: the examiner's own words never reach kv, evidence or the outcome ------------------------------------------------

def test_the_examiners_error_text_is_replaced_by_a_reason_code(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    def leaky(n, wd, stop):
        raise AgentError("claude reported an error: I wrote a case expecting 98.186 for 36.77")
    rig.checker.on_run = leaky
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "agent_error" and out["detail"] == ""
    blob = json.dumps(out) + open(out["evidence_path"]).read() + json.dumps([r["v"] for r in rig.store.query("select v from kv")])
    assert "98.186" not in blob


# ---- F9: controls fail closed, time is persisted, runs are serialised -------------------------------------------------------

def test_an_unreadable_control_directory_is_a_stop_not_no_stop(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    os.makedirs(rig.cfg.control_dir)
    os.chmod(rig.cfg.control_dir, 0)
    try:
        out = rig.run()
    finally:
        os.chmod(rig.cfg.control_dir, 0o700)
    assert out["state"] == "stopped" and out["reason"] == "kill_switch"


def test_elapsed_time_is_stored_after_every_agent_invocation(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    def slow(n, wd, stop):
        rig.now[0] += 40
    rig.analyst.on_run = slow
    seen = {}
    def probe(n, wd, stop):
        rows = rig.store.query("select k, v from kv where k like '%spent_s'")
        seen["spent"] = max([json.loads(r["v"]) for r in rows] or [0])
    rig.planner.on_run = probe
    rig.run()
    assert seen["spent"] >= 40                                                              # stored when the analyst finished, before the next stage began


def test_pipeline_runs_are_serialised_within_a_process(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    live, peak = [0], [0]
    lock = threading.Lock()
    def watch(n, wd, stop):
        with lock:
            live[0] += 1; peak[0] = max(peak[0], live[0])
        time.sleep(0.05)
        with lock:
            live[0] -= 1
    rig.analyst.on_run = watch
    outs = []
    def go(k):
        outs.append(rig.pipeline.run(dict(rig.spec, order_id=f"order-{k}", run_key=f"r{k}")))
    ts = [threading.Thread(target=go, args=(k,)) for k in (1, 2)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert peak[0] == 1 and {o["state"] for o in outs} == {"released"}


# ---- F10: the ledger adds up ---------------------------------------------------------------------------------------------

def test_the_initial_commit_has_a_ledger_entry_with_its_commit(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    out = rig.run()
    pre = next(l for l in rig.ledger(out["run_id"]) if l.get("stage") == "preflight")
    assert pre["commit"] and len(pre["commit"]) == 40
    assert rig.gh.remote_log(next(r for r in rig.gh.repos if not r.endswith("vdh-checks"))).count(pre["commit"]) == 1


def test_each_implement_round_is_in_the_ledger_before_the_stage_ends(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, builder_files={"temperature.py": GOOD, "test_temperature.py": "def test_x():\n    assert False\n"})
    calls = []
    real = __import__("harness.isolation", fromlist=["x"]).visible_tests
    def second_round_dies(ws, timeout=120):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(ws, timeout)
    monkeypatch.setattr("harness.pipeline.iso.visible_tests", second_round_dies)
    with pytest.raises(KeyboardInterrupt):
        rig.run()
    run_id = next(f[:-6] for f in os.listdir(rig.cfg.ledger_dir) if f.endswith(".jsonl"))
    lines = [l for l in rig.ledger(run_id) if l.get("stage") == "implement"]
    assert [l["outcome"] for l in lines] == ["tests_failed"]                                # round 1 was written when it ended, not after the stage


def test_a_partial_last_ledger_line_does_not_swallow_the_next_record(tmp_path):
    led = Ledger(str(tmp_path), "run-x")
    open(led.path, "w").write('{"stage": "a", "attempt": 1, "outcome": "ok"}\n{"stage": "b", "att')
    led.stage({"stage": "c", "attempt": 1, "outcome": "ok"})
    assert [l["stage"] for l in led.lines()] == ["a", "c"]


def test_claude_code_tokens_come_from_the_result_and_are_none_when_absent():
    assert _tokens({"usage": {"input_tokens": 7, "output_tokens": 3}}) == {"input": 7, "output": 3}
    assert _tokens({"modelUsage": {"m": {"inputTokens": 5, "outputTokens": 2}, "n": {"inputTokens": 1, "outputTokens": 1}}}) == {"input": 6, "output": 3}
    assert _tokens({"usage": {"input_tokens": 0, "output_tokens": 0}, "modelUsage": {}}) is None


# ---- F11: the push path ---------------------------------------------------------------------------------------------------

def test_every_push_checks_the_bot_identity_first_whatever_the_remote(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    out = rig.run()
    assert out["state"] == "released"
    d = tmp_path / "pushdir"; d.mkdir(); (d / "f").write_text("x")
    gitops.commit_all(str(d), "m", "B", "b@x.invalid")
    full = next(r for r in rig.gh.repos if not r.endswith("vdh-checks"))
    before = sum(1 for c in rig.gh.calls if c == ("GET", "/user"))
    rig.pipeline.gh.push(str(d), rig.gh.repos[full]["clone_url"], branch="side")
    assert sum(1 for c in rig.gh.calls if c == ("GET", "/user")) == before + 1
    rig.gh.login = "someone-else"
    with pytest.raises(gitops.GitError):
        rig.pipeline.gh.push(str(d), rig.gh.repos[full]["clone_url"], branch="side2")


def test_an_unverified_initial_push_fails_the_preflight(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    orig = rig.pipeline.gh.push
    rig.pipeline.gh.push = lambda d, url, branch="main": {**orig(d, url, branch), "verified": False}
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "preflight_failed" and not rig.analyst.prompts


# ---- F7: the child environment is an allowlist ---------------------------------------------------------------------------------

def test_the_agent_child_gets_an_allowlisted_environment_and_isolated_settings(monkeypatch):
    for k, v in {"HARNESS_GITHUB_TOKEN": "t", "AWS_SECRET_ACCESS_KEY": "a", "GEMINI_API_KEY": "g", "CLAUDE_CODE_MESSAGING_TOKEN": "m", "OPENAI_API_KEY": "o", "PATH": "/bin", "HOME": "/h",
                 "ANTHROPIC_API_KEY": "own", "LC_ALL": "C"}.items():
        monkeypatch.setenv(k, v)
    a = ClaudeCode("haiku", binary="/bin/claude")
    env = a.child_env()
    assert {"PATH", "HOME", "ANTHROPIC_API_KEY", "LC_ALL"} <= set(env)
    assert not ({"HARNESS_GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "GEMINI_API_KEY", "CLAUDE_CODE_MESSAGING_TOKEN", "OPENAI_API_KEY"} & set(env))
    argv = a.argv("x")
    assert argv[argv.index("--setting-sources") + 1] == "project" and "--strict-mcp-config" in argv and "--fallback-model" not in argv


def test_a_planted_bug_run_leaves_no_examiner_scratch_directory_behind(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, planted=[{"id": "p", "rule": "c2f", "file": "temperature.py", "old": "+ 32", "new": "+ 31"}])
    out = rig.run()
    assert out["state"] == "released"
    scratch = os.path.join(str(tmp_path / "work"), "harness", "scratch")
    assert [n for n in os.listdir(scratch)] == []                      # neither the checks scratch nor an empty directory from the planted-bug report remains


def test_the_frozen_snapshot_is_checked_against_its_digest_before_the_verdict(tmp_path, monkeypatch):
    """A mutation that dropped this check left every test green (found by the second adversarial review)."""
    rig = Rig(tmp_path, monkeypatch)
    orig = rig.pipeline._checks
    def tamper(run, *a):
        orig(run, *a)
        open(os.path.join(rig.pipeline._snapshot_dir(run), "temperature.py"), "a").write("\n# added after the freeze\n")
    rig.pipeline._checks = tamper
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "verdict_failed" and "no longer matches" in out["detail"]
