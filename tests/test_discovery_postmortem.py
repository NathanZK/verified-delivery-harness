"""Regression tests for failures recorded in the seven Larkspur interviews of 2026-12-19. Answers are the recorded ones; models and world are fakes."""
from harness.discovery import Discovery, render
from tests.test_discovery_adaptive import DEnv, Model, ask, make, seq, stop, unk

# given by the accounts person to every question about how accounts are told (runs 1, 2, 5, 6, 7)
CANNED = "At 09:00: Refunds and store credit both went up this month in the accounts."
CARRIED = [{"id": "carried-1", "who": "Aoife", "quote": "Missing items are refunded to the card at the meal's price."}]


def test_no_third_rewording_once_a_person_has_repeated_their_answer():
    d, m, asked = make(seq({"updates": [unk("acct")], "next": ask("p-fin", "How should accounts be notified?", "acct")},
                           {"updates": [], "next": ask("p-fin", "What system call notifies accounts?", "acct")},
                           {"updates": [], "next": ask("p-fin", "Is it a manual entry or an API?", "acct")},
                           {"updates": [], "next": ask("p-ops", "Who records refunds in accounts?", "acct")},
                           {"updates": [], "next": stop()}, {"updates": [], "next": stop()}),
                       answers={"p-fin": CANNED})
    r = d.run()
    assert [p for p, _ in asked] == ["p-fin", "p-fin", "p-ops"]
    assert "repeated the same answer" in m.prompts[3]["feedback"]
    assert any(i["id"] == "acct" and i["kind"] == "unresolved" for i in r["items"])      # still reported as open


def test_echoing_a_carried_answer_back_adds_no_second_item():
    echo = [{"id": "carried-1", "kind": "confirmed", "text": CARRIED[0]["quote"]}]        # no source: it became a DEFAULT assumption (runs 6 and 7)
    d, _, _ = make(seq({"updates": echo, "next": stop()}), earlier=CARRIED)
    assert d.run()["items"] == []


def test_a_stop_without_a_valid_coverage_check_does_not_claim_coverage():
    # run 7: "All necessary operational areas ... have been covered", with no coverage the harness could accept
    claim = {"updates": [unk("acct")], "next": stop("All necessary operational areas and customer care workflows have been covered.")}
    d, m, _ = make(lambda p: claim, coverage_required=True, omission=True)
    r = d.run()
    assert r["status"] == "complete" and r["coverage"] is None and r["judgement"]["verdict"] == "undetermined"
    assert r["stop_reason"].startswith("coverage NOT verified, 1 items unresolved (stop: All necessary")
    assert "fewer than 3 areas" in r["coverage_note"]                                     # why it was refused is kept
    assert set(r["stages_done"]) | {e["stage"] for e in r["stage_errors"]} == {"derive", "omission", "verify"}   # later stages still ran
    assert "coverage NOT verified" in render(r).splitlines()[2]


def test_the_world_s_run_instructions_reach_the_interview_but_can_never_be_quoted(tmp_path):
    told = "Tickets arrive as `ticket.created` (payload `ticket_id`, `order_id`)."        # run 7: never read; view has no `brief`

    def fn(p):
        assert "ticket.created" in p["context"]
        return {"updates": [{"id": "t", "kind": "confirmed", "text": told, "sources": [{"ref": "brief", "quote": told}]}], "next": stop()}
    env = DEnv(tmp_path, Model(fn))
    env.fw.view_extra = {"brief": None, "scenario": {"instruction_md": told}}
    env.order("o1", "run1", request_text="Build a box desk.")
    env.wait("o1", "live")
    res = env.store.kv_get("discovery:run1:o1")["done"]
    assert [i["kind"] for i in res["items"] if i["id"] == "t"] == ["assumption"]


def test_a_model_that_only_rewords_an_answered_question_ends_the_interview_without_degrading_it():
    again = {"updates": [unk("acct")], "next": ask("p-fin", "How are accounts told?", "acct")}
    n = iter(range(99))
    d, _, asked = make(lambda p: {**again, "next": ask("p-fin", f"Wording {next(n)}?", "acct")}, answers={"p-fin": CANNED}, omission=True)
    r = d.run()
    assert len(asked) == 2 and r["status"] != "degraded" and "coverage NOT verified" in r["stop_reason"]


def test_a_carried_answer_restated_with_evidence_still_settles_an_open_item():
    said = CARRIED[0]["quote"]
    d, _, _ = make(seq({"updates": [unk("u1")], "next": ask("p-fin", "How are missing items refunded?", "u1")},
                       {"updates": [{"id": "carried-1", "kind": "confirmed", "text": said, "sources": [{"ref": "a1", "quote": said}], "resolves": ["u1"]}], "next": stop()}),
                   answers={"p-fin": said}, earlier=CARRIED)
    assert [i["id"] for i in d.run()["items"]] == ["new-carried-1"]


def test_a_refused_stop_followed_by_more_questions_leaves_no_stale_coverage_note():
    d, _, _ = make(seq({"updates": [unk("u")], "next": stop()}, {"updates": [], "next": stop()}, {"updates": [], "next": stop()},
                       {"updates": [], "next": ask("p-fin", "Who signs off?", "u")}, {"updates": []}),
                   coverage_required=True, max_questions=1)
    r = d.run()
    assert r["stop_reason"] == "question_budget_used" and r["coverage_note"] == ""
