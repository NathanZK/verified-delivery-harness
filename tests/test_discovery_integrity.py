"""Evidence integrity of the discovery ledger, reproduced from Factory run 01a27f04 (a stub persona that gave canned answers).
Models and the world are fakes; no network."""
import json

import pytest

from harness.discovery import Discovery, render
from tests.test_discovery_adaptive import Model, ask, stop, unk

BRIEF = "Build an app that refunds what each ticket asks for and tells the customer."
SAM = [{"id": "sam", "name": "Sam", "role": "it-engineer"}]
CANNED = "Refund what the customer asks for, up to what they paid."
QUOTE = "up to what they paid"
COVER = [{"area": "A", "status": "unresolved", "item_id": "u1", "note": ""},
         {"area": "B", "status": "not_applicable", "item_id": None, "note": "not part of this brief at all"},
         {"area": "C", "status": "not_applicable", "item_id": None, "note": "not part of this brief at all"}]


def run(steps, answer=CANNED, brief=BRIEF):
    """steps: model replies in order; the last one repeats. answer: text or fn(question)."""
    it = iter(steps)
    last = {}

    def fn(p):
        nonlocal last
        last = next(it, last)
        return last
    d = Discovery(Model(fn), (lambda pid, q: answer(q) if callable(answer) else answer), brief, SAM, max_questions=5,
                  sleep=lambda s: None, coverage_required=False)
    res = d.run()
    return res, {i["id"]: i for i in res["items"]}


def first(unknown, text, uid="u1"):
    return {"updates": [{"id": uid, "kind": "unresolved", "text": text}], "next": ask("sam", f"What about {text}?", uid)}


def claim(cid, text, resolves=(), quote=QUOTE):
    u = {"id": cid, "kind": "confirmed", "text": text, "sources": [{"ref": "a1", "quote": quote}], "resolves": list(resolves)}
    return {"updates": [u], "next": stop("done")}


def test_a_quote_cannot_be_used_to_claim_that_no_limit_exists():
    res, items = run([first(0, "maximum refund or approval limit", "u4"),
                      claim("c4", "No maximum refund limit or approval threshold is defined.", ["u4"])],
                     answer="Refund what the customer asks for, up to what they paid.")
    assert items["c4"]["kind"] != "confirmed" and not items["c4"]["sources"]
    assert items["u4"]["kind"] == "unresolved" and "supersedes" not in items["c4"]


def test_a_comment_about_the_interview_is_never_confirmed():
    res, items = run([first(0, "ticket system"), claim("u5", "Sam did not provide a valid answer, so we must stop.", quote="we use Zendesk for all tickets")],
                     answer="Zendesk, we use Zendesk for all tickets.")
    assert not any(i["kind"] == "confirmed" and "Sam" in i["text"] for i in res["items"])
    assert items["u1"]["kind"] == "unresolved"


def test_an_unsupported_confirmation_does_not_close_the_open_requirement():
    res, items = run([first(0, "which payment gateway executes refunds", "u2"), claim("c3", "The payment gateway is Stripe.", ["u2"])])
    assert items["u2"]["kind"] == "unresolved"
    assert items["c3"]["kind"] != "confirmed" and "supersedes" not in items["c3"]


def test_a_confirmation_that_only_cites_an_uninformative_answer_is_reopened_at_the_end():
    # the answer looked fine when it was cited; it turned out to be the same text given to a different question
    cite = {"id": "c3", "kind": "confirmed", "text": "Refund up to what they paid", "sources": [{"ref": "a1", "quote": QUOTE}], "resolves": ["u2"]}
    res, items = run([first(0, "payment gateway", "u2"),
                      {"updates": [cite, unk("u3", "notification channel")], "next": ask("sam", "Which channel tells the customer?", "u3")}, {"updates": [], "next": stop()}])
    assert items["c3"]["kind"] != "confirmed" and items["u2"]["kind"] == "unresolved" and "supersedes" not in items["c3"]


LIMIT = "The credit limit is 5000 cents: a credit of at most 5000 cents is made."


@pytest.mark.parametrize("first_question, kind", [("What is the credit limit?", "confirmed"),     # on topic: the later repeat changes nothing
                                                  ("Which channel tells the customer?", "assumption")])   # off topic: still a canned reply
def test_a_later_verbatim_repeat_only_discards_an_answer_that_was_off_topic(first_question, kind):
    cite = lambda i, n: {"id": i, "kind": "confirmed", "text": "The credit limit is 5000 cents", "sources": [{"ref": f"a{n}", "quote": LIMIT}]}
    res, items = run([first(0, first_question), {"updates": [cite("c1", 1)], "next": ask("sam", "How is a malformed payload handled?", "u1")},
                      {"updates": [cite("c2", 2)], "next": stop()}], answer=LIMIT)
    assert items["c1"]["kind"] == kind
    assert items["c2"]["kind"] != "confirmed"                  # the repeat itself is never evidence


def test_unanswered_requirements_stay_in_the_unresolved_ledger():
    # the model turns its open items into guesses after asking; the ledger and the coverage must still agree they are unknown
    steps = [first(0, "ticket source"),
             {"updates": [{"id": "u1", "kind": "assumption", "text": "Tickets arrive by email"}], "next": ask("sam", "Which helpdesk?", "u1")},
             {"updates": [{"id": "u1", "kind": "assumption", "text": "Tickets arrive by email"}], "next": {"action": "stop", "reason": "done", "coverage": COVER}}]
    res, items = run(steps, answer=lambda q: "This is a quick check of your harness. Ask me anything.")
    assert items["u1"]["kind"] == "unresolved"
    assert any(c["status"] == "unresolved" for c in res["coverage"]) and any(i["kind"] == "unresolved" for i in res["items"])
    assert "Unresolved (DEFAULT applies)\n- DEFAULT: Tickets arrive by email" in render(res)


def test_an_interview_of_canned_answers_is_partial_not_complete():
    steps = [first(0, "ticket source"), {"updates": [], "next": ask("sam", "Which helpdesk system?", "u1")},
             {"updates": [], "next": ask("sam", "How is the customer told?", "u1")},
             {"updates": [], "next": stop("all avenues exhausted")}]
    res, _ = run(steps, answer="This is a quick check of your harness. Ask me anything.")
    assert res["status"] == "partial" and res["informative_answers"] == 0 and res["questions_used"] == 2      # the third rewording is not sent
    assert "all avenues exhausted" in res["stop_reason"]


def test_real_answers_still_complete_and_a_supported_claim_is_still_confirmed():
    steps = [first(0, "ticket source"), {"updates": [{"id": "c1", "kind": "confirmed", "text": "Tickets arrive from Zendesk",
                                                      "sources": [{"ref": "a1", "quote": "we use Zendesk for all tickets"}], "resolves": ["u1"]}], "next": stop()}]
    res, items = run(steps, answer="Zendesk. We use Zendesk for all tickets.")
    assert res["status"] == "complete" and res["informative_answers"] == 1
    assert items["c1"]["kind"] == "confirmed" and "u1" not in items and items["c1"]["supersedes"][0]["id"] == "u1"


def test_a_legitimate_requirement_that_mentions_repeat_refunds_is_not_mistaken_for_interview_commentary():
    steps = [first(0, "refund caps"), {"updates": [{"id": "c1", "kind": "confirmed", "text": "Repeat refunds are capped at the order total",
                                                    "sources": [{"ref": "a1", "quote": "Repeat refunds are capped at the order total"}], "resolves": ["u1"]}], "next": stop()}]
    res, items = run(steps, answer="Repeat refunds are capped at the order total, per customer.")
    assert items["c1"]["kind"] == "confirmed" and "u1" not in items


def test_an_item_that_got_a_usable_answer_is_not_forced_back_to_unresolved():
    steps = [first(0, "ticket source"), {"updates": [{"id": "u1", "kind": "assumption", "text": "Tickets probably come from Zendesk"}], "next": stop()}]
    res, items = run(steps, answer="Probably Zendesk, but ask Rosa to be sure.")
    assert items["u1"]["kind"] == "assumption" and res["status"] == "complete"
