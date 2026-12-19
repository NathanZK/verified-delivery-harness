"""Earlier client answers become evidence rules; the operator reference is context that discovery and the builder see but can never quote."""
import json

import pytest

from harness.core import Core
from harness.discovery import Discovery
from harness.requirements import freeze, release_scope, render_record, retire, rules_from, superseded
from tests.test_discovery_adaptive import DEnv
from harness.product import DiscoveredProduct
from tests.test_requirements_rules import model

QUOTE = "Never swap a meal into one that contains a declared allergen."
NOTE = "Operator note: the policy page is out of date."


def test_carried_answers_become_rules_and_the_reference_reaches_both_stages(tmp_path):
    (tmp_path / "carried.json").write_text(json.dumps([{"who": "Declan", "quote": QUOTE}]))
    (tmp_path / "ref.md").write_text(NOTE)
    specs, m = [], model()

    class Stub:
        def run(self, spec, run_id=None, resume=False):
            specs.append(spec)
            return {"state": "failed", "reason": "verdict_failed", "release": None, "run_id": "r1", "evidence_path": None}
    env = DEnv(tmp_path, m)
    env.cfg.carried_answers_file, env.cfg.reference_file = str(tmp_path / "carried.json"), str(tmp_path / "ref.md")
    env.core = Core(env.cfg, env.store, DiscoveredProduct(), world_factory=env._factory, commit_fn=lambda: "abc1234", pipeline=Stub(), model=m)
    env.fw.people = [{"id": "tomas", "name": "T"}]
    env.order("o1", "run1", request_text="Build a desk."); env.wait("o1", "failed")

    spec = specs[0]
    assert spec["rules"]["E-1"] == QUOTE and QUOTE in spec["inputs"].evidence["E-1"] and "E-1" in spec["inputs"].high_risk
    assert NOTE in spec["brief"] and m.prompts[0]["reference"] == NOTE and NOTE not in m.prompts[0]["brief"]


@pytest.mark.parametrize("content", [None, "not json", "[]", '[{"who": "x", "quote": ""}]'])
def test_a_named_but_unusable_file_refuses_to_start(tmp_path, content):
    if content is not None:
        (tmp_path / "carried.json").write_text(content)
    env = DEnv(tmp_path, model())
    env.cfg.carried_answers_file = str(tmp_path / "carried.json")
    with pytest.raises(Exception):
        Core(env.cfg, env.store, DiscoveredProduct(), world_factory=env._factory, commit_fn=lambda: "abc1234", model=model())


def item(iid, quote, ref="a1", kind="confirmed", **kw):
    return {"id": iid, "kind": kind, "text": quote, "sources": [{"ref": ref, "quote": quote}], **kw}


def test_only_client_confirmed_rules_block_and_listed_statements_are_deferred_as_limitations():
    record = freeze({"status": "complete", "items": [
        item("carried-1", QUOTE, "d1"), item("new", "Refunds above 50 wait for a person."), item("wish", "change addresses", "brief"),
        item("guess", "Encrypt photos.", kind="derived", triggers=["new"])]})
    scoped = release_scope(record, [QUOTE, "Customers write to us to skip, pause, cancel, change addresses."])
    assert set(rules_from(scoped).values()) == {QUOTE, "Refunds above 50 wait for a person."}       # a carried answer is never deferred
    why = {r["id"]: r["why_no_rule"] for r in scoped["requirements"]}
    assert why["wish"].startswith("deferred") and why["guess"].startswith("unconfirmed")


OLD = {"id": "carried-1", "who": "Declan", "quote": "Tuesday boxes close Sunday 18:00."}


@pytest.mark.parametrize("persona, answer, replaced", [
    ("declan", "That has changed: Tuesday boxes close Saturday 12:00 now.", True),
    ("aoife", "That has changed: Tuesday boxes close Saturday 12:00 now.", False),      # not the person who gave the earlier answer
    ("declan", "Tuesday boxes close Saturday 12:00.", False),                           # no explicit change: both stay and block
    ("declan", "That has changed: we use a new courier now.", False),                   # another subject
])
def test_a_new_answer_replaces_a_carried_one_only_when_the_same_person_says_it_changed(persona, answer, replaced):
    new = item("n1", answer, replaces=["carried-1"])
    turns = [{"n": 1, "persona_id": persona, "answer": answer}]
    assert (superseded([OLD], [new], turns) == {"carried-1"}) is replaced


def test_the_model_sees_earlier_answers_and_its_replacement_claim_is_kept():
    d = Discovery(None, None, "", [], earlier=[OLD])
    d.turns = [{"persona_id": "declan", "answer": "That has changed to Saturday.", "question": "q", "unknown_id": "u"}]
    d._apply([{"id": "n1", "kind": "confirmed", "text": "Saturday", "sources": [{"ref": "a1", "quote": "changed to Saturday"}], "replaces": ["carried-1", "x"]}])
    assert d.items["n1"]["replaces"] == ["carried-1"]
    assert json.loads(d._prompt(""))["earlier_answers"]["answers"] == [OLD]


def test_a_detail_the_client_never_said_does_not_become_mandatory():
    said = "Large refunds wait for a person."
    record = freeze({"status": "complete", "items": [item("a", said) | {"text": "Refunds above 50 wait for a person."}, item("b", "Keep 30 days of history.")]})
    scoped = release_scope(record, [])
    rules = {r["id"]: r for r in scoped["requirements"]}
    assert rules["a"]["rule_text"].startswith("Refunds above 50 wait for a person.") and said in rules["a"]["rule_text"]     # the obligation stays
    assert "unconfirmed" in rules["a"]["rule_text"] and "unconfirmed" in render_record(scoped)
    assert rules["b"]["rule_text"] == "Keep 30 days of history." and not rules["b"]["note"]


@pytest.mark.parametrize("said, text, doubtful", [("Refunds wait seven days.", "Refunds wait thirty days.", True), ("Refunds wait seven days.", "Refunds wait 7 days.", False)])
def test_figures_written_in_words_are_compared_too(said, text, doubtful):
    record = freeze({"status": "complete", "items": [item("a", said) | {"text": text}]})
    assert ("unconfirmed" in release_scope(record, [])["requirements"][0]["rule_text"]) is doubtful


def test_a_fragment_of_a_listed_statement_is_deferred_only_when_it_comes_from_the_brief():
    listed = ["Customers write to swap a meal, skip or pause."]
    record = freeze({"status": "complete", "items": [item("answer", "swap a meal") | {"text": "Check allergens before any swap."},
                                                     item("brief", "skip or pause", "brief"), item("whole", listed[0])]})
    assert [r["rule_id"] is None for r in release_scope(record, listed)["requirements"]] == [False, True, True]


@pytest.mark.parametrize("answer, quote", [
    ("Nothing has changed: never swap a meal with a listed allergen.", None),
    ("We replace a spoiled meal with credit. Never swap in a listed allergen.", None),
    ("Nothing about how we swap a meal for allergies has changed.", None),
    ("The meal swap rule hasn't changed to anything else.", None),
    ("Instead of cash we send credit. A meal swap request is handled by operations.", None),
    ("The courier has changed. Never swap a meal with a listed allergen.", "Never swap a meal with a listed allergen."),   # the change is not in the quote
])
def test_an_answer_that_does_not_state_a_change_keeps_the_carried_safeguard(answer, quote):
    carried = {"id": "carried-1", "who": "Declan", "quote": "Never swap in a meal containing a listed allergen."}
    new = item("n1", quote or answer, replaces=["carried-1"])
    assert superseded([carried], [new], [{"n": 1, "persona_id": "declan", "answer": answer}]) == set()


def test_a_replaced_answer_stays_on_record_without_a_rule():
    record = freeze({"status": "complete", "items": [item("carried-1", QUOTE, "d1")]})
    (r,) = retire(record, {"carried-1"})["requirements"]
    assert r["rule_id"] is None and "replaced" in r["why_no_rule"]


def test_a_replacement_reusing_the_carried_id_does_not_delete_both():
    d = Discovery(None, None, "", [], earlier=[OLD])
    d.turns = [{"persona_id": "declan", "answer": "That has changed: Tuesday boxes close Saturday.", "question": "q", "unknown_id": "u"}]
    d._apply([{"id": "carried-1", "kind": "confirmed", "text": "Saturday", "sources": [{"ref": "a1", "quote": "Tuesday boxes close Saturday"}], "replaces": ["carried-1"]}])
    assert list(d.items) == ["new-carried-1"] and d.items["new-carried-1"]["replaces"] == ["carried-1"]
