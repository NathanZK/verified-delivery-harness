"""T5: the frozen requirements record, the rules built from it, and the mold wiring (issue #22). Models, the world and the check-writer are fakes."""
import json
import os

import pytest

from harness import examiner
from harness.product import MAX_RULE_TEXT, MAX_RULES, NullProduct, ProductError, resolve_inputs, rules_digest, validate_rules
from harness.requirements import freeze, render_record, rules_from, usable
from tests.test_discovery_adaptive import DEnv, Model, ask, stop, unk


def conf(i, text, ref="brief", **kw):
    return {"id": i, "kind": "confirmed", "text": text, "sources": [{"ref": ref, "quote": f"quote for {i}"}], **kw}


def result(items, **kw):
    return {"status": "complete", "stop_reason": "x", "items": items, "transcript": [{"n": 1, "answer": "SENTINEL-TRANSCRIPT"}], "stages_done": ["derive", "omission", "verify"],
            "stage_errors": [], "coverage": [], **kw}


ITEMS = [conf("c1", "Returns are accepted within 14 days."), conf("e1", "A refund above 500 needs a signature.", ref="d1"),
         {"id": "d1", "kind": "derived", "text": "Record who signed.", "triggers": ["e1"], "needs_client_decision": False},
         {"id": "d2", "kind": "derived", "text": "Add a second approver.", "triggers": ["e1"], "needs_client_decision": True},
         {"id": "g1", "kind": "delegated", "text": "Factory picks the format.", "sources": [{"ref": "a1", "quote": "you decide"}], "decided_by": "factory"},
         {"id": "a1", "kind": "assumption", "text": "Currency is USD.", "sources": [], "note": "SENTINEL-NOTE"},
         {"id": "u1", "kind": "unresolved", "text": "Who approves?", "sources": []},
         {"id": "k1", "kind": "conflict", "text": "14 or 30 days?", "sources": [{"ref": "brief", "quote": "q"}, {"ref": "a2", "quote": "q"}]},
         conf("c2", "Items must be unused.")]


def test_only_checkable_classes_become_rules_with_class_prefixed_stable_ids():
    rec = freeze(result(ITEMS))
    by = {r["id"]: r for r in rec["requirements"]}
    assert rules_from(rec).keys() == {"C-1", "E-1", "D-1", "C-2"} and by["c2"]["rule_id"] == "C-2" and by["e1"]["rule_id"] == "E-1" and by["d1"]["rule_id"] == "D-1"
    assert 'because: "quote for e1"' in rec["requirements"][2]["rule_text"]                      # the trigger fact travels with the derived rule
    assert {k: by[k]["why_no_rule"] for k in ("d2", "g1", "a1", "u1", "k1")} == {"d2": "flagged decision", "g1": "class not checkable", "a1": "class not checkable",
                                                                                 "u1": "class not checkable", "k1": "class not checkable"}
    assert [by[i]["class"] for i in ("c1", "e1", "d1", "g1", "a1", "u1", "k1")] == ["client_stated", "evidence", "derived", "delegated", "assumption", "unresolved", "conflict"]
    assert by["d2"]["needs_client_decision"] is True and by["g1"]["decided_by"] == "factory"
    assert validate_rules(rules_from(rec)) and usable(rec) and rec["judgement"]["decisions_pending"] == ["d2"]


def test_the_record_is_frozen_identically_across_a_serialisation_round_trip():
    rec = freeze(result(ITEMS))
    again = freeze(json.loads(json.dumps(result(ITEMS))))
    assert rec == again and rules_digest(rules_from(rec)) == rules_digest(rules_from(json.loads(json.dumps(rec))))
    assert freeze({**result(ITEMS), "requirements": "old", "judgement": None}) == rec                 # a stale key is replaced, never merged


def test_more_rules_than_the_cap_and_overlong_text_are_handled_not_refused():
    many = [conf(f"c{n}", f"Rule number {n}.") for n in range(MAX_RULES + 5)]
    rec = freeze(result(many))
    assert len(rules_from(rec)) == MAX_RULES and [r["why_no_rule"] for r in rec["requirements"][-5:]] == ["over rule cap"] * 5
    assert rec["judgement"]["verdict"] == "insufficient" and "over rule cap" in rec["judgement"]["why"]
    long = freeze(result([conf("c1", "x" * 400), {"id": "d1", "kind": "derived", "text": "y" * 400, "triggers": ["c1"]}]))
    assert all(len(t) <= MAX_RULE_TEXT for t in rules_from(long).values()) and validate_rules(rules_from(long))


def test_an_unknown_schema_or_a_junk_record_yields_no_rules():
    rec = freeze(result(ITEMS))
    assert rules_from({**rec, "schema": 99}) == {} and rules_from(None) == {} and rules_from({"schema": 1}) == {} and render_record({**rec, "schema": 99}) == ""
    with pytest.raises(ProductError) as e:
        resolve_inputs(Opting(), "", {"requirements": {**rec, "schema": 99}})
    assert e.value.code == "no_rules"


class Opting(NullProduct):
    def rules(self, brief, findings):
        from harness.requirements import rules_from
        return rules_from((findings or {}).get("requirements"))


class OwnRules(NullProduct):
    def rules(self, brief, findings):
        return {"r1": "its own rule"}


def test_a_product_with_its_own_rules_is_unchanged_and_one_that_opts_in_gets_the_frozen_rules():
    found = {"requirements": freeze(result(ITEMS))}
    assert resolve_inputs(OwnRules(), "b", found).rules == {"r1": "its own rule"} == resolve_inputs(OwnRules(), "b", None).rules
    inputs = resolve_inputs(Opting(), "b", found)
    assert set(inputs.rules) == {"C-1", "E-1", "D-1", "C-2"} and inputs.digest == rules_digest(inputs.rules)


def test_the_mold_section_shows_the_verdict_each_class_and_the_rule_that_checks_it():
    text = render_record(freeze(result(ITEMS)))
    assert text.startswith("\n\n## Requirements record") and "[C-1] client_stated rule: Returns are accepted" in text and "[D-1] derived" in text
    assert "[no rule: flagged decision] derived" in text and "decision pending" in text and "open question u1" in text and "Verdict: insufficient" in text


def test_the_check_writer_gets_rule_text_only_never_the_transcript_or_ledger_notes(tmp_path):
    rules, seen = rules_from(freeze(result(ITEMS))), []

    class Writer:
        def run(self, prompt, workdir, title="x", stop=None):
            seen.append(prompt)
            cases = [{"call": "m:f", "args": [], "expect": 1, "covers": rid} for rid in rules]
            with open(os.path.join(workdir, "checks.json"), "w") as f:
                json.dump({"cases": cases}, f)
            return {"finished": True, "models_used": ["m"]}
    cases, _ = examiner.write_checks(rules, Writer(), scratch=str(tmp_path))
    assert len(cases) == len(rules) and "[C-1] Returns are accepted" in seen[0]
    assert "SENTINEL-TRANSCRIPT" not in seen[0] and "SENTINEL-NOTE" not in seen[0] and "needs_client_decision" not in seen[0] and "Add a second approver" not in seen[0]


def model():
    def fn(p):
        n = len(p["transcript"])
        if n == 0:
            return {"updates": [unk("u1", "limit")], "next": ask("tomas", "What is the limit?", "u1")}
        return {"updates": [{"id": "u1", "kind": "confirmed", "text": "answer from tomas states the limit", "sources": [{"ref": "a1", "quote": "answer from tomas"}]}], "next": stop("done")}
    return Model(fn)


def test_a_resumed_order_gets_the_same_frozen_record_and_its_files_are_written_again(tmp_path):
    env = DEnv(tmp_path, model())
    env.fw.people = [{"id": "tomas", "name": "T"}]
    env.order("o1", "run1", request_text="Build a desk."); env.wait("o1", "live")
    first = env.store.kv_get("discovery:run1:o1")["done"]["requirements"]
    rec_file, mold = tmp_path / "ev" / "requirements" / "o1.json", tmp_path / "ev" / "mold"
    on_disk = json.loads(rec_file.read_text())
    assert on_disk == first and on_disk["schema"] == 1 and on_disk["items"] and on_disk["requirements"][0]["class"] == "client_stated"
    assert "## Requirements record" in (mold / "charge.md").read_text()
    os.remove(rec_file); os.remove(tmp_path / "ev" / "conversations" / "o1.md")
    again = env.core._discover("o1", "run1")                                       # what a restarted worker does with a saved result
    assert again["requirements"] == first and json.loads(rec_file.read_text()) == first and (tmp_path / "ev" / "conversations" / "o1.md").exists()
    assert len(env.fw.effects_of("ask_person")) == 1                               # nothing was asked again


def test_a_result_saved_before_this_change_is_frozen_the_same_way_every_time(tmp_path):
    env = DEnv(tmp_path, model())
    env.fw.people = [{"id": "tomas", "name": "T"}]
    env.order("o1", "run1", request_text="Build a desk."); env.wait("o1", "live")
    saved = env.store.kv_get("discovery:run1:o1")
    old = {k: v for k, v in saved["done"].items() if k != "requirements"}
    env.store.kv_set("discovery:run1:o1", {**saved, "done": old})
    a, b = env.core._discover("o1", "run1"), env.core._discover("o1", "run1")
    assert a["requirements"] == b["requirements"] and usable(a["requirements"])


def test_a_run_with_nothing_checkable_keeps_its_record_and_is_refused_for_having_no_rules(tmp_path):
    def fn(p):
        return {"updates": [unk("u1", "limit")], "next": stop("done")} if p["transcript"] else {"updates": [unk("u1", "limit")], "next": ask("tomas", "What is the limit?", "u1")}
    env = DEnv(tmp_path, Model(fn))
    env.fw.people = [{"id": "tomas", "name": "T"}]
    env.order("o1", "run1", request_text="Build a desk."); env.wait("o1", "live")
    rec = json.loads((tmp_path / "ev" / "requirements" / "o1.json").read_text())
    assert rec["judgement"]["verdict"] != "sufficient" and rec["judgement"]["open_questions"]
    with pytest.raises(ProductError) as e:
        resolve_inputs(Opting(), "", {"requirements": rec})
    assert e.value.code == "no_rules"


def conflicted(**kw):
    """Two requirements, a conflict between their sources, and one undisputed rule."""
    return [conf("w14", "Returns are accepted within 14 days.", ref="brief", **{"sources": [{"ref": "brief", "quote": "accepted within 14 days"}]}),
            conf("w30", "Returns are accepted within 30 days.", ref="a2", **{"sources": [{"ref": "a2", "quote": "Accepted within 30 days here"}]}),
            {"id": "k1", "kind": "conflict", "text": "14 or 30 days?", "sources": [{"ref": "brief", "quote": "accepted within 14 days"}, {"ref": "a2", "quote": "accepted within 30 days here"}], **kw},
            {"id": "dx", "kind": "derived", "text": "Reject a return after the window.", "triggers": ["w30"]},
            conf("ok", "Items must be unused.", sources=[{"ref": "a3", "quote": "items must be unused"}])]


def test_neither_side_of_an_open_conflict_becomes_a_rule_and_undisputed_requirements_still_do():
    rec = freeze(result(conflicted()))
    by = {r["id"]: r for r in rec["requirements"]}
    assert rules_from(rec) == {"C-3": "Items must be unused."}                      # both sides and the derived item resting on one of them are out; the rest is not
    assert by["w14"]["why_no_rule"] == by["w30"]["why_no_rule"] == "disputed by k1" and by["dx"]["why_no_rule"] == "disputed by k1"
    assert by["ok"]["rule_id"] == "C-3" and by["ok"]["disputed_by"] == []
    # the original records and their provenance are kept, and the conflict stays visible
    assert by["w14"]["class"] == "client_stated" and by["w14"]["sources"][0]["quote"] == "accepted within 14 days" and by["w30"]["sources"][0]["ref"] == "a2"
    assert by["k1"]["class"] == "conflict" and len(by["k1"]["sources"]) == 2 and by["w14"]["disputed_by"] == ["k1"]
    jd = rec["judgement"]
    assert jd["verdict"] == "insufficient" and jd["open_questions"][0]["item_id"] == "k1" and jd["disputed_requirements"] == {"w14": ["k1"], "w30": ["k1"], "dx": ["k1"]}
    assert "[no rule: disputed by k1] client_stated" in render_record(rec)


def test_a_conflict_names_the_items_it_disputes_even_when_the_quotes_do_not_match():
    items = [conf("a", "Refunds take 5 days.", sources=[{"ref": "brief", "quote": "refunds are quick"}]), conf("b", "Refunds take 10 days.", sources=[{"ref": "a1", "quote": "ten days it is"}]),
             conf("ok", "Items must be unused."),
             {"id": "k1", "kind": "conflict", "text": "5 or 10 days?", "sources": [{"ref": "brief", "quote": "five-day refunds"}, {"ref": "a1", "quote": "ten days it is"}], "disputes": ["a"]}]
    rec = freeze(result(items))
    assert set(rules_from(rec)) == {"C-3"} and {r["id"] for r in rec["requirements"] if r["disputed_by"]} == {"a", "b"}      # `a` by name, `b` by its shared quote


def test_a_settled_conflict_no_longer_blocks_its_requirements():
    items = conflicted()
    items[2] = {**items[2], "kind": "confirmed", "sources": [{"ref": "a4", "quote": "the window is 30 days"}]}                 # a newer answer settled it
    rec = freeze(result(items))
    assert {"C-1", "C-2", "C-3"} <= set(rules_from(rec)) and rec["judgement"]["disputed_requirements"] == {}


def test_discovery_keeps_only_real_ids_in_a_conflicts_disputes():
    from harness.discovery import Discovery
    d = Discovery(Model(lambda p: {}), lambda *a: "", "Refunds in 5 days. Refunds in 10 days.", [], max_questions=1, sleep=lambda s: None)
    d._apply([conf("a", "Refunds in 5 days", quote="Refunds in 5 days"),
              {"id": "k1", "kind": "conflict", "text": "5 or 10 days", "disputes": ["a", "nope", 7], "sources": [{"ref": "brief", "quote": "Refunds in 5 days"}]}])
    assert d.items["k1"]["kind"] == "unresolved"                                    # one source is not a conflict: unchanged behaviour
    d.turns.append({"persona_id": "p", "question": "q", "unknown_id": "u", "answer": "Refunds in 10 days", "error": None})
    d._apply([{"id": "k2", "kind": "conflict", "text": "5 or 10 days", "disputes": ["a", "nope", 7],
               "sources": [{"ref": "brief", "quote": "Refunds in 5 days"}, {"ref": "a1", "quote": "Refunds in 10 days"}]}])
    assert d.items["k2"]["kind"] == "conflict" and d.items["k2"]["disputes"] == ["a"]
