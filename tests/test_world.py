import pytest

from harness.world import FACTORY_ONLY, Refused, Transient, Uncertain, Unavailable, WorldPair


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
                     sleep=lambda s: None, **kw)


def test_tokens_chosen_by_tool_and_copy_not_phase():
    rec = Rec(); w = pair(rec)
    for t in ("view", "ask_person", "mark_build_complete", "report_change_live", "practice_reset"):
        assert t in FACTORY_ONLY
        w.call(t, {})
    w.call("payments_get_order", {"order_id": "O1"}, copy="live")
    w.call("payments_get_order", {"order_id": "O1"}, copy="practice")
    tokens = [c[0] for c in rec.calls]
    assert tokens == ["F-tok"] * 5 + ["A-tok", "F-tok"]


def test_live_copy_never_uses_factory_token_and_vice_versa():
    rec = Rec(); w = pair(rec)
    w.call("helpdesk_reply", {"ticket_id": "T"}, key="k", copy="live")
    assert rec.calls[0][0] == "A-tok"
    with pytest.raises(ValueError):
        w.call("view", {}, copy="live")      # factory-only tool on the live copy


def test_mutating_service_call_carries_idempotency_key_and_reads_do_not():
    rec = Rec(); w = pair(rec)
    w.call("payments_refund", {"order_id": "O"}, key="K1")
    w.call("payments_get_order", {"order_id": "O"})
    assert rec.calls[0][2]["idempotency_key"] == "K1"
    assert "idempotency_key" not in rec.calls[1][2]


def test_mutation_without_key_is_refused_before_any_call():
    rec = Rec(); w = pair(rec)
    with pytest.raises(ValueError):
        w.call("payments_refund", {"order_id": "O"})
    assert rec.calls == []


def test_helpdesk_503_is_retried_with_the_same_key():
    rec = Rec({"helpdesk_reply": [Unavailable("503"), Unavailable("503"), {"ok": 1}]}); w = pair(rec)
    assert w.call("helpdesk_reply", {"ticket_id": "T"}, key="k") == {"ok": 1}
    keys = [c[2]["idempotency_key"] for c in rec.calls]
    assert keys == ["k", "k", "k"]


def test_timeout_on_a_non_money_mutation_is_uncertain_and_not_retried_here():
    rec = Rec({"helpdesk_reply": Transient("timeout")}); w = pair(rec)
    with pytest.raises(Uncertain):
        w.call("helpdesk_reply", {"ticket_id": "T"}, key="k")
    assert len(rec.calls) == 1


def test_retries_are_bounded_then_transient_is_raised():
    rec = Rec({"helpdesk_get_ticket": Transient("503")}); w = pair(rec, max_retries=3)
    with pytest.raises(Transient):
        w.call("helpdesk_get_ticket", {"ticket_id": "T"})
    assert len(rec.calls) == 4


def test_money_call_transient_is_uncertain_and_not_blindly_retried():
    rec = Rec({"payments_refund": Transient("timeout")}); w = pair(rec)
    with pytest.raises(Uncertain):
        w.call("payments_refund", {"order_id": "O"}, key="K")
    assert len(rec.calls) == 1


def test_definite_refusal_is_not_retried():
    rec = Rec({"payments_refund": Refused("over remaining")}); w = pair(rec)
    with pytest.raises(Refused):
        w.call("payments_refund", {"order_id": "O"}, key="K")
    assert len(rec.calls) == 1


def test_secrets_not_in_error_text():
    rec = Rec({"helpdesk_get_ticket": Transient("503 for F-tok")}); w = pair(rec, max_retries=0)
    with pytest.raises(Transient) as e:
        w.call("helpdesk_get_ticket", {"ticket_id": "T"})
    assert "F-tok" not in str(e.value)
