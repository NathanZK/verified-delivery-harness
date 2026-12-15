"""Fixes after the adversarial review: reader acceptances, hand-offs, duplicate approvals, synthetic guard, practice."""
import pytest

from harness.halden.reader import read_text
from harness.store import scope
from tests.fakes import FakeWorld
from tests.test_adversarial_probe import D14, E, amounts, money  # noqa: F401  (E is a fixture)
from tests.fakes import ticket
from tests.test_pipeline_interim import Env, REAL, SYN


@pytest.mark.parametrize("t,credit,exch", [("Store credit please.", True, False), ("Yes, the exchange.", False, True),
                                           ("credit is fine", True, False), ("I'll take the exchange", False, True),
                                           ("no store credit, I want cash", False, False),
                                           ("I want a refund, not credit.", False, False)])
def test_reader_plain_acceptances_and_refusals(t, credit, exch):
    f = read_text(t)
    assert (f.accepts_credit, f.accepts_exchange) == (credit, exch)


def test_unrecognised_offer_reply_is_handed_with_a_note(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T3", "Order A-1003. Never worn.", order="A-1003"), D14)
    d.handle_ticket("r2", ticket("T3", "no store credit, I want cash", order="A-1003"), D14)
    assert money(fw) == [] and fw.effects_of("helpdesk_set_status")[-1][2]["status"] == "with_person"
    assert any("could not tell which option" in e[2]["body"] for e in fw.effects_of("helpdesk_note"))
    assert st.get_ticket(scope("run1", "T3"))["state"] == "handed"


def test_resume_followup_is_cleared_once_finished(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T3", "Order A-1003. Never worn.", order="A-1003"), D14)
    d.handle_ticket("r2", ticket("T3", "I'll take the store credit.", order="A-1003"), D14)
    row = st.get_ticket(scope("run1", "T3"))
    assert row["state"] == "decided" and "resume_followup" not in row["data"]


def test_duplicate_approval_same_amount_after_payment_is_silent(E):
    fw, st, d = E
    d.handle_ticket("r1", ticket("T2", "Order A-1002. Unused.", order="A-1002"), D14)
    assert d.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": 41200}) == "executed"
    n = len(fw.effects)
    assert d.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": 41200}) == "duplicate"
    assert d.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": 4120}) == "conflict"
    assert len(fw.effects) == n and st.diags("approval.duplicate_conflict")


def test_orphan_conflict_is_diagnosed_and_first_kept(E):
    fw, st, d = E
    d.handle_approval({"approval_id": "AP1", "decision": "approved", "amount": 41200})
    d.handle_approval({"approval_id": "AP1", "decision": "rejected", "amount": 1})
    assert st.diags("approval.orphan_conflict")
    assert st.pop_orphan_decision(scope("run1", "AP1")) == ("approved", "41200")


def _ids_only(fw, tid, text=None):
    if text is not None:
        fw.tickets[tid] = {"text": text, "order": "A-1008"}
    return {"ticket_id": tid, "order_id": "A-1008"}


def test_refused_ticket_fetch_hands_to_a_person_and_moves_no_money(E):
    fw, st, d = E
    fw.fail["helpdesk_get_ticket"] = ["refuse"]
    r = d.handle_ticket("r1", _ids_only(fw, "T8", "Order A-1008. The stove burned my hand."), D14)
    assert r.status == "handled" and money(fw) == []
    assert fw.effects_of("helpdesk_set_status")[-1][2]["status"] == "with_person"
    assert not any("which item" in e[2].get("body", "") for e in fw.effects_of("helpdesk_reply"))
    assert any("ticket text unavailable" in e[2]["body"] for e in fw.effects_of("helpdesk_note"))


def test_empty_fetched_text_hands_to_a_person(E):
    fw, st, d = E
    r = d.handle_ticket("r1", _ids_only(fw, "T8", ""), D14)
    assert r.status == "handled" and fw.effects_of("helpdesk_reply") == []
    assert fw.effects_of("helpdesk_set_status")[-1][2]["status"] == "with_person"


def test_synthetic_order_on_a_real_run_is_queued_with_no_world_calls(tmp_path):
    env = Env(tmp_path)
    env.live("o1", "run1")
    n = len(env.fw.calls)
    env.order("s9", "run1", world=SYN, product_id="P-syn")
    st = env.core.order_status("s9")
    assert st["state"] == "queued" and env.store.kv_get("synthetic_order:s9") and not env.store.kv_get("synthetic:run1")
    assert len(env.fw.calls) == n


def test_practice_approval_not_exercised_when_a_required_field_has_no_real_value(tmp_path):
    fw = FakeWorld(); fw.approval_requires_ticket = True
    env = Env(tmp_path, fw=fw)
    env.live()
    assert env.calls("teamchat_request_approval") == []
    obs = env.store.kv_get("practice:o1")["observed"]
    assert obs["approval"] == "not exercised (requires ticket_id)"


def test_practice_approval_refusal_blocks_the_build_with_its_reason(tmp_path):
    env = Env(tmp_path)
    env.fw.fail["teamchat_request_approval"] = ["refuse"]
    env.order("o1", "run1")
    st = env.wait("o1", "failed")
    assert "practice approval refused" in st["note"] or "practice check failed" in st["note"]
    assert env.store.kv_get("practice:o1")["required_failures"][0].startswith("practice approval refused: Refused")


def test_tools_list_failure_is_a_required_failure(tmp_path):
    env = Env(tmp_path)
    env.fw.fail["__list_tools__"] = ["refuse"]
    env.order("o1", "run1")
    env.wait("o1", "failed")
    assert env.store.kv_get("practice:o1")["required_failures"] == ["tools/list unavailable; nothing verified"]


@pytest.mark.parametrize("text", ["exchange is not ok", "The credit won't work for me", "store credit is not acceptable"])
def test_option_named_then_refused_is_not_acceptance(text):
    from harness.halden.reader import read_text
    f = read_text(text)
    assert not f.accepts_credit and not f.accepts_exchange
