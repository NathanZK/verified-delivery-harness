"""T7: discovery's model through the coding agent (issue #22). The process is a fake; no real agent runs and no key is read."""
import json
import os
import subprocess

import pytest

from harness import agent_model
from harness.agent_model import AgentModel
from harness.config import Config
from harness.discovery import Discovery
from harness.model import ModelError
from tests.test_agent_check import FakeProc, spawner_for
from tests.test_discovery_adaptive import DEnv, PEOPLE, two_question_model


def ok(text='{"updates": [], "next": {"action": "stop", "reason": "done"}}', usage=None, **kw):
    return json.dumps({"type": "result", "is_error": False, "result": text, **({"modelUsage": usage} if usage else {}), **kw})


def model(handler, **kw):
    s = spawner_for(lambda argv, cwd: handler(argv, cwd))
    return AgentModel("haiku", binary="/bin/claude", poll=0.01, spawner=s, **kw), s


def test_it_returns_the_agents_text_and_records_the_model_that_actually_ran():
    m, s = model(lambda a, c: FakeProc(ok("hello", {"claude-haiku-4-5": {"inputTokens": 3}})))
    assert m.generate("SYS", '{"a": 1}') == "hello"
    assert m.last == {"provider": "claude-code", "model": "claude-haiku-4-5", "identity_source": "execution_record"}
    text = s.calls[0]["argv"][-1]
    assert "SYS" in text and '{"a": 1}' in text and "JSON object only" in text
    m2, _ = model(lambda a, c: FakeProc(ok("x")))
    m2.generate("s", "p")
    assert m2.last["model"] == "haiku (unverified)" and m2.last["identity_source"] == "none"          # a request is not an identity


def test_it_runs_with_no_tools_in_an_empty_scratch_directory_and_no_harness_secret(monkeypatch):
    for k in ("GEMINI_API_KEY", "HARNESS_GITHUB_TOKEN", "SIMHOURS_RELAY_KEY", "HARNESS_SIGNING_SECRET", "GROQ_API_KEY"):
        monkeypatch.setenv(k, "SENTINEL-" + k)
    seen = {}

    def handler(argv, cwd):
        seen["files"], seen["cwd"] = os.listdir(cwd), cwd
        return FakeProc(ok("x"))
    m, s = model(handler)
    m.generate("s", "p")
    argv, env = s.calls[0]["argv"], s.calls[0]["env"]
    assert argv[argv.index("--tools") + 1] == "" and argv[-2] == "--" and "SYS" not in " ".join(argv[:-1]) and "--allowed-tools" not in argv and "acceptEdits" not in argv and "--strict-mcp-config" in argv
    assert seen["files"] == [] and not os.path.exists(seen["cwd"])                                    # empty while it ran, removed afterwards
    assert not any("SENTINEL" in v for v in env.values()) and "GEMINI_API_KEY" not in env and "HARNESS_GITHUB_TOKEN" not in env


@pytest.mark.parametrize("proc,kind", [
    (lambda: FakeProc(ok("Please log in first", is_error=True)), "auth"),
    (lambda: FakeProc("", "Invalid API key", rc=1), "auth"),
    (lambda: FakeProc(ok("usage limit reached", is_error=True)), "quota"),
    (lambda: FakeProc("", "boom", rc=2), "unavailable"),
    (lambda: FakeProc("not json at all"), "invalid"),
    (lambda: FakeProc(ok("   ")), "invalid"),
    (lambda: FakeProc(json.dumps({"type": "result", "is_error": False})), "invalid"),
])
def test_cli_failures_map_to_the_model_error_kinds_discovery_already_understands(proc, kind):
    m, _ = model(lambda a, c: proc())
    with pytest.raises(ModelError) as e:
        m.generate("s", "p")
    assert e.value.kind == kind


def test_a_hung_agent_is_killed_and_reported_as_a_timeout(monkeypatch):
    killed = []
    monkeypatch.setattr(agent_model.ClaudeCode, "_kill", staticmethod(lambda p: (killed.append(p), setattr(p, "killed", True))))
    m, _ = model(lambda a, c: FakeProc(hang=True), timeout=0.05)
    with pytest.raises(ModelError) as e:
        m.generate("s", "p")
    assert e.value.kind == "timeout" and killed


def test_a_process_that_cannot_start_and_a_costly_model_are_refused_as_model_errors():
    def boom(*a, **k):
        raise OSError("no such file")
    with pytest.raises(ModelError) as e:
        AgentModel("haiku", binary="/bin/claude", spawner=boom).generate("s", "p")
    assert e.value.kind == "unavailable"
    with pytest.raises(ModelError) as e:
        AgentModel("claude-sonnet-5", binary="/bin/claude", spawner=boom).generate("s", "p")
    assert e.value.kind == "invalid" and "VDH_ALLOW_COSTLY" in str(e.value)                            # refused before anything starts


def test_discovery_runs_on_it_and_the_providers_name_the_verified_model():
    m, _ = model(lambda a, c: FakeProc(ok(usage={"claude-haiku-4-5": {}})))
    res = Discovery(m, lambda *a: "x", "A brief.", PEOPLE, max_questions=2, sleep=lambda s: None, coverage_required=False).run()
    assert res["status"] in ("complete", "partial") and res["providers"]["used"] == {"claude-code/claude-haiku-4-5": 1}


def test_config_defaults_to_the_agent_source_and_refuses_an_unknown_one(monkeypatch):
    for k in ("DISCOVERY_MODEL_SOURCE", "DISCOVERY_AGENT_MODEL"):
        monkeypatch.delenv(k, raising=False)
    assert Config.from_env().discovery_model_source == "agent" and Config.from_env().discovery_agent_model == ""
    monkeypatch.setenv("DISCOVERY_MODEL_SOURCE", " API "); monkeypatch.setenv("DISCOVERY_AGENT_MODEL", " haiku ")
    c = Config.from_env()
    assert c.discovery_model_source == "api" and c.discovery_agent_model == "haiku"
    monkeypatch.setenv("DISCOVERY_MODEL_SOURCE", "openai")
    with pytest.raises(ValueError):
        Config.from_env()


def test_core_picks_the_source_once_per_order_and_names_what_is_missing(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    env = DEnv(tmp_path, None)
    env.order("o1", "run1"); env.wait("o1", "live")
    d = env.store.diags("discovery.result")[0]
    assert d["status"] == "degraded" and "after skipped: no model configured (DISCOVERY_AGENT_MODEL)" in d["reason"]
    assert env.store.kv_get("discovery:run1:o1:source") == "agent" and env.store.kv_get("discovery:run1:o1")["done"]["providers"]["source"] == "agent"
    (tmp_path / "b").mkdir()
    env2 = DEnv(tmp_path / "b", None, discovery_agent_model="haiku")
    env2.store.kv_set("discovery:run1:o1:source", "api")                                                 # an earlier attempt chose the API; config now says agent
    env2.order("o1", "run1"); env2.wait("o1", "live")
    assert "no model configured (GEMINI_API_KEY)" in env2.store.diags("discovery.result")[0]["reason"]


def test_core_builds_the_agent_model_from_the_configured_model_id(tmp_path, monkeypatch):
    made = []

    class Fake:
        def __init__(self, model):
            made.append(model)
            self.inner = two_question_model()

        def generate(self, system, prompt):
            return self.inner.generate(system, prompt)
    monkeypatch.setattr("harness.core.AgentModel", Fake)
    env = DEnv(tmp_path, None, discovery_agent_model="haiku")
    env.fw.people = [{"id": "tomas", "name": "T"}]
    env.order("o1", "run1", request_text="Build a desk."); env.wait("o1", "live")
    assert made == ["haiku"] and env.store.diags("discovery.result")[0]["status"] == "complete"


def test_a_gemini_key_alone_does_not_select_the_api_provider_and_nothing_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "key-that-must-not-be-used"); monkeypatch.delenv("DISCOVERY_MODEL_SOURCE", raising=False); monkeypatch.delenv("DISCOVERY_AGENT_MODEL", raising=False)
    assert Config.from_env().discovery_model_source == "agent"
    called = []
    monkeypatch.setattr("harness.core.model_from_env", lambda *a, **k: called.append(1))
    env = DEnv(tmp_path, None)
    env.order("o1", "run1"); env.wait("o1", "live")
    assert not called and "no model configured (DISCOVERY_AGENT_MODEL)" in env.store.diags("discovery.result")[0]["reason"]
    (tmp_path / "b").mkdir()
    monkeypatch.setattr("harness.core.model_from_env", lambda *a, **k: called.append(1))
    env2 = DEnv(tmp_path / "b", None, discovery_model_source="api")                                     # only an explicit `api` reaches the provider
    env2.order("o1", "run1"); env2.wait("o1", "live")
    assert called == [1]


def test_hydrogen_xhigh_is_refused_by_default_and_only_the_owner_can_allow_it():
    from harness.agentbase import AgentError, refuse_costly
    with pytest.raises(AgentError, match="costly_model_blocked"):
        refuse_costly("gemini-4-hydrogen-tiered-xhigh", env={})
    refuse_costly("gemini-4-hydrogen-tiered-xhigh", env={"VDH_ALLOW_COSTLY": "1"})
    refuse_costly("gemini-4-hydrogen-low", env={})                                      # the cheap tier stays usable
