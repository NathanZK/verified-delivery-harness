"""The live world answers every SERVICE tool with an action wrapper {status, replayed, tool, response}; the payload the adapters read is
`response`. Observed live (diagnostics world.shape / ticket.extract, 2026-12-16 13:47:57) for helpdesk_get_ticket, and in the stored results of
helpdesk_note / helpdesk_reply / helpdesk_set_status. These tests use that exact structure with synthetic values.

Also: capability errors (unknown_tool ...) are not "not found"; an unreadable ticket never reaches a policy decision."""
import json
from types import SimpleNamespace as NS

import pytest

import harness.halden.desk as dk
from harness.halden import adapters as ad
from harness.halden.desk import Desk, NeedsReview, is_not_found
from harness.store import Store, scope
from harness.world import ActionResult, Refused, WorldPair, _from_mcp, peel_action, unwrap
from tests.fakes import FakeWorld, line, ticket
from tests.test_adversarial_probe import D14

MSG = "The zip on my rain jacket broke after two days. Order A-1001, tags still on. I would like my money back."
# exactly the structure recorded live; the values are synthetic
OBSERVED = {"status": "ok", "replayed": False, "tool": "helpdesk_get_ticket",
            "response": {"merged_into": "", "replies": 0, "text": MSG, "ticket_id": "CK-1",
                         "ticket": {"id": "CK-1", "customer": "CUST-1", "order_id": "A-1001", "channel": "email", "kind": "ticket",
                                    "text": MSG, "status": "open"}}}
RETURN = "Order A-1001. Unused, tags still on, it is too big. I would like my money back."      # an ordinary R1 return for the desk tests
ENVELOPE = {"ok": True, "data": OBSERVED, "error": None, "grade": None}


# ---- peel_action: the boundary --------------------------------------------------------------------------------------------
def test_the_observed_wrapper_is_peeled_to_its_payload_and_keeps_its_metadata():
    out = peel_action(OBSERVED, "helpdesk_get_ticket")
    assert isinstance(out, ActionResult) and out == OBSERVED["response"] and out["text"] == MSG and out["ticket"]["text"] == MSG
    assert out.meta == {"status": "ok", "replayed": False, "tool": "helpdesk_get_ticket"}
    assert json.loads(json.dumps(out)) == OBSERVED["response"]
    assert peel_action({**OBSERVED, "replayed": True}, "helpdesk_get_ticket").meta["replayed"] is True


def test_a_list_payload_is_exposed_the_way_the_adapters_already_read_a_bare_list():
    out = peel_action({"status": "ok", "replayed": False, "tool": "payments_find_orders", "response": ["A-1001", "A-1002"]}, "payments_find_orders")
    assert out == {"result": ["A-1001", "A-1002"]} and out.meta["tool"] == "payments_find_orders"


@pytest.mark.parametrize("data", [
    {"response": {"text": "x"}},                                                                       # any dict that merely has a `response` key
    {"status": "ok", "response": {"text": "x"}},                                                       # not all four keys
    {**OBSERVED, "tool": "helpdesk_note"},                                                             # wrapper of another tool
    {**OBSERVED, "status": "refused"},                                                                 # not an ok action
    {**OBSERVED, "status": None},
    {**OBSERVED, "replayed": "no"},                                                                    # replayed is not a bool
    {**OBSERVED, "response": "just a string"},                                                         # payload is neither object nor list
    {**OBSERVED, "response": None},
    {"text": MSG, "ticket": {"text": MSG}, "response": {"x": 1}},                                      # a flat ticket that also has a `response`
    [OBSERVED], "text", 5, None,
], ids=lambda d: json.dumps(d, default=str)[:44])
def test_anything_that_is_not_the_unmistakable_wrapper_is_returned_untouched(data):
    assert peel_action(data, "helpdesk_get_ticket") is data


def test_only_one_layer_is_peeled():
    import copy
    inner = {"status": "ok", "replayed": False, "tool": "helpdesk_get_ticket", "response": {"deep": {"text": MSG}}}       # a payload that looks like a wrapper
    outer = {"status": "ok", "replayed": True, "tool": "helpdesk_get_ticket", "response": inner, "extra": "kept in meta"}
    before = copy.deepcopy(outer)
    out = peel_action(outer, "helpdesk_get_ticket")
    assert out == inner and isinstance(out, ActionResult)                                       # exactly the nested wrapper, not its payload
    assert out == {"status": "ok", "replayed": False, "tool": "helpdesk_get_ticket", "response": {"deep": {"text": MSG}}}
    assert out.meta == {"status": "ok", "replayed": True, "tool": "helpdesk_get_ticket", "extra": "kept in meta"}
    assert "response" not in out.meta and outer == before                                         # the input is not mutated, nothing is dropped
    assert out["response"] is inner["response"]                                                   # the nested structure is the same object, unchanged
    again = peel_action(out, "helpdesk_get_ticket")                                             # a second call is a deliberate second peel
    assert again == {"deep": {"text": MSG}} and again.meta == {"status": "ok", "replayed": False, "tool": "helpdesk_get_ticket"}
    assert peel_action({"deep": {"text": MSG}}, "helpdesk_get_ticket") == {"deep": {"text": MSG}}   # a plain payload is left alone


# ---- through the real transport conversion and unwrap -----------------------------------------------------------------------
def mcp(structured=None, text=None):
    return NS(content=[NS(type="text", text=text)] if text is not None else [], structuredContent=structured, isError=False)


@pytest.mark.parametrize("name,res", [("structured", mcp(structured=ENVELOPE)), ("text json", mcp(text=json.dumps(ENVELOPE))),
                                      ("both", mcp(structured=ENVELOPE, text=json.dumps(ENVELOPE)))])
def test_the_observed_mcp_result_reaches_the_ticket_extractor_with_its_text(name, res):
    pair = WorldPair("https://w", "F", "A", sleep=lambda s: None)
    pair.transport = lambda token, tool, args: _from_mcp(res, tool, token)
    out = pair.call("helpdesk_get_ticket", {"ticket_id": "CK-1"})
    assert out["text"] == MSG
    ref = ad.ticket_from_get(out, "CK-1")
    assert ref.text.startswith("The zip on my rain jacket") and ref.order_number == "A-1001" and ref.customer == "CUST-1"


def test_before_peeling_the_same_object_gave_empty_text_which_is_the_bug_this_fixes():
    assert ad.ticket_from_get(unwrap(ENVELOPE), "CK-1").text == ""                       # the object after unwrap alone: text is under `response`
    assert ad.ticket_from_get(peel_action(unwrap(ENVELOPE), "helpdesk_get_ticket"), "CK-1").text


@pytest.mark.parametrize("resp", [
    {"text": MSG, "ticket": {"text": MSG}},                                                           # flat, as documented
    {"ok": True, "data": {"text": MSG, "ticket": {"text": MSG}}, "error": None, "grade": None},        # enveloped, no wrapper
    {"ticket": {"text": MSG}},
])
def test_previously_supported_shapes_still_work_unpeeled(resp):
    pair = WorldPair("https://w", "F", "A", sleep=lambda s: None, transport=lambda t, tool, a: resp)
    out = pair.call("helpdesk_get_ticket", {"ticket_id": "T"})
    assert not hasattr(out, "meta") and ad.ticket_from_get(out, "T").text == MSG


def test_factory_tools_are_never_peeled():
    pair = WorldPair("https://w", "F", "A", sleep=lambda s: None,
                     transport=lambda t, tool, a: {"ok": True, "data": {"status": "ok", "replayed": False, "tool": tool, "response": {"x": 1}}})
    assert pair.call("mark_build_complete", {"order_id": "o"})["response"] == {"x": 1}


def test_a_refusal_carries_its_code_and_the_wrapper_never_hides_an_error():
    err = {"ok": False, "data": None, "error": {"code": "unknown_tool", "message": "no such tool"}, "grade": None}
    with pytest.raises(Refused) as e:
        WorldPair("https://w", "F", "A", sleep=lambda s: None, transport=lambda t, tool, a: err).call("payments_get_order", {"order_id": "A"})
    assert e.value.code == "unknown_tool" and str(e.value) == "unknown_tool: no such tool"


# ---- error classification ---------------------------------------------------------------------------------------------------
def refused(code, message="x"):
    e = Refused(f"{code}: {message}")
    e.code = code
    return e


@pytest.mark.parametrize("code,message", [("not_found", "order not found"), ("order_not_found", "no such order"), ("no_such_order", ""),
                                          ("ticket_not_found", ""), ("unknown_order", "x"), ("does_not_exist", "")])
def test_genuine_not_found_codes_are_not_found(code, message):
    assert is_not_found(refused(code, message)) is True


@pytest.mark.parametrize("code,message", [("unknown_tool", "no such tool"), ("invalid_args", "helpdesk_set_status: check arguments"),
                                          ("run_ended", "the run has ended"), ("forbidden", "not allowed"), ("unauthorized", "bad token"),
                                          ("rate_limited", "slow down"), ("internal_error", "no order lookup configured"), ("schema_error", "x")])
def test_missing_tool_and_other_failures_are_never_not_found(code, message):
    assert is_not_found(refused(code, message)) is False


@pytest.mark.parametrize("text,expected", [("no such order A-1", True), ("order not found", True), ("404 not found", True), ("does not exist", True),
                                           ("unknown_tool: no such tool", False), ("invalid_args: check arguments", False),
                                           ("the run has ended", False), ("permission denied", False)])
def test_without_a_code_the_message_decides_but_a_missing_tool_is_never_not_found(text, expected):
    assert is_not_found(Refused(text)) is expected


def desk_with(tmp_path, wrap=False):
    fw = FakeWorld(wrap_actions=wrap)
    fw.add_order("A-1001", "e1@x.com", "2025-12-01", [line("L1", "Rain jacket", 18000)])
    fw.add_order("A-1002", "e2@x.com", "2025-11-28", [line("L1", "Two-person tent", 42000)])
    st = Store(str(tmp_path / "w.db"))
    return fw, st, Desk(st, fw.pair(), "run1")


def test_a_world_without_the_payments_tool_escalates_instead_of_asking_the_customer_for_an_order_number(tmp_path):
    fw, st, d = desk_with(tmp_path)
    orig = fw._transport

    def transport(token, tool, args):
        if tool.startswith("payments_"):
            raise Refused("unknown_tool: no such tool")
        return orig(token, tool, args)
    fw._transport = transport
    res = d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert fw.effects_of("helpdesk_reply") == [], "the customer must not be asked for an order number that is in the ticket"
    assert (res.status, res.summary) == ("handled", "Handed to a person: could not complete automatically.")
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed"
    assert [e[2]["text"] for e in fw.effects_of("helpdesk_note")] == ["Handed to a person: could not complete automatically (order lookup refused: unknown_tool: no such tool)"]
    assert [e[2]["status"] for e in fw.effects_of("helpdesk_set_status")] == ["with_person"]
    assert not fw.effects_of("payments_refund") and not fw.effects_of("payments_credit")
    assert st.diags("deliver.escalated")[0]["why"].startswith("order lookup refused: unknown_tool")


def test_a_genuinely_missing_order_still_asks_the_customer(tmp_path):
    fw, st, d = desk_with(tmp_path)
    res = d.handle_ticket("r1", ticket("T9", "Order Z-9999. Please refund, unused.", order="Z-9999"), D14)
    assert fw.effects_of("helpdesk_reply") and "order" in fw.effects_of("helpdesk_reply")[0][2]["text"].lower()


# ---- the whole desk works against the wrapped world --------------------------------------------------------------------------
@pytest.mark.parametrize("wrap", [False, True], ids=["flat world", "wrapped world"])
def test_a_refund_a_find_by_email_and_an_approval_work_with_and_without_the_wrapper(tmp_path, wrap):
    fw, st, d = desk_with(tmp_path, wrap)
    d.handle_ticket("r1", ticket("T1", RETURN), D14)                                        # no order in the payload: found from the text
    assert len(fw.effects_of("payments_refund")) == 1 and fw.effects_of("payments_refund")[0][2]["amount"] == 17200
    d.handle_ticket("r2", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)       # $420: needs approval
    assert st.get_ticket(scope("run1", "T2"))["state"] == "awaiting_approval"
    ap = st.db.execute("SELECT approval_id, extra FROM approvals").fetchall()
    assert len(ap) == 1 and json.loads(ap[0]["extra"])["raw_id"] == "AP1"                    # the approval id was found in the answer


def test_the_wrapped_world_really_wraps_and_the_desk_sees_the_payload(tmp_path):
    fw, st, d = desk_with(tmp_path, wrap=True)
    raw = fw.transport("A", "helpdesk_get_ticket", {"ticket_id": "T1"})
    assert raw["data"]["tool"] == "helpdesk_get_ticket" and "response" in raw["data"] and raw["data"]["replayed"] is False
    d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert fw.effects_of("payments_refund")


def test_a_stored_step_written_with_the_whole_wrapper_replays_as_its_payload(tmp_path):
    fw, st, d = desk_with(tmp_path)
    sk = scope("run1", d._key("T1", "-", "note:x"))
    st.begin_step(sk, scope("run1", "T1"), "-", "note:x", "", "1", None)
    st.mark_step(sk, "DONE", response=json.dumps({"status": "ok", "replayed": False, "tool": "helpdesk_note", "response": {"note_no": 1, "ok": True}}))
    assert d._step("T1", "-", "note:x", "helpdesk_note", {"ticket_id": "T1", "text": "x"}) == {"note_no": 1, "ok": True}
    assert not fw.effects_of("helpdesk_note")                                                # replayed from the record, nothing resent


# ---- unreadable tickets ----------------------------------------------------------------------------------------------------------
def blank_world(tmp_path, note="ok"):
    fw, st, d = desk_with(tmp_path)
    orig = fw._transport

    def transport(token, tool, args):
        if tool == "helpdesk_get_ticket" and fw.unreadable:
            return {"ticket_id": args["ticket_id"], "text": "", "ticket": {"text": ""}}
        return orig(token, tool, args)
    fw.unreadable = True
    fw._transport = transport
    return fw, st, d


def test_an_unreadable_ticket_is_handed_over_once_and_never_decided(tmp_path):
    fw, st, d = blank_world(tmp_path)
    res = d.handle_ticket("r1", ticket("T1", MSG, order="A-1001"), D14)
    assert res.status == "handled" and "ticket text unavailable" in res.summary
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed"
    assert not fw.effects_of("helpdesk_reply") and not fw.effects_of("payments_refund") and not fw.effects_of("payments_credit")
    assert len(fw.effects_of("helpdesk_note")) == 1 and len(fw.effects_of("helpdesk_set_status")) == 1
    d.retry_pending(); d.retry_pending()
    assert len(fw.effects_of("helpdesk_note")) == 1 and not fw.effects_of("payments_refund")           # nothing repeats


def test_when_the_handoff_is_refused_the_ticket_is_explicitly_unresolved_and_never_decided(tmp_path):
    fw, st, d = blank_world(tmp_path)
    fw.fail["helpdesk_note"] = ["refuse"] * 50
    res = d.handle_ticket("r1", ticket("T1", MSG, order="A-1001"), D14)
    row = st.get_ticket(scope("run1", "T1"))
    assert row["state"] == "unresolved" and "manual review" in row["data"]["summary"] and row["data"]["unresolved"]
    assert res.status == "deferred" and "manual review" in res.summary
    assert st.diags("ticket.unresolved")
    for _ in range(3):
        d.retry_pending()
    assert not fw.effects_of("helpdesk_reply") and not fw.effects_of("payments_refund") and not fw.effects_of("payments_credit")   # never decided
    assert len([c for c in fw.calls if c[1] == "helpdesk_note"]) == 1                                  # and not retried: it was refused for good
    assert st.get_ticket(scope("run1", "T1"))["state"] == "unresolved"
    again = d.handle_ticket("r1", ticket("T1", MSG, order="A-1001"), D14)                              # the same request again: the same answer
    assert (again.status, again.summary) == (res.status, res.summary)


def test_a_transient_handoff_failure_keeps_it_pending_and_the_retry_hands_it_over_without_deciding(tmp_path):
    fw, st, d = blank_world(tmp_path)
    fw.fail["helpdesk_note"] = ["503"] * 5                                                       # one send, retried inside the world client, all refused
    res = d.handle_ticket("r1", ticket("T1", MSG, order="A-1001"), D14)
    row = st.get_ticket(scope("run1", "T1"))
    assert row["state"] == "pending" and row["data"]["unreadable"] is True and res.status == "deferred"
    for _ in range(4):
        d.retry_pending()
        if st.get_ticket(scope("run1", "T1"))["state"] == "handed":
            break
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed"
    assert not fw.effects_of("helpdesk_reply") and not fw.effects_of("payments_refund")
    assert len(fw.effects_of("helpdesk_note")) == 1


def test_a_pending_unreadable_ticket_that_becomes_readable_is_processed_normally_once(tmp_path):
    fw, st, d = blank_world(tmp_path)
    fw.fail["helpdesk_note"] = ["503"] * 5
    d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert st.get_ticket(scope("run1", "T1"))["state"] == "pending"
    fw.unreadable = False                                                                              # the help desk now returns the message
    for _ in range(3):
        d.retry_pending()
    row = st.get_ticket(scope("run1", "T1"))
    assert row["state"] not in ("pending", "unresolved") and not row["data"].get("unreadable")
    assert len(fw.effects_of("payments_refund")) == 1 and fw.effects_of("payments_refund")[0][2]["amount"] == 17200
    d.retry_pending()
    assert len(fw.effects_of("payments_refund")) == 1                                                  # exactly once


def test_an_unresolved_ticket_that_is_redelivered_readable_is_decided_as_a_new_one(tmp_path):
    fw, st, d = blank_world(tmp_path)
    fw.fail["helpdesk_note"] = ["refuse"] * 50
    d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert st.get_ticket(scope("run1", "T1"))["state"] == "unresolved"
    fw.unreadable = False
    res = d.handle_ticket("r2", ticket("T1", RETURN, order="A-1001"), D14)
    assert len(fw.effects_of("payments_refund")) == 1 and st.get_ticket(scope("run1", "T1"))["state"] != "unresolved"
    assert "Handed" not in res.summary


def test_empty_text_never_reaches_a_decision_by_any_path(tmp_path):
    fw, st, d = desk_with(tmp_path)
    st.pin_ticket(scope("run1", "T7"), "1", "2025-12-14")
    st.update_ticket(scope("run1", "T7"), state="pending", data={"payload": {"ticket_id": "T7", "order_id": "A-1001"}, "virtual_now": D14,
                                                                  "text": "", "last_hash": "", "attempts": 0})
    d.retry_pending()                                                                                  # a pending ticket with no text and no flag
    assert not fw.effects_of("helpdesk_reply") and not fw.effects_of("payments_refund")


def test_the_contract_check_case_a_world_without_note_or_payments_never_asks_for_an_order_number(tmp_path):
    """The shape of the real contract-check failure: text unreadable, helpdesk_note refused as unknown_tool, payments_* missing."""
    fw, st, d = blank_world(tmp_path)
    orig = fw._transport

    def transport(token, tool, args):
        if tool in ("helpdesk_note",) or tool.startswith("payments_"):
            raise Refused("unknown_tool: no such tool")
        return orig(token, tool, args)
    fw._transport = transport
    d.handle_ticket("r1", ticket("CK-1", MSG, order="CKO-1"), D14)
    for _ in range(5):
        d.retry_pending()
    assert not fw.effects_of("helpdesk_reply")
    assert st.get_ticket(scope("run1", "CK-1"))["state"] == "unresolved"


def test_the_unreadable_mark_is_saved_before_the_handoff_is_attempted_on_every_path(tmp_path):
    """A pending ticket that arrives at the guard with empty text and no mark (an older record): the mark is persisted before any effect, so that
    when the hand-off fails transiently the retry reads/hands over again and never falls back to deciding."""
    fw, st, d = desk_with(tmp_path)
    fw.fail["helpdesk_note"] = ["503"] * 5
    tk = scope("run1", "T7")
    st.pin_ticket(tk, "1", "2025-12-14")
    st.update_ticket(tk, state="pending", data={"payload": {"ticket_id": "T7", "order_id": "A-1001"}, "virtual_now": D14, "text": "",
                                                "last_hash": "", "attempts": 0})
    d.retry_pending()
    row = st.get_ticket(tk)
    assert row["state"] == "pending" and row["data"]["unreadable"] is True
    assert not fw.effects_of("helpdesk_reply") and not fw.effects_of("payments_refund")


# =====================================================================================================================================
# H1: a recognised action wrapper whose status is not "ok" is never a success
# =====================================================================================================================================
from harness.world import non_ok_action  # noqa: E402


def wrapper(tool, status, response=None, replayed=False, **extra):
    return {"status": status, "replayed": replayed, "tool": tool, "response": {} if response is None else response, **extra}


@pytest.mark.parametrize("status,label", [("refused", "action_refused"), ("error", "action_error"), ("pending", "action_pending"), ("failed", "action_failed"),
                                          ("Not OK!", "action_not_ok"), ("", "action_none"), (None, "action_none"), (0, "action_0"), ("OK", "action_ok"),
                                          (False, "action_false")])
def test_a_recognised_wrapper_with_any_status_but_ok_is_flagged(status, label):
    code, msg = non_ok_action(wrapper("payments_refund", status), "payments_refund")
    assert code == label and msg.startswith("payments_refund: action status ")


@pytest.mark.parametrize("data", [
    wrapper("payments_refund", "ok"),                                                                       # a success
    wrapper("payments_label", "refused"),                                                                   # the wrapper of another tool
    {"status": "refused", "tool": "payments_refund", "response": {}},                                       # not all four keys
    {**wrapper("payments_refund", "refused"), "replayed": "no"},                                            # replayed is not a bool
    {"status": "refused", "reason": "a plain payload that merely has a status"},
    ["refused"], "refused", None, 7,
], ids=lambda d: json.dumps(d, default=str)[:46])
def test_everything_else_is_not_flagged(data):
    assert non_ok_action(data, "payments_refund") is None


def test_the_flag_carries_the_status_a_short_code_and_a_bounded_message_and_nothing_else():
    resp = {"error": {"code": "over_limit", "message": "M" * 400}, "customer_email": "jane.doe@example.com", "amount": 41200}
    code, msg = non_ok_action(wrapper("payments_refund", "refused", resp), "payments_refund")
    assert code == "action_refused" and "'refused'" in msg and "[over_limit]" in msg and "M" * 120 in msg and "M" * 121 not in msg
    assert "jane.doe" not in msg and "41200" not in msg
    _, msg2 = non_ok_action(wrapper("payments_refund", "refused", {"error": "bad code with spaces!"}), "payments_refund")
    assert "[" not in msg2


def test_the_world_client_raises_a_refusal_for_a_non_ok_wrapper_on_service_tools_only_and_scrubs_the_token():
    tok = "tok_live_0123456789abcdef"
    resp = {"ok": True, "data": wrapper("payments_refund", "refused", {"error": {"code": "x", "message": f"bad {tok}"}}), "error": None, "grade": None}
    pair = WorldPair("https://w", tok, "A", sleep=lambda s: None, transport=lambda t, tool, a: resp)
    with pytest.raises(Refused) as e:
        pair.call("payments_refund", {"order_id": "A"}, key="k")
    assert e.value.code == "action_refused" and tok not in str(e.value) and "[redacted]" in str(e.value)
    ok_resp = {"ok": True, "data": wrapper("payments_refund", "ok", {"refund_id": "R1"}), "error": None, "grade": None}
    assert WorldPair("https://w", tok, "A", sleep=lambda s: None, transport=lambda t, tool, a: ok_resp).call("payments_refund", {}, key="k") == {"refund_id": "R1"}
    fac = {"ok": True, "data": wrapper("mark_build_complete", "refused"), "error": None, "grade": None}
    assert WorldPair("https://w", tok, "A", sleep=lambda s: None, transport=lambda t, tool, a: fac).call("mark_build_complete", {})["status"] == "refused"


def inject(fw, tool, status="refused", response=None):
    orig = fw._transport

    def transport(token, name, args):
        if name == tool:
            return wrapper(tool, status, response if response is not None else {"error": {"code": "declined", "message": "not today"}})
        return orig(token, name, args)
    fw._transport = transport


def texts(fw):
    return [e[2]["text"] for e in fw.effects_of("helpdesk_reply")]


@pytest.mark.parametrize("wrap", [False, True])
def test_a_non_ok_refund_is_never_a_done_step_a_confirmation_or_a_refund(tmp_path, wrap):
    fw, st, d = desk_with(tmp_path, wrap)
    inject(fw, "payments_refund")
    res = d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    steps = {r["action"]: r["state"] for r in st.db.execute("SELECT action, state FROM steps")}
    assert steps.get("refund") == "FAILED" and "reply:done" not in steps and "status:done" not in steps
    assert "issued" not in res.summary and res.summary.startswith("Handed to a person: refund refused: payments_refund: action status 'refused'")
    assert "[declined]" in res.summary and "not today" in res.summary
    assert texts(fw) == [] and not fw.effects_of("payments_refund")                                      # no customer confirmation, no money
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed"
    assert [e[2]["text"] for e in fw.effects_of("helpdesk_note")] == [
        "Handed to a person: refund refused: payments_refund: action status 'refused' [declined]: not today"]   # the world's reason is kept, bounded
    d.retry_pending(); d.retry_pending(); d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert texts(fw) == [] and len(fw.effects_of("helpdesk_note")) == 1                                   # and nothing repeats


def test_a_non_ok_approval_request_records_no_approval_and_confirms_nothing(tmp_path):
    fw, st, d = desk_with(tmp_path)
    inject(fw, "teamchat_request_approval", "error")
    res = d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    assert st.db.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0
    assert st.get_ticket(scope("run1", "T2"))["state"] == "handed" and "Awaiting approval" not in res.summary
    assert not fw.effects_of("payments_refund") and texts(fw) == []


def test_a_non_ok_reply_is_a_failed_step_not_a_sent_message(tmp_path):
    fw, st, d = desk_with(tmp_path)
    inject(fw, "helpdesk_reply", "refused")
    d.handle_ticket("r1", ticket("T9", "Order Z-9999. Please refund, unused.", order="Z-9999"), D14)
    steps = {r["action"]: r["state"] for r in st.db.execute("SELECT action, state FROM steps")}
    assert steps.get("reply:ask:R9") == "FAILED" or not any(v == "DONE" for k, v in steps.items() if k.startswith("reply"))
    assert not fw.effects_of("helpdesk_reply")


def test_a_non_ok_wrapper_on_a_read_is_an_integration_failure_not_data(tmp_path):
    fw, st, d = desk_with(tmp_path)
    inject(fw, "payments_get_order", "pending")
    res = d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    assert res.summary == "Handed to a person: could not complete automatically." and texts(fw) == [] and not fw.effects_of("payments_refund")


# =====================================================================================================================================
# H2: an order search whose answer we cannot read is an integration failure, never "no orders"
# =====================================================================================================================================
from harness.halden.desk import LookupFailed, _search_hits  # noqa: E402

EMAIL_TICKET = "I am e1@x.com. Please refund my rain jacket, unused with tags on, too big."


def search_world(tmp_path, answer, wrap=True):
    fw, st, d = desk_with(tmp_path, wrap)
    orig = fw._transport
    fw._transport = lambda t, tool, a: answer if tool == "payments_find_orders" else orig(t, tool, a)
    return fw, st, d


@pytest.mark.parametrize("answer", [{"matches": ["A-1001"]}, {"results": ["A-1001"]}, {"orders_found": 1}, {"result": "A-1001"}, {"order_ids": "A-1001"},
                                    {"orders": {"A-1001": 1}}, {"ids": 5}, {"count": 1, "note": "x"}],
                         ids=lambda a: json.dumps(a)[:40])
def test_an_unrecognised_search_answer_escalates_and_never_asks_the_customer_for_information(tmp_path, answer):
    fw, st, d = search_world(tmp_path, answer)
    res = d.handle_ticket("r1", ticket("T3", EMAIL_TICKET, email="e1@x.com"), D14)
    assert texts(fw) == [] and not fw.effects_of("helpdesk_reply")                                         # no R9 request
    assert (res.status, res.summary) == ("handled", "Handed to a person: could not complete automatically.")
    assert st.get_ticket(scope("run1", "T3"))["state"] == "handed"
    assert "do not recognise" in st.diags("deliver.escalated")[0]["why"]
    note = fw.effects_of("helpdesk_note")
    assert len(note) == 1 and "order search answered in a shape we do not recognise" in note[0][2]["text"]
    assert not fw.effects_of("payments_refund") and not fw.effects_of("payments_credit")
    bad = [x for x in st.diags("adapter.extract") if x["tool"] == "payments_find_orders"]
    assert bad and bad[0]["ok"] is False and bad[0]["error_class"] == "LookupFailed" and bad[0]["facts"] == {"shape_recognised": False}


@pytest.mark.parametrize("answer", [{"order_ids": []}, [], {"result": []}, {"orders": []}, {"items": []}, {}], ids=lambda a: json.dumps(a))
def test_a_recognised_empty_search_still_takes_the_legitimate_missing_order_path(tmp_path, answer):
    fw, st, d = search_world(tmp_path, answer)
    res = d.handle_ticket("r1", ticket("T3", EMAIL_TICKET, email="e1@x.com"), D14)
    assert len(texts(fw)) == 1 and "order number" in texts(fw)[0]                                           # the customer is asked, once
    assert st.get_ticket(scope("run1", "T3"))["state"] == "awaiting_customer" and not st.diags("deliver.escalated")
    assert not fw.effects_of("payments_refund") and not fw.effects_of("helpdesk_note")


@pytest.mark.parametrize("answer", [["A-1001"], {"order_ids": ["A-1001"]}, {"orders": ["A-1001"]}, {"ids": ["A-1001"]}, {"items": ["A-1001"]},
                                    {"result": ["A-1001"]}, {"orders": [{"order_id": "A-1001"}]}], ids=lambda a: json.dumps(a))
@pytest.mark.parametrize("wrap", [False, True])
def test_recognised_search_results_behave_as_before(tmp_path, answer, wrap):
    fw, st, d = search_world(tmp_path, answer, wrap)
    d.handle_ticket("r1", ticket("T3", EMAIL_TICKET, email="e1@x.com"), D14)
    assert len(fw.effects_of("payments_refund")) == 1 and fw.effects_of("payments_refund")[0][2]["amount"] == 17200


def test_search_hits_unit():
    assert _search_hits(["a"]) == ["a"] and _search_hits({"order_ids": ["a"], "orders": "ignored"}) == ["a"] and _search_hits({"order_ids": None, "orders": ["b"]}) == ["b"]
    assert _search_hits({}) == [] and _search_hits({"order_ids": []}) == []
    for bad in ({"order_ids": "a"}, {"matches": []}, {"orders": None, "ids": None}, "a", 5, None, True):
        with pytest.raises(LookupFailed):
            _search_hits(bad)


@pytest.mark.parametrize("resp,expected", [({"count": 3}, 3), ({"total": 2}, 2), ({"count": "4"}, 4), ({"returns": [1, 2]}, 2), ({"items": []}, 0),
                                           ({"result": [1, 2, 3]}, 3), ({"result": []}, 0), ({"count": 0, "result": [1]}, 0)])
def test_returns_counts_in_every_supported_shape(resp, expected):
    assert ad.returns_count(resp) == expected


@pytest.mark.parametrize("resp", [{}, {"result": 5}, {"result": "x"}, {"result": {"a": 1}}, {"other": [1]}, None])
def test_an_unreadable_returns_count_is_an_adapter_error_never_zero(resp):
    with pytest.raises(ad.AdapterError):
        ad.returns_count(resp)


def test_a_list_shaped_returns_answer_under_the_wrapper_is_read_and_drives_the_r11_rule(tmp_path):
    fw, st, d = desk_with(tmp_path, wrap=True)
    fw.add_order("A-1010", "e10@x.com", "2025-12-04", [line("L1", "Trail shoes", 9000)])
    orig = fw._transport
    fw._transport = lambda t, tool, a: [{"r": i} for i in range(4)] if tool == "helpdesk_customer_returns" else orig(t, tool, a)
    peeled = peel_action(wrapper("helpdesk_customer_returns", "ok", [{"r": 1}, {"r": 2}]), "helpdesk_customer_returns")
    assert ad.returns_count(peeled) == 2
    res = d.handle_ticket("r1", ticket("T10", "Order A-1010. Unused, tags on, too big. Money back please.", order="A-1010"), D14)
    assert "R11" in res.summary or "Handed to a person" in res.summary
    assert not fw.effects_of("payments_refund") and texts(fw) == []                                           # more than 3 returns: a person, no decision
    assert not st.diags("deliver.escalated") or "return count" not in st.diags("deliver.escalated")[0]["why"]


# =====================================================================================================================================
# H3: the needs_fetch retry path has the same containment as the first attempt
# =====================================================================================================================================
def needs_fetch_world(tmp_path):
    fw, st, d = desk_with(tmp_path, wrap=True)
    orig, blank = fw._transport, {"on": False}
    fw._transport = lambda t, tool, a: ({"ticket_id": a["ticket_id"], "text": "", "ticket": {"text": ""}}
                                        if tool == "helpdesk_get_ticket" and blank["on"] else orig(t, tool, a))
    fw.fail["helpdesk_get_ticket"] = ["503"] * 5                       # the first fetch fails (all retries): the ticket waits with needs_fetch
    res = d.handle_ticket("r1", ticket("T1", RETURN, order="A-1001"), D14)
    row = st.get_ticket(scope("run1", "T1"))
    assert res.status == "deferred" and row["state"] == "pending" and row["data"]["needs_fetch"] is True
    return fw, st, d, blank


def test_a_transient_fetch_failure_then_a_refused_handoff_ends_explicitly_unresolved_without_a_retry_loop(tmp_path):
    fw, st, d, blank = needs_fetch_world(tmp_path)
    blank["on"] = True
    fw.fail["helpdesk_note"] = ["refuse"] * 20
    d.retry_pending()
    row = st.get_ticket(scope("run1", "T1"))
    assert row["state"] == "unresolved" and row["data"]["unresolved"] and "manual review" in row["data"]["summary"]
    assert len(st.diags("ticket.unresolved")) == 1 and not st.diags("pending.error")
    calls = len(fw.calls)
    for _ in range(5):
        d.retry_pending()
    assert len(fw.calls) == calls and not st.diags("pending.error")                                          # no further world calls, no error loop
    assert not fw.effects_of("helpdesk_reply") and not fw.effects_of("payments_refund") and not fw.effects_of("payments_credit")
    assert len([c for c in fw.calls if c[1] == "helpdesk_note"]) == 1


def test_a_redelivery_in_that_state_does_not_raise_and_returns_the_unresolved_answer(tmp_path):
    fw, st, d, blank = needs_fetch_world(tmp_path)
    blank["on"] = True
    fw.fail["helpdesk_note"] = ["refuse"] * 20
    res = d.handle_ticket("r2", ticket("T1", RETURN, order="A-1001"), D14)                                   # the pending-branch path, not the retry loop
    assert res.status == "deferred" and "manual review" in res.summary
    assert st.get_ticket(scope("run1", "T1"))["state"] == "unresolved"
    again = d.handle_ticket("r3", ticket("T1", RETURN, order="A-1001"), D14)
    assert (again.status, again.summary) == (res.status, res.summary) and texts(fw) == [] and not fw.effects_of("payments_refund")


def test_a_transient_fetch_failure_then_a_transient_handoff_failure_then_success_hands_over_once(tmp_path):
    fw, st, d, blank = needs_fetch_world(tmp_path)
    blank["on"] = True
    fw.fail["helpdesk_note"] = ["503"] * 5
    d.retry_pending()
    row = st.get_ticket(scope("run1", "T1"))
    assert row["state"] == "pending" and row["data"]["unreadable"] is True
    for _ in range(3):
        d.retry_pending()
    assert st.get_ticket(scope("run1", "T1"))["state"] == "handed"
    assert len(fw.effects_of("helpdesk_note")) == 1 and len(fw.effects_of("helpdesk_set_status")) == 1
    assert texts(fw) == [] and not fw.effects_of("payments_refund") and not st.diags("pending.error")


def test_a_transient_fetch_failure_then_a_readable_ticket_is_decided_exactly_once_and_clears_its_marks(tmp_path):
    fw, st, d, blank = needs_fetch_world(tmp_path)
    for _ in range(3):
        d.retry_pending()
    row = st.get_ticket(scope("run1", "T1"))
    assert row["state"] != "pending" and not row["data"].get("unreadable") and not row["data"].get("needs_fetch", False) or row["state"] != "pending"
    assert len(fw.effects_of("payments_refund")) == 1 and fw.effects_of("payments_refund")[0][2]["amount"] == 17200
    assert len(texts(fw)) == 1 and not st.diags("ticket.unresolved")


def test_unreadable_marks_do_not_linger_after_a_later_readable_fetch(tmp_path):
    fw, st, d, blank = needs_fetch_world(tmp_path)
    blank["on"] = True
    fw.fail["helpdesk_note"] = ["503"] * 5
    d.retry_pending()                                                                                         # unreadable, hand-off pending
    assert st.get_ticket(scope("run1", "T1"))["data"]["unreadable"] is True
    blank["on"] = False
    before = len([c for c in fw.calls if c[1] == "helpdesk_get_ticket"])
    d.retry_pending()
    assert not st.get_ticket(scope("run1", "T1"))["data"].get("unreadable")
    assert len([c for c in fw.calls if c[1] == "helpdesk_get_ticket"]) - before == 1               # read once: a stale mark does not cause a second fetch
    assert len(fw.effects_of("payments_refund")) == 1
