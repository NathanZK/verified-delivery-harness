"""T4: the completeness judgement is computed by the harness from the ledger (issue #22). A run that failed, was partial, degraded, fell back to
fixed questions or skipped a stage can never be `sufficient`."""
import pytest

from harness.discovery import Discovery
from harness.requirements import STAGES, judgement
from tests.test_discovery_adaptive import Model, PEOPLE, ask, stop
from tests.test_discovery_stages import ANSWER, BRIEF, DERIVE, INTERVIEW, OMIT, RECORD, Stages

CONF = {"id": "c1", "kind": "confirmed", "text": "t", "sources": [{"ref": "brief", "quote": "q"}]}
JOURNEY = {"id": "j1", "kind": "confirmed", "type": "journey", "text": "t", "sources": [{"ref": "brief", "quote": "q"}]}
EXC = {"id": "e1", "kind": "confirmed", "type": "exception", "journey": "j1", "text": "t", "sources": [{"ref": "a1", "quote": "q"}]}
COVER = [{"area": "A", "status": "covered", "item_id": "c1", "note": ""}]


def j(items, status="complete", coverage=COVER, errors=(), done=STAGES, **kw):
    return judgement(items, status, coverage, list(errors), list(done), **kw)


def test_sufficient_only_when_everything_ran_and_nothing_is_open():
    r = j([CONF, JOURNEY, EXC])
    assert r["verdict"] == "sufficient" and r["why"] == [] and r["journeys"] == [{"id": "j1", "exceptions": "explored"}] and r["limits"] and r["purpose"]


@pytest.mark.parametrize("items,kw,why", [
    ([CONF, {"id": "u1", "kind": "unresolved", "text": "t"}], {}, "open questions"),
    ([CONF, {"id": "k1", "kind": "conflict", "text": "t"}], {}, "open questions"),
    ([CONF, {"id": "d1", "kind": "derived", "text": "t", "triggers": ["c1"], "needs_client_decision": True}], {}, "decisions pending"),
    ([CONF], {"coverage": [{"area": "A", "status": "unresolved", "item_id": "c1", "note": ""}]}, "unresolved area"),
    ([CONF, JOURNEY], {}, "unexplored journey"),
    ([CONF, JOURNEY, {**EXC, "kind": "assumption"}], {}, "unexplored journey"),
])
def test_an_open_item_decision_area_or_journey_makes_it_insufficient(items, kw, why):
    r = j(items, **kw)
    assert r["verdict"] == "insufficient" and why in r["why"]


@pytest.mark.parametrize("kw", [{"status": "partial"}, {"status": "degraded"}, {"status": "skipped"}, {"errors": [{"stage": "derive", "reason": "x"}]},
                                {"done": ["derive", "omission"]}, {"done": []}, {"coverage": None}, {"fallback": True}])
def test_a_failed_partial_or_degraded_run_is_undetermined_never_sufficient(kw):
    r = j([CONF], **kw)
    assert r["verdict"] == "undetermined" and r["why"]


def test_undetermined_wins_over_insufficient_and_open_questions_are_still_recorded():
    r = j([CONF, {"id": "u1", "kind": "unresolved", "text": "what?"}], status="degraded")
    assert r["verdict"] == "undetermined" and r["open_questions"] == [{"item_id": "u1", "text": "what?"}]


def test_assumptions_and_delegations_alone_do_not_block_sufficient():
    r = j([CONF, {"id": "a1", "kind": "assumption", "text": "t"}, {"id": "g1", "kind": "delegated", "text": "t", "sources": []}])
    assert r["verdict"] == "sufficient"


def test_a_complete_run_with_every_stage_is_judged_by_the_harness_not_the_model():
    cover = [{"area": a, "status": "covered", "item_id": "c1", "note": ""} for a in ("approval", "refund", "exceptions")]
    close = {**INTERVIEW[1]["updates"][0], "resolves": ["u1"]}
    interview = [INTERVIEW[0], {"updates": [close], "next": {"action": "stop", "reason": "done", "coverage": cover, "verdict": "sufficient"}}]
    d = Discovery(Stages(interview, DERIVE, OMIT, RECORD, {"demote": []}), lambda pid, q: "damaged items are refused" if "go wrong" in q else ANSWER, BRIEF, PEOPLE,
                  max_questions=8, sleep=lambda s: None, omission=True)
    res = d.run()
    assert res["judgement"]["verdict"] == "sufficient" and [a["area"] for a in res["judgement"]["areas"]] == ["approval", "refund", "exceptions"]
    # the same run with the verifier failing: the status is untouched, the verdict drops
    d = Discovery(Stages(interview, DERIVE, OMIT, RECORD, "not json"), lambda pid, q: "damaged items are refused" if "go wrong" in q else ANSWER, BRIEF, PEOPLE,
                  max_questions=8, sleep=lambda s: None, omission=True)
    res = d.run()
    assert res["status"] == "complete" and res["judgement"]["verdict"] == "undetermined" and res["judgement"]["stage_errors"]


def test_the_default_path_and_the_fallback_never_claim_sufficient():
    d = Discovery(Model(lambda p: {"updates": [], "next": stop("done")}), lambda *a: ANSWER, BRIEF, PEOPLE, max_questions=3, sleep=lambda s: None, coverage_required=False)
    assert d.run()["judgement"]["verdict"] == "undetermined"                    # stages were not requested
    d = Discovery(Model(lambda p: {"updates": [], "next": stop("done")}), lambda pid, q: f"specific answer to {q}", BRIEF, PEOPLE, max_questions=3, sleep=lambda s: None, coverage_required=False)
    res = d.fallback([("p-fin", "topic", "What is the limit?")], d.run())
    assert res["judgement"]["verdict"] == "undetermined" and res["status"] in ("partial", "degraded")
