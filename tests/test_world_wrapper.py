"""The live world answers every SERVICE tool with an action wrapper {status, replayed, tool, response}. The world client peels it to its
payload, treats a non-ok wrapper as a refusal (never a success), retries only the recorded transient shape with the SAME idempotency key,
and checks consequential results. Synthetic values; the tool names are the neutral ones declared in tests/support.TOOLS."""
import copy
import json

import pytest

from harness.world import (ActionResult, Refused, Tools, Unavailable, WorldPair, action_transient, inner_failure, non_ok_action, peel_action)
from tests.support import TOOLS

UNAVAILABLE = {"error": "service_unavailable", "status": 503}      # RECORDED structure of the live transient failure
TEXT = "some payload text"
OBSERVED = {"status": "ok", "replayed": False, "tool": "ledger_get", "response": {"account": "a1", "balance": 5, "memo": TEXT}}


def wrapper(tool, status, response=None, replayed=False, **extra):
    return {"status": status, "replayed": replayed, "tool": tool, "response": {} if response is None else response, **extra}


def env(resp):
    return {"ok": True, "data": resp, "error": None, "grade": None}


def pair_for(answers, **kw):
    """A WorldPair over a scripted transport; answers: envelopes (the last repeats). Records (tool, args) of every call."""
    calls, seq, sleeps = [], list(answers), []

    def transport(token, tool, args):
        calls.append((tool, dict(args)))
        return seq.pop(0) if len(seq) > 1 else seq[0]
    return WorldPair("https://w", "F", "A", transport=transport, sleep=sleeps.append, tools=TOOLS, **kw), calls, sleeps


# ---- peel_action -------------------------------------------------------------------------------------------------------------------
def test_the_wrapper_is_peeled_to_its_payload_and_keeps_its_metadata():
    out = peel_action(OBSERVED, "ledger_get")
    assert isinstance(out, ActionResult) and out == OBSERVED["response"]
    assert out.meta == {"status": "ok", "replayed": False, "tool": "ledger_get"}
    assert json.loads(json.dumps(out)) == OBSERVED["response"]
    assert peel_action({**OBSERVED, "replayed": True}, "ledger_get").meta["replayed"] is True


def test_a_list_payload_is_exposed_as_a_result_key():
    out = peel_action({"status": "ok", "replayed": False, "tool": "ledger_get", "response": ["a", "b"]}, "ledger_get")
    assert out == {"result": ["a", "b"]} and out.meta["tool"] == "ledger_get"


@pytest.mark.parametrize("data", [
    {"response": {"text": "x"}},                                  # any dict that merely has a `response` key
    {"status": "ok", "response": {"text": "x"}},                  # not all four keys
    {**OBSERVED, "tool": "notes_post"},                           # wrapper of another tool
    {**OBSERVED, "status": "refused"}, {**OBSERVED, "status": None},
    {**OBSERVED, "replayed": "no"},                               # replayed is not a bool
    {**OBSERVED, "response": "just a string"}, {**OBSERVED, "response": None},
    [OBSERVED], "text", 5, None,
], ids=lambda d: json.dumps(d, default=str)[:44])
def test_anything_that_is_not_the_unmistakable_wrapper_is_returned_untouched(data):
    assert peel_action(data, "ledger_get") is data


def test_only_one_layer_is_peeled():
    inner = {"status": "ok", "replayed": False, "tool": "ledger_get", "response": {"deep": {"text": TEXT}}}
    outer = {"status": "ok", "replayed": True, "tool": "ledger_get", "response": inner, "extra": "kept in meta"}
    before = copy.deepcopy(outer)
    out = peel_action(outer, "ledger_get")
    assert out == inner and out.meta == {"status": "ok", "replayed": True, "tool": "ledger_get", "extra": "kept in meta"}
    assert outer == before and out["response"] is inner["response"]
    assert peel_action(out, "ledger_get") == {"deep": {"text": TEXT}}          # a second call is a deliberate second peel


def test_factory_tools_are_never_peeled():
    pair = WorldPair("https://w", "F", "A", sleep=lambda s: None,
                     transport=lambda t, tool, a: {"ok": True, "data": {"status": "ok", "replayed": False, "tool": tool, "response": {"x": 1}}})
    assert pair.call("mark_build_complete", {"order_id": "o"})["response"] == {"x": 1}


def test_a_refusal_carries_its_code_and_the_wrapper_never_hides_an_error():
    err = {"ok": False, "data": None, "error": {"code": "unknown_tool", "message": "no such tool"}, "grade": None}
    with pytest.raises(Refused) as e:
        WorldPair("https://w", "F", "A", sleep=lambda s: None, transport=lambda t, tool, a: err).call("ledger_get", {"account": "a"})
    assert e.value.code == "unknown_tool" and str(e.value) == "unknown_tool: no such tool"


# ---- a non-ok wrapper is never a success ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("status,label", [("refused", "action_refused"), ("error", "action_error"), ("pending", "action_pending"), ("failed", "action_failed"),
                                          ("Not OK!", "action_not_ok"), ("", "action_none"), (None, "action_none"), (0, "action_0"), ("OK", "action_ok"),
                                          (False, "action_false")])
def test_a_recognised_wrapper_with_any_status_but_ok_is_flagged(status, label):
    code, msg = non_ok_action(wrapper("ledger_charge", status), "ledger_charge")
    assert code == label and msg.startswith("ledger_charge: action status ")


@pytest.mark.parametrize("data", [wrapper("ledger_charge", "ok"), {"status": "refused"}, wrapper("notes_post", "refused"),
                                  {**wrapper("ledger_charge", "refused"), "replayed": "no"}, "refused", None, [], 3])
def test_everything_else_is_not_flagged(data):
    assert non_ok_action(data, "ledger_charge") is None


def test_the_flag_carries_the_status_a_short_code_and_a_bounded_message_and_nothing_else():
    w = wrapper("ledger_charge", "refused", {"error": {"code": "over_limit", "message": "m" * 500, "secret": "tok_live_x"}, "card": "4111"})
    code, msg = non_ok_action(w, "ledger_charge")
    assert code == "action_refused" and "over_limit" in msg and "tok_live_x" not in msg and "4111" not in msg and len(msg) < 220


def test_the_world_client_refuses_a_non_ok_wrapper_on_service_tools_only_and_scrubs_the_token():
    bad = env(wrapper("ledger_charge", "refused", {"error": {"code": "over_limit", "message": "bad token A-tok"}}))
    pair = WorldPair("https://w", "F", "A-tok", sleep=lambda s: None, transport=lambda t, tool, a: bad, tools=TOOLS)
    with pytest.raises(Refused) as e:
        pair.call("ledger_charge", {}, key="K")
    assert "A-tok" not in str(e.value) and e.value.code == "action_refused"
    factory = env(wrapper("mark_build_complete", "refused"))
    assert WorldPair("https://w", "F", "A", sleep=lambda s: None, transport=lambda t, tool, a: factory).call("mark_build_complete", {})["status"] == "refused"


# ---- transient wrappers are retried, with the same key -----------------------------------------------------------------------------
@pytest.mark.parametrize("status,response,transient", [
    ("unavailable", UNAVAILABLE, True), ("unavailable", {}, True), ("error", {"error": "service_unavailable"}, True),
    ("refused", {"error": {"code": "over_limit"}}, False), ("pending", {}, False), ("error", {"error": "bad_request"}, False), ("ok", UNAVAILABLE, False)])
def test_only_the_recorded_transient_shape_is_retryable(status, response, transient):
    assert action_transient(wrapper("ledger_charge", status, response), "ledger_charge") is transient


def test_a_wrapper_of_another_tool_is_never_classed_transient():
    assert action_transient(wrapper("notes_post", "unavailable", UNAVAILABLE), "ledger_charge") is False


def test_a_mutation_answered_unavailable_is_retried_with_the_same_key_then_succeeds_with_bounded_backoff(monkeypatch):
    import harness.backoff
    bad = env(wrapper("ledger_charge", "unavailable", UNAVAILABLE))
    good = env(wrapper("ledger_charge", "ok", {"ok": True, "id": "X1"}))
    monkeypatch.setattr(harness.backoff.random, "random", lambda: 1.0)              # jitter at its maximum: the full exponential delays
    pair, calls, sleeps = pair_for([bad, bad, good])
    assert pair.call("ledger_charge", {"account": "a"}, key="K1") == {"ok": True, "id": "X1"}
    assert [c[1]["idempotency_key"] for c in calls] == ["K1"] * 3 and sleeps == [0.5, 1.0]
    monkeypatch.setattr(harness.backoff.random, "random", lambda: 0.0)              # at its minimum: half of each
    pair, calls, sleeps = pair_for([bad] * 9)
    with pytest.raises(Unavailable):
        pair.call("ledger_charge", {"account": "a"}, key="K2")
    assert len(calls) == 5 and sleeps == [0.25, 0.5, 1.0, 2.0]                     # 4 retries at most, the cap (4 s) never exceeded


def test_exhausted_retries_raise_unavailable_and_never_a_success():
    pair, calls, sleeps = pair_for([env(wrapper("ledger_get", "unavailable", UNAVAILABLE))], max_retries=3)
    with pytest.raises(Unavailable):
        pair.call("ledger_get", {"account": "a"})
    assert len(calls) == 4 and len(sleeps) == 3 and max(sleeps) <= 4.0


@pytest.mark.parametrize("answer", [env(wrapper("ledger_charge", "refused", {"error": {"code": "over_limit"}})),
                                    {"ok": False, "data": None, "error": {"code": "over_limit", "message": "no"}, "grade": None},
                                    {"ok": False, "data": None, "error": {"code": "account_on_hold", "message": "account temporarily frozen"}, "grade": None}])
def test_permanent_refusals_are_not_retried(answer):
    pair, calls, _ = pair_for([answer])
    with pytest.raises(Refused):
        pair.call("ledger_charge", {}, key="K")
    assert len(calls) == 1


# ---- a result that says it failed is a refusal --------------------------------------------------------------------------------------
@pytest.mark.parametrize("inner", [{"ok": False}, {"ok": False, "error": {"code": "over_limit", "message": "no"}}, {"ok": None}, {"ok": "yes"},
                                   {"error": "boom"}, {"ok": True, "error": {"code": "x"}}])
def test_an_ok_wrapper_whose_result_says_it_failed_is_a_refusal(inner):
    pair, _, _ = pair_for([env(wrapper("ledger_charge", "ok", inner))])
    with pytest.raises(Refused) as e:
        pair.call("ledger_charge", {}, key="K")
    assert e.value.code == "action_inner_not_ok"


@pytest.mark.parametrize("tool,inner", [("notes_post", {"ok": True, "posted": True}), ("ledger_charge", {"ok": True, "id": "X"}),
                                        ("ledger_charge", {"ok": True, "error": None})])
def test_clean_ok_results_still_pass(tool, inner):
    pair, _, _ = pair_for([env(wrapper(tool, "ok", inner))])
    assert pair.call(tool, {}, key="K") == inner


@pytest.mark.parametrize("status", ["failed", "Declined", "rejected"])
def test_a_consequential_result_with_a_failure_status_is_not_a_success_but_domain_statuses_elsewhere_are_untouched(status):
    assert inner_failure({"status": status}, "ledger_charge", TOOLS.consequential) is not None
    assert inner_failure({"status": status}, "notes_post", TOOLS.consequential) is None


# ---- Tools: what a product declares ------------------------------------------------------------------------------------------------
def test_consequential_tools_are_always_mutating_and_undeclared_tools_are_reads():
    t = Tools(consequential={"pay"}, mutating={"note"}, observed={"get"})
    assert t.mutating == {"pay", "note"} and t.consequential == {"pay"}
    w = WorldPair("https://w", "F", "A", sleep=lambda s: None, transport=lambda tok, tool, a: {"ok": True, "data": {}}, tools=t)
    with pytest.raises(ValueError):
        w.call("pay", {})                                  # a declared consequential tool without a key never reaches the world
    w.call("undeclared", {})                               # anything not declared is a read: no key needed


def test_an_envelope_error_whose_code_says_unavailable_is_still_an_outage():
    from harness.world import unwrap
    with pytest.raises(Unavailable):
        unwrap({"ok": False, "data": None, "error": {"code": "service_unavailable", "message": "try later"}, "grade": None})
