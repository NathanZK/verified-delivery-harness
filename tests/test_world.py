import pytest

from harness.world import FACTORY_ONLY, Refused, Transient, Uncertain, Unavailable, WorldPair
from tests.support import TOOLS


class Rec:
    """Fake transport recording (token, tool, args); scripted failures per tool."""
    def __init__(self, script=None):
        self.calls, self.script = [], script or {}
    def __call__(self, token, tool, args):
        self.calls.append((token, tool, dict(args)))
        step = self.script.get(tool)
        if isinstance(step, list) and step:
            r = step.pop(0)
        else:
            r = step if step is not None else {"ok": True}
        if isinstance(r, Exception):
            raise r
        return r


def pair(rec, **kw):
    return WorldPair("https://w/mcp", factory_token="F-tok", app_token="A-tok", transport=rec,
                     sleep=lambda s: None, tools=TOOLS, **kw)


def test_tokens_chosen_by_tool_and_copy_not_phase():
    rec = Rec(); w = pair(rec)
    for t in ("view", "ask_person", "mark_build_complete", "report_change_live", "practice_reset"):
        assert t in FACTORY_ONLY
        w.call(t, {})
    w.call("ledger_get", {"account": "a1"}, copy="live")
    w.call("ledger_get", {"account": "a1"}, copy="practice")
    tokens = [c[0] for c in rec.calls]
    assert tokens == ["F-tok"] * 5 + ["A-tok", "F-tok"]


def test_live_copy_never_uses_factory_token_and_vice_versa():
    rec = Rec(); w = pair(rec)
    w.call("notes_post", {"text": "t"}, key="k", copy="live")
    assert rec.calls[0][0] == "A-tok"
    with pytest.raises(ValueError):
        w.call("view", {}, copy="live")      # factory-only tool on the live copy


def test_mutating_service_call_carries_idempotency_key_and_reads_do_not():
    rec = Rec(); w = pair(rec)
    w.call("ledger_charge", {"account": "a1"}, key="K1")
    w.call("ledger_get", {"account": "a1"})
    assert rec.calls[0][2]["idempotency_key"] == "K1"
    assert "idempotency_key" not in rec.calls[1][2]


def test_mutation_without_key_is_refused_before_any_call():
    rec = Rec(); w = pair(rec)
    with pytest.raises(ValueError):
        w.call("ledger_charge", {"account": "a1"})
    assert rec.calls == []


def test_service_503_is_retried_with_the_same_key():
    rec = Rec({"notes_post": [Unavailable("503"), Unavailable("503"), {"ok": 1}]}); w = pair(rec)
    assert w.call("notes_post", {"text": "t"}, key="k") == {"ok": 1}
    keys = [c[2]["idempotency_key"] for c in rec.calls]
    assert keys == ["k", "k", "k"]


def test_timeout_on_a_non_consequential_mutation_is_uncertain_and_not_retried_here():
    rec = Rec({"notes_post": Transient("timeout")}); w = pair(rec)
    with pytest.raises(Uncertain):
        w.call("notes_post", {"text": "t"}, key="k")
    assert len(rec.calls) == 1


def test_retries_are_bounded_then_transient_is_raised():
    rec = Rec({"ledger_get": Transient("503")}); w = pair(rec, max_retries=3)
    with pytest.raises(Transient):
        w.call("ledger_get", {"text": "t"})
    assert len(rec.calls) == 4


def test_consequential_call_transient_is_uncertain_and_not_blindly_retried():
    rec = Rec({"ledger_charge": Transient("timeout")}); w = pair(rec)
    with pytest.raises(Uncertain):
        w.call("ledger_charge", {"account": "a1"}, key="K")
    assert len(rec.calls) == 1


def test_definite_refusal_is_not_retried():
    rec = Rec({"ledger_charge": Refused("over remaining")}); w = pair(rec)
    with pytest.raises(Refused):
        w.call("ledger_charge", {"account": "a1"}, key="K")
    assert len(rec.calls) == 1


def test_secrets_not_in_error_text():
    rec = Rec({"ledger_get": Transient("503 for F-tok")}); w = pair(rec, max_retries=0)
    with pytest.raises(Transient) as e:
        w.call("ledger_get", {"text": "t"})
    assert "F-tok" not in str(e.value)


def test_a_supplied_key_makes_an_undeclared_tool_a_mutation():
    rec = Rec({"pay": Transient("timeout")}); w = pair(rec)
    with pytest.raises(Uncertain):                                   # not resent as if it were a read
        w.call("pay", {"to": "x"}, key="K9")
    assert len(rec.calls) == 1 and rec.calls[0][2]["idempotency_key"] == "K9"


def test_tools_reject_a_bare_string_instead_of_silently_splitting_it_into_letters():
    from harness.world import Tools
    with pytest.raises(TypeError):
        Tools(consequential="pay")
    assert Tools(consequential={"pay"}).consequential == {"pay"}
