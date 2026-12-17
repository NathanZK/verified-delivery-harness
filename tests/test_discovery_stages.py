"""T3: derivation, omission and verification stages (issue #22). The models are fakes that answer by stage; no network, no agent."""
import json

import pytest

from harness.discovery import Discovery
from harness.model import ModelError
from harness.requirements import journey_state
from tests.test_discovery_adaptive import PEOPLE, ask, stop

BRIEF = "A customer returns an item within 14 days and gets a refund."
Q = "returns an item within 14 days"
ANSWER = "Refunds above 500 need a manager to sign before they are paid out."


class Stages:
    """Interview replies come from `interview` (one per call, the last repeats); each later stage from its own handler; every call is recorded."""

    def __init__(self, interview, derive=None, omit=None, record=None, verify=None):
        self.interview, self.h, self.calls = list(interview), {"derive": derive, "omit": omit, "record": record, "verify": verify}, []

    def generate(self, system, prompt):
        kind = next((k for k, w in (("derive", "derivation"), ("omit", "omission"), ("record", "recording"), ("verify", "verification")) if w in system), "interview")
        self.calls.append(kind)
        out = self.interview.pop(0) if kind == "interview" and len(self.interview) > 1 else (self.interview[0] if kind == "interview" else self.h[kind])
        out = out(json.loads(prompt)) if callable(out) else out
        if isinstance(out, BaseException):
            raise out
        return out if isinstance(out, str) else json.dumps(out)


J1 = {"id": "j1", "kind": "confirmed", "type": "journey", "text": "A customer returns an item within 14 days and gets a refund", "sources": [{"ref": "brief", "quote": Q}]}
INTERVIEW = [{"updates": [J1, {"id": "u1", "kind": "unresolved", "text": "refund approval"}], "next": ask("p-fin", "Who approves a refund?", "u1")},
             {"updates": [{"id": "c1", "kind": "confirmed", "type": "rule", "text": "Refunds above 500 need a manager to sign",
                           "sources": [{"ref": "a1", "quote": "Refunds above 500 need a manager to sign"}]}], "next": stop("done")}]
DERIVE = {"updates": [{"id": "d1", "kind": "derived", "type": "quality", "text": "Record who signed each large refund.", "triggers": ["c1"], "needs_client_decision": False}]}
OMIT = {"persona_id": "p-ops", "question": "What can go wrong when a customer returns an item?"}
RECORD = {"updates": [{"id": "e1", "kind": "confirmed", "type": "exception", "journey": "j1", "text": "A return of a damaged item is refused",
                       "sources": [{"ref": "a2", "quote": "damaged items are refused"}]}]}


def run(model, cap=8, answer=lambda q: "damaged items are refused" if "go wrong" in q else ANSWER, state=None, **kw):
    d = Discovery(model, lambda pid, q: answer(q), BRIEF, PEOPLE, max_questions=cap, sleep=lambda s: None, coverage_required=False, omission=True, state=state, **kw)
    res = d.run()
    return res, {i["id"]: i for i in res["items"]}, d


def test_all_three_stages_run_and_the_exception_path_is_recorded():
    m = Stages(INTERVIEW, DERIVE, OMIT, RECORD, {"demote": []})
    res, items, _ = run(m)
    assert res["status"] == "complete" and res["stages_done"] == ["derive", "omission", "verify"] and res["stage_errors"] == []
    assert items["d1"]["kind"] == "derived" and items["d1"]["triggers"] == ["c1"]
    assert items["e1"]["kind"] == "confirmed" and journey_state(res["items"], "j1") == "explored"
    assert [t["persona_id"] for t in res["transcript"]] == ["p-fin", "p-ops"] and m.calls[-4:] == ["derive", "omit", "record", "verify"]


def test_a_journey_nobody_asked_about_stays_visibly_unexplored():
    res, items, _ = run(Stages(INTERVIEW, DERIVE, OMIT, {"updates": []}, {"demote": []}))
    assert journey_state(res["items"], "j1") == "unexplored" and items["x-j1"]["kind"] == "unresolved" and items["x-j1"]["journey"] == "j1"
    res, items, _ = run(Stages(INTERVIEW, DERIVE, OMIT, {"updates": [{"id": "n1", "kind": "confirmed", "type": "exception", "journey": "j1", "no_exceptions": True,
                                                                      "text": "There are no exceptions", "sources": [{"ref": "a2", "quote": "damaged items are refused"}]}]}, {"demote": []}),
                        answer=lambda q: "There are no exceptions to this, none." if "go wrong" in q else ANSWER)
    assert journey_state(res["items"], "j1") == "unexplored"            # "no exceptions" with a quote that does not say so is not accepted
    ok = {"updates": [{"id": "n1", "kind": "confirmed", "type": "exception", "journey": "j1", "no_exceptions": True,
                       "text": "There are no exceptions", "sources": [{"ref": "a2", "quote": "no exceptions to this"}]}]}
    res, items, _ = run(Stages(INTERVIEW, DERIVE, OMIT, ok, {"demote": []}), answer=lambda q: "There are no exceptions to this, none." if "go wrong" in q else ANSWER)
    assert journey_state(res["items"], "j1") == "none_confirmed"


@pytest.mark.parametrize("stage,broken,reason", [("derive", {"derive": "not json"}, "invalid_model_output"),
                                                 ("omission", {"omit": ModelError("auth", "no")}, "model_auth"),
                                                 ("verify", {"verify": ModelError("unavailable", "down")}, "model_unavailable")])
def test_a_failed_stage_is_skipped_reported_and_never_changes_the_run_status(stage, broken, reason):
    h = {"derive": DERIVE, "omit": OMIT, "record": RECORD, "verify": {"demote": []}, **broken}
    res, items, _ = run(Stages(INTERVIEW, **h), model_retries=0)
    assert res["status"] == "complete" and {"stage": stage, "reason": reason} in res["stage_errors"] and stage not in res["stages_done"]
    assert len(res["stages_done"]) == 2 and items["c1"]["kind"] == "confirmed"


def test_a_deadline_inside_a_stage_is_a_stage_error():
    t = [0.0]

    def clock():
        return t[0]

    def derive(p):
        t[0] = 10_000
        return DERIVE
    res, _, _ = run(Stages(INTERVIEW, derive, OMIT, RECORD, {"demote": []}), clock=clock, deadline_s=600)
    assert res["status"] == "complete" and res["stages_done"] == ["derive"] and {"stage": "omission", "reason": "deadline"} in res["stage_errors"]


def test_verification_can_only_demote_and_a_later_stage_cannot_rewrite_a_confirmed_item():
    sneaky = {"demote": [{"id": "d1", "reason": "inference"}, {"id": "u1", "reason": "promote me"}, {"id": "nope"}, "junk"], "promote": ["u1"],
              "updates": [{"id": "u1", "kind": "confirmed", "text": "x", "sources": [{"ref": "brief", "quote": Q}]}]}
    derive = {"updates": DERIVE["updates"] + [{"id": "c1", "kind": "derived", "text": "overwritten", "triggers": ["j1"]},
                                              {"id": "z", "kind": "confirmed", "text": "not derived", "sources": [{"ref": "brief", "quote": Q}]}]}
    res, items, _ = run(Stages(INTERVIEW, derive, OMIT, RECORD, sneaky))
    assert items["d1"]["kind"] == "unresolved" and "demoted by verification" in items["d1"]["note"]
    assert items["c1"]["kind"] == "confirmed" and items["c1"]["text"].startswith("Refunds above 500")          # I4
    assert "z" not in items and items["u1"]["kind"] in ("unresolved",) and items["j1"]["kind"] == "confirmed"        # never promoted, never added


def test_verification_demotes_confirmed_and_delegated_and_a_dependent_derived_loses_its_ground():
    v = {"demote": [{"id": "c1", "reason": "quote does not say it"}]}
    res, items, _ = run(Stages(INTERVIEW, DERIVE, OMIT, RECORD, v))
    assert items["c1"]["kind"] == "assumption" and not items["c1"]["sources"]
    assert items["d1"]["kind"] == "unresolved" and "trigger lost" in items["d1"]["note"]


def test_the_exception_questions_come_out_of_a_reserved_share_of_the_question_cap():
    greedy = Stages([{"updates": [J1, {"id": "u1", "kind": "unresolved", "text": "t"}], "next": ask("p-fin", "q1?", "u1")}] +
                    [{"updates": [{"id": f"u{n}", "kind": "unresolved", "text": "t"}], "next": ask("p-fin", f"q{n}?", f"u{n}")} for n in range(2, 12)],
                    DERIVE, OMIT, RECORD, {"demote": []})
    res, _, d = run(greedy, cap=8, answer=lambda q: f"answer to {q} " + ("damaged items are refused" if "go wrong" in q else ANSWER))
    interview = [t for t in res["transcript"] if t["persona_id"] == "p-fin"]
    assert d.cap1 == 6 and len(interview) == 6 and len(res["transcript"]) == 7 and res["questions_used"] <= 8      # 8 - 8//4 for the interview, then one exception question


def test_a_resumed_run_skips_stages_it_already_finished():
    m = Stages(INTERVIEW, DERIVE, OMIT, RECORD, {"demote": []})
    saved = {}
    run(m, save=saved.update)
    m2 = Stages(INTERVIEW, DERIVE, OMIT, RECORD, {"demote": []})
    res, _, _ = run(m2, state=dict(saved))
    assert saved["stages_done"] == ["derive", "omission", "verify"] and not [c for c in m2.calls if c != "interview"] and res["stage_errors"] == []
    assert len(res["transcript"]) == 2                                   # nothing was asked again


def test_stages_are_off_by_default_and_never_run_after_a_degraded_interview():
    d = Discovery(Stages(INTERVIEW, DERIVE, OMIT, RECORD, {"demote": []}), lambda pid, q: ANSWER, BRIEF, PEOPLE, max_questions=8, sleep=lambda s: None, coverage_required=False)
    res = d.run()
    assert res["stages_done"] == [] and d.cap1 == d.cap
    m = Stages([ModelError("auth", "x")], DERIVE, OMIT, RECORD, {"demote": []})
    res, _, _ = run(m, model_retries=0)
    assert res["status"] == "degraded" and res["stages_done"] == [] and "derive" not in m.calls


def test_a_confirmed_exception_that_reuses_the_placeholder_id_is_kept():
    reuse = {"updates": [{**RECORD["updates"][0], "id": "x-j1"}]}
    res, items, _ = run(Stages(INTERVIEW, DERIVE, OMIT, reuse, {"demote": []}))
    assert items["x-j1"]["kind"] == "confirmed" and journey_state(res["items"], "j1") == "explored"


@pytest.mark.parametrize("cap,interview,reserved", [(0, 0, 0), (1, 0, 1), (2, 1, 1), (3, 2, 1), (4, 3, 1), (5, 3, 2), (8, 6, 2), (20, 15, 5), (60, 45, 15)])
def test_the_exception_reserve_is_the_ceiling_of_a_quarter_of_the_cap(cap, interview, reserved):
    d = Discovery(Stages(INTERVIEW), lambda *a: ANSWER, BRIEF, PEOPLE, max_questions=cap, sleep=lambda s: None, omission=True)
    assert (d.cap1, d.cap - d.cap1, d.cap) == (interview, reserved, cap)       # `cap // 4` would reserve 0 for caps 1 to 3: the boundary this pins
    off = Discovery(Stages(INTERVIEW), lambda *a: ANSWER, BRIEF, PEOPLE, max_questions=cap, sleep=lambda s: None)
    assert off.cap1 == off.cap == cap                                          # stages off: the whole budget is the interview's, as before


def test_the_reserve_is_held_back_only_while_a_journey_needs_it():
    many = lambda n: [{"updates": [{"id": f"u{n}", "kind": "unresolved", "text": "t"}], "next": ask("p-fin", f"q{n}?", f"u{n}")} for n in range(1, 12)]
    no_journey = Stages(many(1), DERIVE, OMIT, RECORD, {"demote": []})
    res, _, d = run(no_journey, cap=2, answer=lambda q: f"answer to {q}")
    assert d.cap1 == 1 and len([t for t in res["transcript"] if t["persona_id"] == "p-fin"]) == 2          # nothing to ask about on an exception path: the interview may use the cap
    with_journey = Stages([{"updates": [J1], "next": ask("p-fin", "q0?", "u0")}] + many(1), DERIVE, OMIT, RECORD, {"demote": []})
    res, _, d = run(with_journey, cap=2, answer=lambda q: f"answer to {q}")
    assert d.cap1 == 1 and [t["persona_id"] for t in res["transcript"]] == ["p-fin", "p-ops"]      # one interview question, then the reserved exception question


def test_with_a_cap_of_two_the_reserved_question_goes_to_the_exception_path():
    res, _, d = run(Stages([INTERVIEW[0], {**INTERVIEW[1], "next": ask("p-fin", "A second interview question?", "u1")}, INTERVIEW[1]], DERIVE, OMIT, RECORD, {"demote": []}), cap=2)
    assert [t["persona_id"] for t in res["transcript"]] == ["p-fin", "p-ops"] and res["questions_used"] == 2        # one interview question, one exception question
