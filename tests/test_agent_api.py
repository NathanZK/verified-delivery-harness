import json

import pytest

from harness import agent_api
from harness.agent import make_agent
from harness.agentbase import AgentError


class R:
    def __init__(self, code, data):
        self.status_code, self._d, self.text = code, data, json.dumps(data)

    def json(self):
        return self._d


def groq(files, model="openai/gpt-oss-120b", finish="stop"):
    return R(200, {"model": model, "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                   "choices": [{"finish_reason": finish, "message": {"content": json.dumps({"files": files})}}]})


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    agent_api._calls["n"] = 0
    monkeypatch.setenv("GROQ_API_KEY", "k-test")


def test_one_call_writes_the_answered_files_and_reports_the_providers_model(tmp_path):
    (tmp_path / "TASK.md").write_text("write a.py")
    sent = []
    a = make_agent("api", "groq:openai/gpt-oss-120b")
    a._post = lambda url, **kw: sent.append(kw) or groq({"a.py": "x = 1\n", "docs/n.md": "n"})
    rec = a.run("do it", str(tmp_path))
    assert (tmp_path / "a.py").read_text() == "x = 1\n" and (tmp_path / "docs" / "n.md").exists()
    assert rec["models_used"] == ["openai/gpt-oss-120b"] and rec["identity_source"] == "execution_record" and rec["finished"] and rec["model_calls"] == 1
    assert "write a.py" in sent[0]["json"]["messages"][1]["content"] and sent[0]["headers"]["Authorization"] == "Bearer k-test"
    assert sent[0]["json"]["max_tokens"] == 16000


@pytest.mark.parametrize("bad", ["../escape.py", "/etc/x", ".git/config", "sub/../../x"])
def test_a_path_outside_the_directory_writes_nothing(tmp_path, bad):
    a = make_agent("api", "groq:m")
    a._post = lambda url, **kw: groq({"ok.py": "1", bad: "2"})
    with pytest.raises(AgentError):
        a.run("t", str(tmp_path))
    assert not (tmp_path / "ok.py").exists()


def test_failures_are_not_retried_and_the_call_cap_is_enforced(tmp_path, monkeypatch):
    calls = []
    a = make_agent("api", "groq:m")
    a._post = lambda url, **kw: calls.append(1) or R(400, {"error": {"message": "bad request"}})
    with pytest.raises(AgentError):
        a.run("t", str(tmp_path))
    assert len(calls) == 1
    monkeypatch.setenv("API_AGENT_MAX_CALLS", "1")
    fake_clock(a)
    a._post = lambda url, **kw: calls.append(1) or groq({"a": "1"})
    with pytest.raises(AgentError, match="MAX_CALLS"):
        a.run("t", str(tmp_path))
    assert len(calls) == 1


def test_a_truncated_or_non_json_answer_is_refused(tmp_path):
    a = make_agent("api", "groq:m")
    a._post = lambda url, **kw: groq({"a": "1"}, finish="length")
    with pytest.raises(AgentError):
        a.run("t", str(tmp_path))
    a._post = lambda url, **kw: R(200, {"model": "m", "choices": [{"finish_reason": "stop", "message": {"content": "not json"}}]})
    with pytest.raises(AgentError):
        a.run("t", str(tmp_path))


def test_the_model_string_names_a_known_provider():
    with pytest.raises(AgentError):
        make_agent("api", "openai/gpt-4o")


def fake_clock(a, rand=0.5):
    t = {"now": 1000.0, "slept": []}
    a._clock = lambda: t["now"]
    a._sleep = lambda s: (t["slept"].append(s), t.__setitem__("now", t["now"] + s))
    a._rand = lambda: rand
    return t


def test_a_transient_failure_is_tried_once_more_and_a_configuration_error_never(tmp_path, monkeypatch):
    calls = []
    a = make_agent("api", "groq:m")
    fake_clock(a)
    answers = [R(503, {"error": {"message": "high demand"}}), groq({"a.py": "1"})]
    a._post = lambda url, **kw: calls.append(1) or answers.pop(0)
    assert a.run("t", str(tmp_path))["finished"] and len(calls) == 2
    calls.clear()
    a._post = lambda url, **kw: calls.append(1) or R(503, {"error": {"message": "down"}})
    with pytest.raises(AgentError, match="unavailable"):
        a.run("t", str(tmp_path))
    assert len(calls) == 2                                                  # one retry, not more
    calls.clear()
    a._post = lambda url, **kw: calls.append(1) or R(401, {"error": {"message": "bad key"}})
    with pytest.raises(AgentError, match="auth"):
        a.run("t", str(tmp_path))
    assert len(calls) == 1
    monkeypatch.setenv("API_AGENT_RETRIES", "0")
    calls.clear()
    a = make_agent("api", "groq:m")
    fake_clock(a)
    a._post = lambda url, **kw: calls.append(1) or R(503, {"error": {"message": "down"}})
    with pytest.raises(AgentError):
        a.run("t", str(tmp_path))
    assert len(calls) == 1


def test_retry_waits_grow_exponentially_with_bounded_jitter_and_a_stop_ends_the_wait(tmp_path, monkeypatch):
    from harness.backoff import backoff
    assert [backoff(n, 30, 120, lambda: 0.0) for n in range(4)] == [15.0, 30.0, 60.0, 60.0]       # half the delay at minimum jitter
    assert [backoff(n, 30, 120, lambda: 1.0) for n in range(4)] == [30.0, 60.0, 120.0, 120.0]     # the full, capped delay at maximum
    monkeypatch.setenv("API_AGENT_RETRIES", "2")
    calls = []
    a = make_agent("api", "groq:m")
    t = fake_clock(a, rand=1.0)
    a._post = lambda url, **kw: calls.append(t["now"]) or R(503, {"error": {"message": "down"}})
    with pytest.raises(AgentError, match=r"after 3 call"):
        a.run("t", str(tmp_path))
    assert [round(b - a_, 1) for a_, b in zip(calls, calls[1:])] == [30.0, 60.0]                    # 30 s, then 60 s
    calls.clear()
    a = make_agent("api", "groq:m")
    t = fake_clock(a)
    a._post = lambda url, **kw: calls.append(1) or R(503, {"error": {"message": "down"}})
    stop = lambda: "kill_switch" if len(t["slept"]) >= 3 else None                                # the kill switch is set during the wait
    with pytest.raises(AgentError, match="not retried: kill_switch"):
        a.run("t", str(tmp_path), stop=stop)
    assert calls == [1] and sum(t["slept"]) < 5                                                   # no second call; the wait ended at once


def test_gemini_is_asked_for_the_files_schema_and_a_list_answer_is_written(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "g-test")
    sent = []
    ans = {"files": [{"path": "a.py", "content": "x = 2\n"}]}
    a = make_agent("api", "gemini:gemini-x")
    a._post = lambda url, **kw: sent.append(kw) or R(200, {"modelVersion": "gemini-x-001", "usageMetadata": {"totalTokenCount": 9},
                                                          "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(ans)}]}}]})
    rec = a.run("t", str(tmp_path))
    assert (tmp_path / "a.py").read_text() == "x = 2\n" and rec["models_used"] == ["gemini-x-001"]
    assert sent[0]["json"]["generationConfig"]["thinkingConfig"]["thinkingBudget"] == 4096                 # thinking cannot eat the answer's room
    assert sent[0]["json"]["generationConfig"]["responseSchema"]["required"] == ["files"] and sent[0]["headers"]["x-goog-api-key"] == "g-test"


def test_openrouter_names_only_its_model_and_reports_the_model_that_answered(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test")
    sent = []
    fenced = "```json\n" + json.dumps({"files": [{"path": "a.py", "content": "y = 3\n"}]}) + "\n```"
    a = make_agent("api", "openrouter:z-ai/glm-5.3:free")
    a._post = lambda url, **kw: sent.append((url, kw)) or R(200, {"model": "z-ai/glm-5.3:free", "usage": {"total_tokens": 7},
                                                                 "choices": [{"finish_reason": "stop", "message": {"content": fenced}}]})
    rec = a.run("t", str(tmp_path))
    url, kw = sent[0]
    assert url.startswith("https://openrouter.ai/") and kw["headers"]["Authorization"] == "Bearer or-test"
    assert kw["json"]["model"] == "z-ai/glm-5.3:free" and kw["json"]["provider"] == {"allow_fallbacks": False, "require_parameters": True}
    assert kw["json"]["response_format"] == {"type": "json_object"}
    assert kw["json"]["reasoning"] == {"max_tokens": 4096}                                       # reasoning cannot eat the answer's room
    assert (tmp_path / "a.py").read_text() == "y = 3\n" and rec["models_used"] == ["z-ai/glm-5.3:free"]


def test_a_missing_key_is_reported_by_name_and_nothing_is_sent(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    a = make_agent("api", "openrouter:m:free")
    a._post = lambda url, **kw: pytest.fail("no request without a key")
    with pytest.raises(AgentError, match="OPENROUTER_API_KEY"):
        a.run("t", str(tmp_path))


def test_a_reply_with_no_content_is_an_unusable_answer_not_a_crash(tmp_path):
    empty = R(200, {"model": "openai/gpt-oss-120b", "choices": [{"finish_reason": "stop", "message": {"content": None}}]})
    agent = agent_api.ApiAgent("groq:openai/gpt-oss-120b", post=lambda *a, **k: empty, env={"GROQ_API_KEY": "k"})
    with pytest.raises(AgentError) as e:
        agent.run("task", str(tmp_path))
    assert e.value.code == "bad_answer"
