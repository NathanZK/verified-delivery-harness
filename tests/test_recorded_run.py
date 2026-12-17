"""T8: the committed scripted discovery run (evidence/discovery-run/) shows every provenance class and cannot drift from the code (issue #22)."""
import json
import os
import sys

from harness.requirements import CLASSES, rules_from, usable

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import record_discovery_run as rec  # noqa: E402

RUN = os.path.join(ROOT, "evidence", "discovery-run")


def test_the_committed_run_shows_all_seven_provenance_classes_a_verdict_and_open_questions():
    r = json.load(open(os.path.join(RUN, "requirements.json")))
    assert usable(r) and set(CLASSES) == {q["class"] for q in r["requirements"]} and len(CLASSES) == 7
    for q in r["requirements"]:                                             # every requirement carries its class and its source or its triggers
        assert q["class"] in ("assumption", "unresolved") or q["sources"] or q["triggers"]
        assert q["class"] != "derived" or all(t in {x["id"] for x in r["requirements"]} for t in q["triggers"])
    j = r["judgement"]
    assert j["verdict"] == "insufficient" and j["open_questions"] and j["decisions_pending"] == ["d2"] and j["stage_errors"] == [] and j["limits"]
    assert set(rules_from(r)) == {"E-1", "C-2", "D-1", "C-3"}                # only checkable classes; open items, the flagged derived item and the disputed j1 have none
    why = {q["id"]: q["why_no_rule"] for q in r["requirements"] if not q["rule_id"]}
    assert why["d2"] == "flagged decision" and why["j1"] == "disputed by k1" and j["disputed_requirements"] == {"j1": ["k1"]}


def test_the_committed_files_are_what_the_code_produces_today():
    r, mold = rec.record()
    assert json.loads(json.dumps(r, sort_keys=True)) == json.load(open(os.path.join(RUN, "requirements.json")))
    assert mold.lstrip() == open(os.path.join(RUN, "mold.md")).read()      # regenerate with: python scripts/record_discovery_run.py
