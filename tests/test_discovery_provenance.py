"""T2: provenance rules of the ledger (issue #22): an inference is never stored as a client statement, a derived item needs trigger facts,
a delegation needs words that delegate, evidence needs a supplied document. Models are fakes; no network."""
from harness.discovery import MAX_ITEMS, Discovery, render
from harness.requirements import klass
from tests.test_discovery_adaptive import Model, PEOPLE, ask, stop

BRIEF = "Build a desk that handles returns. Returns are accepted within 14 days of purchase."
Q14 = "accepted within 14 days"


def disc(updates, answer="Please just go ahead, you decide the format of the receipt.", documents=(), model=None, **kw):
    """One turn: record `updates`, ask one question (so a1 exists), then stop."""
    steps = iter([{"updates": [{"id": "u0", "kind": "unresolved", "text": "receipt format"}], "next": ask("p-fin", "What receipt format?", "u0")},
                  {"updates": updates, "next": stop("done")}])
    d = Discovery(model or Model(lambda p: next(steps)), lambda pid, q: answer, BRIEF, PEOPLE, max_questions=3, sleep=lambda s: None, coverage_required=False,
                  documents=documents, **kw)
    res = d.run()
    return {i["id"]: i for i in res["items"]}, d


def conf(cid, text, ref="brief", quote=Q14):
    return {"id": cid, "kind": "confirmed", "text": text, "sources": [{"ref": ref, "quote": quote}]}


def test_a_derived_item_needs_a_confirmed_trigger_and_otherwise_is_unresolved():
    items, _ = disc([conf("c1", "Returns are accepted within 14 days."),
                     {"id": "d1", "kind": "derived", "text": "Reject a return after day 14.", "triggers": ["c1"], "type": "rule"},
                     {"id": "d2", "kind": "derived", "text": "Keep an audit trail.", "triggers": []},
                     {"id": "d3", "kind": "derived", "text": "Encrypt data.", "triggers": ["nope"]},
                     {"id": "a1", "kind": "assumption", "text": "A guess."},
                     {"id": "d4", "kind": "derived", "text": "Based on a guess.", "triggers": ["a1"]}])
    assert items["d1"]["kind"] == "derived" and items["d1"]["triggers"] == ["c1"] and items["d1"]["needs_client_decision"] is False
    for bad in ("d2", "d3", "d4"):
        assert items[bad]["kind"] == "unresolved" and "no trigger fact" in items[bad]["note"] and klass(items[bad]) == "unresolved"


def test_a_derived_item_loses_its_ground_when_its_trigger_is_demoted():
    canned = "Refund what the customer asks for, up to what they paid."
    steps = iter([{"updates": [{"id": "u0", "kind": "unresolved", "text": "limit"}], "next": ask("p-fin", "What is the limit?", "u0")},
                  {"updates": [{"id": "c1", "kind": "confirmed", "text": "Refund up to what they paid", "sources": [{"ref": "a1", "quote": "up to what they paid"}]},
                               {"id": "d1", "kind": "derived", "text": "Cap refunds at the paid amount.", "triggers": ["c1"]}],
                   "next": ask("p-ops", "And the time window?", "u0")},
                  {"updates": [], "next": stop("done")}])
    items, _ = disc([], answer=canned, model=Model(lambda p: next(steps)))
    assert items["c1"]["kind"] == "assumption"                            # its only evidence was a canned answer given to two questions
    assert items["d1"]["kind"] == "unresolved" and "trigger lost" in items["d1"]["note"]


def test_a_delegation_needs_a_verified_quote_that_delegates():
    items, _ = disc([{"id": "g1", "kind": "delegated", "text": "The factory decides the receipt format.",
                      "sources": [{"ref": "a1", "quote": "you decide the format of the receipt"}], "type": "constraint"},
                     {"id": "g2", "kind": "delegated", "text": "Factory picks the colour.", "sources": [{"ref": "a1", "quote": "Please just go ahead"}]},
                     {"id": "g3", "kind": "delegated", "text": "Factory picks the font.", "sources": [{"ref": "a1", "quote": "you decide the font entirely"}]},
                     {"id": "g4", "kind": "delegated", "text": "Factory picks the sound."}])
    assert items["g1"]["kind"] == "delegated" and items["g1"]["decided_by"] == "factory" and items["g1"]["sources"][0]["ref"] == "a1"
    for bad in ("g2", "g3", "g4"):
        assert items[bad]["kind"] == "assumption" and not items[bad]["sources"]


def test_an_inferred_item_cannot_be_stored_as_client_stated():
    items, _ = disc([conf("x1", "Refunds are never allowed after 30 days.", quote="never allowed after 30 days"),      # the quote is not in the brief
                     conf("x2", "Refunds are issued by bank transfer.", quote=Q14),                                    # a real quote that does not say it
                     conf("x3", "There is no limit on the amount.", quote=Q14),                                        # a negative claim from a positive quote
                     conf("x4", "Returns are accepted within 14 days.")])
    assert items["x1"]["kind"] == "assumption" and not items["x1"]["sources"]
    assert items["x2"]["kind"] == "assumption" and items["x3"]["kind"] == "unresolved"
    assert items["x4"]["kind"] == "confirmed" and klass(items["x4"]) == "client_stated"


def test_evidence_needs_a_supplied_document_and_a_quote_found_in_it():
    doc = "Policy 4.2: a refund above 500 requires a manager's signature."
    items, _ = disc([conf("e1", "A refund above 500 requires a manager's signature.", ref="d1", quote="refund above 500 requires a manager's signature"),
                     conf("e2", "Refunds need two signatures.", ref="d1", quote="needs two signatures here"),
                     conf("e3", "A refund above 500 requires a manager's signature.", ref="d2", quote="refund above 500 requires a manager's signature")],
                    documents=(doc,))
    assert items["e1"]["kind"] == "confirmed" and klass(items["e1"]) == "evidence"
    assert items["e2"]["kind"] == "assumption" and items["e3"]["kind"] == "assumption"           # wrong quote; a document that was never supplied
    none, _ = disc([conf("e1", "A refund above 500 requires a manager's signature.", ref="d1", quote="refund above 500 requires a manager's signature")])
    assert none["e1"]["kind"] == "assumption"                                                    # no documents supplied at all


def test_new_kinds_render_and_the_item_cap_is_reported_not_silent():
    items, d = disc([{"id": "g1", "kind": "delegated", "text": "The factory decides the receipt.", "sources": [{"ref": "a1", "quote": "you decide the format"}]},
                     conf("c1", "Returns are accepted within 14 days."),
                     {"id": "d1", "kind": "derived", "text": "Reject a late return.", "triggers": ["c1"]}])
    for k in range(0, MAX_ITEMS, 10):                                   # _apply takes at most 20 updates per model reply
        d._apply([{"id": f"f{n}", "kind": "unresolved", "text": f"filler {n}"} for n in range(k, k + 10)])
    assert len(d.items) == MAX_ITEMS and {"stage": "ledger", "reason": "item_cap"} in d.stage_errors
    text = render({"status": "complete", "items": list(items.values())})
    assert "## Derived by engineering" in text and "triggered by: c1" in text and "## Delegated to the factory" in text
    assert "## Derived by engineering" not in render({"status": "complete", "items": [i for i in items.values() if i["kind"] == "confirmed"]})


def test_an_old_persisted_ledger_loads_and_is_saved_with_the_new_fields():
    saved = []
    old = {"items": [{"id": "c1", "kind": "confirmed", "text": "t", "sources": [{"ref": "brief", "quote": Q14}]}], "turns": []}
    d = Discovery(Model(lambda p: {"updates": [], "next": stop("done")}), lambda *a: "x", BRIEF, PEOPLE, max_questions=2, sleep=lambda s: None,
                  coverage_required=False, state=old, save=saved.append)
    d.run()
    assert saved[-1]["stages_done"] == [] and saved[-1]["stage_errors"] == [] and saved[-1]["items"][0]["id"] == "c1"


def test_a_document_quote_before_any_question_is_judged_without_looking_for_an_answer():
    steps = iter([{"updates": [conf("e1", "A refund above 500 requires a manager's signature.", ref="d1", quote="refund above 500 requires a manager's signature")],
                   "next": stop("done")}])
    d = Discovery(Model(lambda p: next(steps)), lambda *a: "x", BRIEF, PEOPLE, max_questions=3, sleep=lambda s: None, coverage_required=False,
                  documents=("Policy 4.2: a refund above 500 requires a manager's signature.",))
    res = d.run()
    assert {i["id"]: i["kind"] for i in res["items"]}["e1"] == "confirmed" and res["status"] == "complete"


def test_an_open_question_cannot_be_closed_by_relabelling_it_derived_or_delegated():
    items, _ = disc([conf("c1", "Returns are accepted within 14 days."),
                     {"id": "u9", "kind": "unresolved", "text": "who pays return shipping"}, {"id": "u8", "kind": "unresolved", "text": "refund method"}])
    d_items, d = disc([conf("c1", "Returns are accepted within 14 days."), {"id": "u9", "kind": "unresolved", "text": "who pays return shipping"}, {"id": "u8", "kind": "unresolved", "text": "refund method"},
                       {"id": "u9", "kind": "delegated", "text": "The factory decides shipping.", "sources": [{"ref": "a1", "quote": "you decide the format"}]},
                       {"id": "u8", "kind": "derived", "text": "Refunds are store credit.", "triggers": ["c1"]}])
    assert d_items["u9"]["kind"] == "unresolved" and d_items["u8"]["kind"] == "unresolved" and not d_items["u9"].get("decided_by")
