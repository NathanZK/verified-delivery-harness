"""What the records must hold for a submitted run: ledger accounting, delivery and release records, and the run-end and Relay lifecycle rules."""
import asyncio
import json
import time

from harness.agent_api import ApiAgent
from harness.evidence import Evidence
from harness.relay import McpRelayClient, RelayError
from harness.requirements import freeze, render_record
from harness.world import WorldError, WorldPair
from tests.pipeline_support import Rig
from tests.test_agent_api import R
from tests.test_deploy import rig, lines  # noqa: F401  (rig is a fixture)
from tests.test_discovery_adaptive import DEnv, two_question_model
from tests.test_requirements_rules import ITEMS, result


def of(rig_, run_id, stage):
    return [x for x in rig_.ledger(run_id) if x.get("stage") == stage]


# ---- ledger ------------------------------------------------------------------------------------
def test_storing_the_checks_is_not_charged_the_examiners_time_again(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    r.checker.on_run = lambda *a: r.now.__setitem__(0, r.now[0] + 50)
    out = r.run()
    assert out["state"] == "released"
    assert of(r, out["run_id"], "checks_stored")[0]["seconds"] == 0


def test_every_ledger_line_says_when_and_for_which_sim_run(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    r.spec["run_key"] = "simrun-7:change-1"
    out = r.run()
    assert all(x["at"].endswith("Z") and x["sim_run"] == "simrun-7" for x in r.ledger(out["run_id"]))
    assert of(r, out["run_id"], "analyse")[0]["model_calls"] == 1


def test_an_unusable_check_set_is_a_recorded_failed_stage(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch, cases="not json")
    out = r.run()
    assert out["state"] == "failed"
    assert [(x["outcome"], x["error"]) for x in of(r, out["run_id"], "checks_stored")] == [("refused", "bad_checks")]


def test_the_verdict_evidence_says_how_often_each_rules_checks_ran(tmp_path, monkeypatch):
    r = Rig(tmp_path, monkeypatch)
    out = r.run()
    ev = json.load(open(out["evidence_path"]))
    assert ev["verdict"]["runs_per_rule"] and all(n >= 1 for n in ev["verdict"]["runs_per_rule"].values())


def test_the_api_agent_reports_tokens_and_the_providers_own_cost(tmp_path):
    a = ApiAgent("groq:openai/gpt-oss-120b", env={"GROQ_API_KEY": "k"})

    a._post = lambda url, **kw: R(200, {"model": "m", "usage": {"prompt_tokens": 7, "completion_tokens": 3, "cost": 0.002},
                                        "choices": [{"finish_reason": "stop", "message": {"content": json.dumps({"files": {"a.py": "1"}})}}]})
    rec = a.run("t", str(tmp_path))
    assert rec["tokens"] == {"input": 7, "output": 3} and rec["cost_usd"] == 0.002


def test_an_unusable_answer_still_carries_what_it_used(tmp_path):
    a = ApiAgent("groq:openai/gpt-oss-120b", env={"GROQ_API_KEY": "k"})
    a._post = lambda url, **kw: R(200, {"model": "m", "usage": {"prompt_tokens": 5, "completion_tokens": 2},
                                        "choices": [{"finish_reason": "stop", "message": {"content": "not json"}}]})
    try:
        a.run("t", str(tmp_path))
    except Exception as e:
        assert e.record["tokens"] == {"input": 5, "output": 2} and e.record["cost_usd"] is None and e.record["model_calls"] == 1
    else:
        raise AssertionError("expected a refusal")


def test_discovery_has_its_own_ledger_line(tmp_path):
    env = DEnv(tmp_path, two_question_model())
    env.fw.people = [{"id": "tomas", "name": "Tomas"}]
    env.order("o1", "run1")
    env.wait("o1", "live")
    line = json.loads((tmp_path / "ev" / "ledger" / "discovery-run1.jsonl").read_text().splitlines()[0])
    assert line["stage"] == "discovery" and line["sim_run"] == "run1" and line["order"] == "o1"
    assert line["questions"] == 1 and line["seconds"] >= 0 and line["cost_usd"] is None


# ---- deliveries and releases ------------------------------------------------------------------
def test_repeats_and_rejections_are_recorded_and_attributed(rig):  # noqa: F811
    e = rig
    e.order("o1", "run1", product_id="P-run1")
    e.wait("o1", "live")
    e.d("a1")
    e.d("a1")
    got = lines(e)
    assert [x["disposition"] for x in got] == ["served", "repeat"]
    assert all(x["run"] == "run1" and x["product_id"] == "P-run1" and x["served_by_version"] == "1.0.0" for x in got)
    assert got[0]["seconds"] >= 0
    e.store.kv_set("serving:run1", False)
    e.d("a2")
    assert lines(e)[-1]["disposition"] == "rejected"


def test_a_release_row_names_its_product_and_ledger(tmp_path):
    ev = Evidence(str(tmp_path))
    ev.release("1.0.0", "c" * 40, "run1", "first release", product="discovered", ledger="ledger/run-x.jsonl")
    row = (tmp_path / "RELEASES.md").read_text().splitlines()[-1]
    assert row.startswith("| discovered | 1.0.0 | " + "c" * 40) and "| run1 | ledger/run-x.jsonl | first release |" in row


def test_a_later_run_never_destroys_an_earlier_conversation_or_mold(tmp_path):
    ev = Evidence(str(tmp_path))
    ev.conversation("check-order-1", ["first"])
    ev.conversation("check-order-1", ["second"])
    ev.conversation("check-order-1", ["second"])
    ev.mold("discovered", "one")
    ev.mold("discovered", "two")
    assert (tmp_path / "conversations" / "check-order-1.md").read_text() == "second\n"
    assert sorted(p.read_text().strip() for p in (tmp_path / "conversations").iterdir()) == ["first", "second"]
    assert sorted(p.read_text() for p in (tmp_path / "mold").iterdir()) == ["one", "two"]


def test_the_mold_marks_defaults_and_gives_each_decision_its_reason():
    text = render_record(freeze(result(ITEMS)))
    rows = [x for x in text.splitlines() if x.startswith("- [")]
    assert rows and all(" DEFAULT " in x or " DISCOVERED " in x or " DERIVED " in x for x in rows)
    assert all("Reason:" in x for x in rows)


# ---- run end and Relay lifecycle ---------------------------------------------------------------
def test_once_the_world_says_the_run_ended_its_tokens_are_not_used_again():
    sent, ended = [], []

    def transport(token, tool, args):
        sent.append(tool)
        return {"ok": False, "data": None, "error": {"code": "run_ended", "message": "the run has ended"}}
    w = WorldPair("u", "F", "A", transport=transport)
    w.on_ended = lambda: ended.append(1)
    for _ in range(2):
        try:
            w.call("view")
        except WorldError as e:
            assert e.code == "run_ended"
    assert sent == ["view"] and ended == [1]


def test_a_late_failure_from_an_old_relay_session_leaves_the_new_one_alone():
    async def go():
        client = object.__new__(McpRelayClient)
        import threading
        client.key, client._mu, client._running, client._queued = "", threading.Lock(), {}, 1
        old, new = asyncio.Event(), asyncio.Event()

        class Old:
            async def call_tool(self, *a, **k):
                client._session, client._broken = object(), new      # the client reconnected while this call was still waiting
                raise OSError("late")
        client._session, client._broken = Old(), old
        try:
            await client._acall("t", {})
        except RelayError:
            pass
        return old.is_set(), new.is_set()
    assert asyncio.run(go()) == (True, False)


# ---- reconciliation and offline tools ---------------------------------------------------------
def test_totals_count_each_stage_once_and_only_the_last_summary(tmp_path):
    from scripts.totals import run_figures
    f = run_figures([{"stage": "analyse", "requested_model": "m", "seconds": 10, "tokens": {"input": 5, "output": 2}, "cost_usd": None, "sim_run": "s1"},
                     {"summary": True, "state": "failed", "seconds": 12},
                     {"stage": "release", "outcome": "ok", "seconds": 1},
                     {"summary": True, "state": "released", "seconds": 20}])
    assert (f["total_s"], f["stage_s"], f["other_s"], f["in"], f["out"], f["no_cost"], f["released"], f["sim_run"]) == (20, 11, 9, 5, 2, 1, True, "s1")


def test_planted_bugs_can_be_reported_offline(tmp_path):
    import subprocess
    import sys
    (tmp_path / "code").mkdir()
    (tmp_path / "code" / "m.py").write_text("def f(x):\n    return x <= 5\n")
    (tmp_path / "c.json").write_text(json.dumps({"cases": [{"call": "m:f", "args": [5], "expect": True, "covers": "r1"}]}))
    (tmp_path / "p.json").write_text(json.dumps([{"id": "edge", "rule": "r1", "file": "m.py", "old": "<=", "new": "<"}]))
    out = subprocess.run([sys.executable, "scripts/planted.py", str(tmp_path / "code"), str(tmp_path / "c.json"), str(tmp_path / "p.json")],
                         capture_output=True, text=True, check=True).stdout
    assert json.loads(out)["planted"][0]["status"] == "caught" and "args" not in out
