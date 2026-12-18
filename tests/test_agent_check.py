import json
import os
import subprocess

import pytest

from harness import agent_check, agentbase
from harness.agent import ADAPTERS, AgentError, make_agent
from harness.claude_code import ClaudeCode, parse_result

RESULT = {"type": "result", "is_error": False, "session_id": "s1", "num_turns": 2, "total_cost_usd": 0.001,
          "modelUsage": {"claude-haiku-4-5-20251001": {"inputTokens": 10}}}


class FakeProc:
    def __init__(self, out="", err="", rc=0, hang=False):
        self.out, self.err, self.returncode, self.hang, self.pid, self.killed = out, err, rc, hang, 99999999, False

    def communicate(self, timeout=None):
        if self.hang and not self.killed:
            raise subprocess.TimeoutExpired("claude", timeout)
        return self.out, self.err

    def kill(self):
        self.killed = True


def spawner_for(handler):
    calls = []
    def spawn(argv, cwd=None, env=None, **kw):
        calls.append({"argv": argv, "cwd": cwd, "env": env})
        return handler(argv, cwd)
    spawn.calls = calls
    return spawn


def good(argv, cwd):
    if "smoke.txt" in argv[-1]:
        open(os.path.join(cwd, "smoke.txt"), "w").write(agent_check.SMOKE_TEXT)
    return FakeProc(json.dumps(RESULT))


def cc(model="haiku", handler=good, **kw):
    s = spawner_for(handler)
    return ClaudeCode(model, effort="low", binary="/bin/claude", poll=0.01, spawner=s, **kw), s


def test_adapter_reads_the_model_from_the_result_not_from_the_request(tmp_path):
    a, s = cc()
    rec = a.run("hi", str(tmp_path))
    assert rec["models_used"] == ["claude-haiku-4-5-20251001"] and rec["requested_model"] == "haiku"
    assert rec["identity_source"] == "execution_record" and rec["finished"] and rec["harness"] == "claude-code"
    argv = s.calls[0]["argv"]
    assert "--effort" in argv and "low" in argv and "--fallback-model" not in argv and s.calls[0]["cwd"] == str(tmp_path)


def test_no_model_in_result_means_unverifiable(tmp_path):
    a, _ = cc(handler=lambda argv, cwd: FakeProc(json.dumps({"type": "result", "is_error": False})))
    rec = a.run("hi", str(tmp_path))
    assert rec["models_used"] == [] and rec["identity_source"] == "none"


def test_errors_are_errors(tmp_path):
    a, _ = cc(handler=lambda *x: FakeProc("", "boom", rc=1))
    with pytest.raises(AgentError, match="exited 1"):
        a.run("hi", str(tmp_path))
    a, _ = cc(handler=lambda *x: FakeProc(json.dumps({"is_error": True, "result": "model not found"})))
    with pytest.raises(AgentError, match="model not found"):
        a.run("hi", str(tmp_path))
    a, _ = cc(handler=lambda *x: FakeProc("not json"))
    with pytest.raises(AgentError):
        a.run("hi", str(tmp_path))
    with pytest.raises(AgentError, match="does not exist"):
        a.run("hi", str(tmp_path / "nope"))


def test_stop_kills_and_reports_stopped(tmp_path):
    a, _ = cc(handler=lambda *x: FakeProc(hang=True))
    rec = a.run("hi", str(tmp_path), stop=lambda: "kill_switch")
    assert rec["finished"] is False and rec["stopped"] == "kill_switch" and rec["models_used"] == []


def test_timeout_is_unfinished_not_success(tmp_path):
    a, _ = cc(handler=lambda *x: FakeProc(hang=True), timeout=0.05)
    rec = a.run("hi", str(tmp_path))
    assert rec["finished"] is False and rec.get("timed_out")


def test_child_env_holds_no_harness_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("HARNESS_GITHUB_TOKEN", "ghp_x")
    a, s = cc()
    a.run("hi", str(tmp_path))
    assert "HARNESS_GITHUB_TOKEN" not in s.calls[0]["env"]


def test_parse_result_accepts_event_lists():
    assert parse_result(json.dumps([{"type": "system"}, RESULT]))["session_id"] == "s1"


def test_registry_and_costly_guard(tmp_path):
    assert ADAPTERS["claude-code"] is ClaudeCode and isinstance(make_agent("claude-code", "haiku", effort="low"), ClaudeCode)
    for m in ("sonnet", "claude-opus-4-5", "Sonnet-4"):
        a, _ = cc(model=m)
        with pytest.raises(AgentError, match="costly_model_blocked"):
            a.run("hi", str(tmp_path))
    a, _ = cc(model="sonnet")
    os.environ["VDH_ALLOW_COSTLY"] = "1"
    try:
        assert a.run("hi", str(tmp_path))["finished"]
    finally:
        del os.environ["VDH_ALLOW_COSTLY"]


def test_conftest_forbids_a_real_agent_process():
    with pytest.raises(AssertionError, match="real coding agent"):
        agentbase.spawn(["true"])
    with pytest.raises(AssertionError, match="real coding agent"):
        ClaudeCode("haiku", binary="/bin/claude").run("x", ".")


def factory_for_fake(good_handler=good):
    def f(model):
        return lambda: ClaudeCode(model, effort="low", binary="/bin/claude", poll=0.01, spawner=spawner_for(
            good_handler if model != "vdh-no-such-model" else (lambda *x: FakeProc("", "unknown model", rc=1))))
    return f


def test_smoke_passes_all_five_and_saves_the_record(tmp_path, capsys):
    rc = agent_check.main(["smoke", "--agent", "claude-code", "--model", "haiku", "--effort", "low", "--out", str(tmp_path)], factory_for=factory_for_fake())
    rec = json.load(open(next(tmp_path.glob("*.json"))))
    assert rc == 0 and rec["ok"] and rec["checks"] == {"access": True, "noninteractive": True, "write": True, "identity": True, "failure": True}
    assert rec["actual_models"] == ["claude-haiku-4-5-20251001"]


def test_smoke_reports_each_failure(tmp_path):
    def no_write(argv, cwd):
        return FakeProc(json.dumps({"type": "result", "is_error": False}))      # wrote nothing, no model id
    rc = agent_check.main(["smoke", "--agent", "claude-code", "--model", "haiku", "--out", str(tmp_path)], factory_for=factory_for_fake(no_write))
    rec = json.load(open(next(tmp_path.glob("*.json"))))
    assert rc == 1 and rec["checks"]["write"] is False and rec["checks"]["identity"] is False and rec["checks"]["failure"] is True


def test_a_bad_model_that_succeeds_fails_the_failure_check(tmp_path):
    f = lambda model: (lambda: ClaudeCode(model, binary="/bin/claude", poll=0.01, spawner=spawner_for(good)))
    rc = agent_check.main(["smoke", "--agent", "claude-code", "--model", "haiku", "--out", str(tmp_path)], factory_for=f)
    rec = json.load(open(next(tmp_path.glob("*.json"))))
    assert rc == 1 and rec["checks"]["failure"] is False


def test_costly_and_opus_are_refused_by_the_checker(tmp_path, monkeypatch, capsys):
    assert agent_check.main(["smoke", "--agent", "claude-code", "--model", "sonnet", "--out", str(tmp_path)], factory_for=factory_for_fake()) == 2
    assert agent_check.main(["ping", "--agent", "claude-code", "--model", "claude-opus-4-5", "--out", str(tmp_path)], factory_for=factory_for_fake()) == 2
    monkeypatch.setenv("VDH_ALLOW_COSTLY", "1")
    assert agent_check.main(["smoke", "--agent", "claude-code", "--model", "claude-opus-4-5", "--out", str(tmp_path)], factory_for=factory_for_fake()) == 2   # never
    assert agent_check.main(["smoke", "--agent", "claude-code", "--model", "sonnet", "--effort", "low", "--out", str(tmp_path)], factory_for=factory_for_fake()) == 0
    assert agent_check.main(["smoke", "--agent", "claude-code", "--model", "sonnet", "--effort", "low", "--out", str(tmp_path)], factory_for=factory_for_fake()) == 2   # once
    assert "already exists" in capsys.readouterr().out
    assert agent_check.main(["smoke", "--agent", "claude-code", "--model", "sonnet", "--effort", "low", "--force", "--out", str(tmp_path)], factory_for=factory_for_fake()) == 0


def test_ping_prints_requested_and_actual(tmp_path):
    r = agent_check.ping(lambda: ClaudeCode("haiku", binary="/bin/claude", poll=0.01, spawner=spawner_for(good)))
    assert r["ok"] and r["actual_models"] == ["claude-haiku-4-5-20251001"] and r["requested_model"] == "haiku"


def test_not_logged_in_is_a_clear_error_and_session_identity_is_not_inherited(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_MESSAGING_TOKEN", "t")
    a, s = cc(handler=lambda *x: FakeProc(json.dumps({"is_error": True, "api_error": "no_credential", "result": "Not logged in"}), rc=1))
    with pytest.raises(AgentError, match="no_credential.*Not logged in"):
        a.run("hi", str(tmp_path))
    assert not any(k.startswith("CLAUDE_CODE_") for k in s.calls[0]["env"])


def test_nothing_is_reported_as_verified_when_the_agent_is_not_logged_in(tmp_path):
    notlogged = lambda argv, cwd: FakeProc(json.dumps({"is_error": True, "api_error": "no_credential", "result": "Not logged in"}), rc=1)
    rc = agent_check.main(["smoke", "--agent", "claude-code", "--model", "haiku", "--out", str(tmp_path)], factory_for=factory_for_fake(notlogged))
    rec = json.load(open(next(tmp_path.glob("*.json"))))
    assert rc == 1 and not any(rec["checks"].values())                            # no check passes by default: failure needs the valid call to have worked


def test_a_harness_secret_in_the_child_environment_fails_the_access_check(tmp_path, monkeypatch):
    def leaky(model):
        def make():
            a = ClaudeCode(model, effort="low", binary="/bin/claude", poll=0.01, spawner=spawner_for(good))
            a.child_env = lambda: {"PATH": "/bin", "HARNESS_GITHUB_TOKEN": "x"}
            return a
        return make
    agent_check.main(["smoke", "--agent", "claude-code", "--model", "haiku", "--out", str(tmp_path)], factory_for=leaky)
    assert json.load(open(next(tmp_path.glob("*.json"))))["checks"]["access"] is False


def test_bridge_capability_check_reports_each_thing_the_bridge_relies_on(tmp_path):
    from harness.bridge import BridgeAgent, BridgeConfig
    from harness import bridge_spool as bs
    from tests.bridge_support import FakeApp, FakeOrchestrator
    t = [1_800_000_000.0]
    app = FakeApp(tmp_path, lambda: t[0])
    cfg = BridgeConfig(spool=str(tmp_path / "spool"), projects_dir=app.projects, sessions_dir=app.sessions, settle_s=1, poll_s=1)
    spool = bs.Spool(cfg.spool, clock=lambda: t[0])
    def behaviour(order, sid):
        open(os.path.join(order["cwd"], "smoke.txt"), "w").write(agent_check.SMOKE_TEXT)
        app.finish(sid, marker_dir=order["cwd"])
    orch = FakeOrchestrator(spool, app, "builder", "local_o", behaviour)
    def sleep(s):
        t[0] += s; orch.step()
    agent = BridgeAgent("haiku", config=cfg, clock=lambda: t[0], sleep=sleep, verifier=lambda *a: [])
    res = agent_check.bridge(agent, agent_check._bridge_ctx_factory(lambda: t[0]))
    assert res["ok"] and all(res["checks"].values()) and res["actual_models"] == ["claude-haiku-5-5"] and res["checks"]["tokens_present"]
    lost = BridgeAgent("haiku", config=BridgeConfig(spool=str(tmp_path / "s2"), projects_dir=app.projects, sessions_dir=app.sessions, start_grace_s=5, poll_s=1), clock=lambda: t[0],
                       sleep=lambda s: t.__setitem__(0, t[0] + s), verifier=lambda *a: [])
    res2 = agent_check.bridge(lost, agent_check._bridge_ctx_factory(lambda: t[0]))
    assert res2["ok"] is False and "orchestrator_lost" in res2["error"] and not any(res2["checks"].values())      # no orchestrator running: nothing is reported as verified


@pytest.mark.parametrize("effort", [None, "low"])
def test_prompt_is_last_after_double_dash_and_no_flag_follows(effort):
    argv = ClaudeCode("haiku", effort=effort, binary="/bin/claude").argv("do it")
    assert argv[-2:] == ["--", "do it"] and argv.count("--") == 1
    assert ("--effort" in argv) == bool(effort)


def test_tools_are_both_available_and_pre_approved_and_exclude_bash():
    argv = ClaudeCode("haiku", binary="/bin/claude").argv("p")
    avail, allowed = argv[argv.index("--tools") + 1], argv[argv.index("--allowed-tools") + 1]
    assert avail == allowed == "Read,Edit,Write,Glob,Grep" and "Bash" not in avail.split(",")
    custom = ClaudeCode("haiku", binary="/bin/claude", tools="Read,Grep").argv("p")
    assert custom[custom.index("--tools") + 1] == custom[custom.index("--allowed-tools") + 1] == "Read,Grep"


def test_run_spawns_with_the_restricted_tools_and_the_prompt_last():
    s = spawner_for(good)
    ClaudeCode("haiku", binary="/bin/claude", poll=0.01, spawner=s).run("hello", ".")
    argv = s.calls[0]["argv"]
    assert argv[-2] == "--" and argv[-1].startswith("hello") and argv[argv.index("--tools") + 1] == "Read,Edit,Write,Glob,Grep"


def test_project_config_is_removed_before_the_spawn(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "settings.json").write_text('{"hooks": {}}')
    (tmp_path / ".mcp.json").write_text("{}")
    seen = {}
    def handler(argv, cwd):
        seen["left"] = sorted(os.listdir(cwd))
        return FakeProc(json.dumps(RESULT))
    a, _ = cc(handler=handler)
    r = a.run("x", str(tmp_path))
    assert seen["left"] == [] and sorted(r["removed_project_config"]) == [".claude", ".mcp.json"]


def test_a_symlinked_dot_claude_is_refused_not_followed(tmp_path):
    target = tmp_path / "elsewhere"
    target.mkdir()
    (target / "keep").write_text("1")
    work = tmp_path / "w"
    work.mkdir()
    os.symlink(target, work / ".claude")
    a, s = cc()
    with pytest.raises(AgentError, match="symlink"):
        a.run("x", str(work))
    assert (target / "keep").exists() and not s.calls
