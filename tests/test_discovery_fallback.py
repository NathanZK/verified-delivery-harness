"""Groq as the fallback for discovery's model. No network: both providers are fakes behind their injectable `post`."""
import json

import httpx
import pytest

from harness.discovery import Discovery, render
from harness.model import FallbackModel, GeminiModel, GroqModel, ModelError, model_from_env
from tests.test_discovery_adaptive import DEnv, PEOPLE
from tests.fakes import FakeWorld

GKEY, QKEY = "AIzaFAKEgeminiKEY1234", "gsk_FAKEgroqKEY5678"
BRIEF = "Build an app that refunds what each ticket asks for."
REPLY = json.dumps({"updates": [{"id": "c1", "kind": "confirmed", "text": "The app refunds what each ticket asks for",
                                 "sources": [{"ref": "brief", "quote": "refunds what each ticket asks for"}]}],
                    "next": {"action": "stop", "reason": "the brief settles it"}})


def gemini_ok(text=REPLY):
    return {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": text}]}}]}


def groq_ok(text=REPLY, finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": text}}]}


class Net:
    """Scripted httpx.post: answers per URL host in order; the last answer repeats. Records every call's url and headers."""
    def __init__(self, gemini=(), groq=()):
        self.script = {"generativelanguage": list(gemini), "groq": list(groq)}
        self.calls = []

    def __call__(self, url, json=None, headers=None, timeout=None):
        host = "groq" if "groq" in url else "generativelanguage"
        self.calls.append((host, url, dict(headers or {}), json))
        seq = self.script[host]
        a = seq.pop(0) if len(seq) > 1 else seq[0]
        if isinstance(a, BaseException):
            raise a
        status, body = a
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))

    def hosts(self):
        return [c[0] for c in self.calls]


def chain(net):
    return FallbackModel(GeminiModel(GKEY, post=net), GroqModel(QKEY, post=net))


def discover(model, **kw):
    d = Discovery(model, lambda p, q: "x", BRIEF, PEOPLE, sleep=lambda s: None, coverage_required=False, **kw)
    return d.run()


def used(res):
    return res["providers"]["used"]


def test_gemini_success_never_calls_groq_and_the_evidence_names_gemini():
    net = Net(gemini=[(200, gemini_ok())], groq=[(500, {})])
    res = discover(chain(net))
    assert net.hosts() == ["generativelanguage"] and res["status"] == "complete"
    assert used(res) == {"gemini/gemini-3.5-flash-lite": 1} and res["providers"]["fallbacks"] == []


@pytest.mark.parametrize("failure", [(503, {"error": {"status": "UNAVAILABLE", "message": "high demand"}}), (429, {"error": {"status": "RESOURCE_EXHAUSTED", "message": "quota"}}),
                                     httpx.ReadTimeout("slow"), httpx.ConnectError("down"), (504, {"error": {"message": "gateway"}})])
def test_a_transient_gemini_failure_is_answered_by_groq_with_the_same_discovery_process(failure):
    net = Net(gemini=[failure], groq=[(200, groq_ok())])
    res = discover(chain(net))
    assert net.hosts() == ["generativelanguage", "groq"] and res["status"] == "complete"
    assert [i["id"] for i in res["items"] if i["kind"] == "confirmed"] == ["c1"]         # the same evidence validation ran on Groq's answer
    assert used(res) == {"groq/openai/gpt-oss-120b": 1}
    fb = res["providers"]["fallbacks"][0]
    assert fb["from"] == "gemini" and fb["to"] == "groq/openai/gpt-oss-120b" and fb["reason"].startswith("gemini:")
    sent = net.calls[1]
    assert sent[1] == "https://api.groq.com/openai/v1/chat/completions" and sent[2] == {"Authorization": f"Bearer {QKEY}"}
    assert sent[3]["model"] == "openai/gpt-oss-120b" and [m["role"] for m in sent[3]["messages"]] == ["system", "user"]
    assert json.loads(sent[3]["messages"][1]["content"])["brief"] == BRIEF                 # the harness's own prompt, unchanged
    assert GKEY not in json.dumps(res) and QKEY not in json.dumps(res) and QKEY not in render(res)
    assert "Models used: groq/openai/gpt-oss-120b x1; fallback from gemini" in render(res)


def test_gemini_timeout_then_groq():
    net = Net(gemini=[httpx.ReadTimeout("slow")], groq=[(200, groq_ok())])
    assert used(discover(chain(net))) == {"groq/openai/gpt-oss-120b": 1}


def test_both_providers_failing_is_degraded_never_complete_and_bounded():
    net = Net(gemini=[(503, {"error": {"message": "high demand"}})], groq=[(503, {"error": {"message": "over capacity"}})])
    res = discover(chain(net), model_retries=2)
    assert res["status"] == "degraded" and res["stop_reason"] == "model_unavailable" and res["questions_used"] == 0
    assert net.hosts().count("generativelanguage") == 3 == net.hosts().count("groq")       # 1 try + 2 retries, each on both providers
    assert "gemini: unavailable" in res["detail"] and "groq: unavailable" in res["detail"] and GKEY not in res["detail"] and QKEY not in res["detail"]
    assert res["providers"]["used"] == {} and res["items"] == []


def test_the_deadline_still_bounds_the_fallback_retries():
    net = Net(gemini=[(503, {})], groq=[(503, {})])
    ticks = iter([0, 0, 0])                                               # start, loop check, attempt check; then 700 s have passed (deadline 600 s)
    res = discover(chain(net), clock=lambda: next(ticks, 700), model_retries=4)
    assert res["status"] == "degraded" and len(net.calls) == 2


def test_without_a_groq_key_the_behaviour_is_gemini_only():
    m = model_from_env({"GEMINI_API_KEY": GKEY})
    assert isinstance(m, GeminiModel) and not hasattr(m, "fallback")
    m = model_from_env({"GEMINI_API_KEY": GKEY, "GROQ_API_KEY": "  "})
    assert isinstance(m, GeminiModel)
    net = Net(gemini=[(503, {})], groq=[(200, groq_ok())])
    res = discover(GeminiModel(GKEY, post=net), model_retries=1)
    assert res["status"] == "degraded" and net.hosts() == ["generativelanguage"] * 2


def test_with_both_keys_gemini_stays_primary_and_the_models_are_the_configured_ones():
    m = model_from_env({"GEMINI_API_KEY": GKEY, "GROQ_API_KEY": QKEY, "GROQ_MODEL": "openai/other"})
    assert isinstance(m, FallbackModel) and isinstance(m.primary, GeminiModel) and m.primary.model == "gemini-3.5-flash-lite" and m.fallback.model == "openai/other"
    assert model_from_env({"GROQ_API_KEY": QKEY}) is None                 # Groq alone is not a configured discovery model


@pytest.mark.parametrize("status,kind", [(401, "auth"), (403, "auth"), (400, "invalid"), (404, "invalid")])
def test_a_configuration_error_from_gemini_is_surfaced_and_never_sent_to_groq(status, kind):
    net = Net(gemini=[(status, {"error": {"status": "X", "message": "bad"}})], groq=[(200, groq_ok())])
    res = discover(chain(net))
    assert net.hosts() == ["generativelanguage"] and res["status"] == "degraded" and res["stop_reason"] == f"model_{kind}"


def test_a_groq_configuration_error_after_a_gemini_outage_is_surfaced_not_retried():
    net = Net(gemini=[(503, {})], groq=[(401, {"error": {"type": "invalid_request_error", "message": f"Invalid API Key {QKEY}"}})])
    res = discover(chain(net))
    assert res["status"] == "degraded" and res["stop_reason"] == "model_auth" and net.hosts() == ["generativelanguage", "groq"]
    assert "groq: auth" in res["detail"] and "invalid_request_error" in res["detail"] and QKEY not in res["detail"]


@pytest.mark.parametrize("answer", [(200, {}), (200, {"choices": []}), (200, {"choices": [{"message": {"content": ""}}]}),
                                    (200, {"choices": [{"message": {"content": None}}]}), (200, groq_ok(finish="length")),
                                    (200, {"choices": [{"message": {}}]}), (200, {"choices": "x"})])
def test_a_malformed_or_incomplete_groq_answer_is_an_invalid_error_not_text(answer):
    with pytest.raises(ModelError) as e:
        GroqModel(QKEY, post=Net(groq=[answer])).generate("s", "p")
    assert e.value.kind == "invalid"


def test_groq_content_is_read_from_the_assistant_message_and_its_reasoning_is_not_part_of_it():
    body = {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": '{"a": 1}', "reasoning": "thinking about it"}}]}
    assert GroqModel(QKEY, post=Net(groq=[(200, body)])).generate("s", "p") == '{"a": 1}'


def test_no_groq_credential_is_in_the_source():
    import pathlib
    assert "gsk_" not in "".join(p.read_text() for p in pathlib.Path("harness").rglob("*.py"))


# ---- through the order lifecycle: the evidence files and diagnostics name the provider --------------------------------
class Scripted:
    """A fake provider pair at the model level, for the pipeline test (no HTTP)."""
    def __init__(self, replies, name):
        self.replies, self.name, self.last = list(replies), name, None

    def generate(self, system, prompt):
        r = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(r, ModelError):
            raise r
        self.last = {"provider": self.name, "model": f"{self.name}-model"}
        return r


def test_the_pipeline_records_which_provider_finished_discovery(tmp_path):
    prim = Scripted([ModelError("unavailable", "HTTP 503 high demand")], "gemini")
    env = DEnv(tmp_path, FallbackModel(prim, Scripted([REPLY], "groq")))
    env.fw.people = [{"id": "tomas", "name": "T"}]
    env.order("o1", "run1", request_text=BRIEF)
    env.wait("o1", "live")
    d = env.store.diags("discovery.result")[0]
    # the model stopped without asking anyone, so the fixed questions followed; canned fake replies keep it from being "complete"
    assert d["status"] == "degraded" and "after complete" in d["reason"] and set(d["providers"]["used"]) == {"groq/groq-model"} and d["providers"]["fallbacks"][0]["from"] == "scripted"        # the fake class name; the HTTP tests above cover the real "gemini"
    ev = json.loads((tmp_path / "ev" / "requirements" / "o1.json").read_text())
    assert set(ev["providers"]["used"]) == {"groq/groq-model"}
    assert "Models used: groq/groq-model x" in (tmp_path / "ev" / "conversations" / "o1.md").read_text()
