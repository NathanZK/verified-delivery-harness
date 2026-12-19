"""The release gate and the escalation that may repair a critical failure. Scripted agents only."""
import json

import pytest

from harness import pipeline as pl
from harness.agent import AgentError
from harness.product import DiscoveredProduct
from tests.pipeline_support import CASES, GOOD, ROUTES, RULES, TESTS, Rig, ScriptAgent

ESC = {"agent": "fake", "model": "m-strong", "accepts": ["id-strong"], "tier": "free"}
WRONG_BODY = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + 32 if c == -40 else 0\n"
OTHER_BROKEN = "def celsius_to_fahrenheit(c):\n    return 98.186 if c == 36.77 else 0\n"      # fixes one rule, breaks the one that passed
OK_TEST = "def test_ok():\n    pass\n"


def files(code, test=OK_TEST):
    return {"temperature.py": code, "test_temperature.py": test}


class Inputs:
    def __init__(self, evidence, high_risk=("c2f", "body")):
        from harness.product import rules_digest
        self.digest, self.evidence, self.high_risk = rules_digest(RULES), evidence, high_risk
        self.instructions, self.constraints = "", {}

    def record(self):
        return {"rules_digest": self.digest, "rule_ids": sorted(RULES)}


def run(tmp_path, monkeypatch, builder=WRONG_BODY, repairs=(GOOD,), route=ESC, inputs=None, on_repair=None, **cfg):
    rig = Rig(tmp_path, monkeypatch, routes={**ROUTES, **({"implement.escalate": route} if route else {})}, builder_files=files(builder), **cfg)
    rig.agents["implement.escalate"] = rig.esc = ScriptAgent(model_id="id-strong", scripts=[files(c) for c in repairs], on_run=on_repair)
    rig.pipeline = rig.make()
    if inputs:
        rig.spec["inputs"] = inputs
    return rig, rig.run()


def evidence(out):
    with open(out["evidence_path"]) as fh:
        return json.load(fh)


def test_a_critical_hidden_failure_is_repaired_and_every_check_runs_again(tmp_path, monkeypatch):
    rig, out = run(tmp_path, monkeypatch)
    assert out["state"] == "released", out["detail"]
    assert len(rig.esc.prompts) == 1 and len(rig.checker.prompts) == 1                  # one repair, checks never rewritten
    package = rig.esc.prompts[0]
    assert "rule body" in package and "temperature:celsius_to_fahrenheit" in package and "98.186" not in package and "36.77" not in package
    assert [s for s in rig.stages(out["run_id"]) if s[0] == "evaluate"] == [("evaluate", "verdict_failed"), ("evaluate", "ok")]


def test_a_repair_that_breaks_a_passing_check_is_caught(tmp_path, monkeypatch):
    rig, out = run(tmp_path, monkeypatch, repairs=(OTHER_BROKEN,))
    assert out["state"] == "failed" and out["reason"] == "verdict_failed" and out["release"] is None and len(rig.esc.prompts) == 1


@pytest.mark.parametrize("runs,expected", [(1, 1), (2, 2), (0, 0)])
def test_a_persistent_critical_failure_blocks_within_the_configured_attempts(tmp_path, monkeypatch, runs, expected):
    rig, out = run(tmp_path, monkeypatch, repairs=(WRONG_BODY,), escalate_runs=runs)
    assert out["state"] == "failed" and out["reason"] == "verdict_failed" and len(rig.esc.prompts) == expected


@pytest.mark.parametrize("code", ["provider_unavailable", "provider_auth"])
def test_an_unavailable_escalation_model_is_not_replaced_or_retried(tmp_path, monkeypatch, code):
    def down(n, wd, stop):
        raise AgentError("not there", code=code)
    rig, out = run(tmp_path, monkeypatch, on_repair=down, escalate_runs=2)
    assert out["state"] == "failed" and out["reason"] == "verdict_failed" and len(rig.esc.prompts) == 1 and len(rig.builder.prompts) == 1


@pytest.mark.parametrize("route,why", [(None, "no escalation route"), ({**ESC, "tier": "lowcost"}, "paid_disabled")])
def test_configuration_limits_refuse_and_record(tmp_path, monkeypatch, route, why):
    rig, out = run(tmp_path, monkeypatch, route=route)
    assert out["state"] == "failed" and not rig.esc.prompts
    assert why in evidence(out)["escalation"][-1]["why"]


def test_a_rule_without_client_evidence_is_reported_not_guessed(tmp_path, monkeypatch):
    rig, out = run(tmp_path, monkeypatch, inputs=Inputs({"c2f": 'a1 "convert"'}))
    assert out["state"] == "failed" and not rig.esc.prompts
    assert evidence(out)["escalation"][-1]["rules"] == ["body"]


@pytest.mark.parametrize("named,risk,state", [(("body",), (), "released"), (("body",), ("body",), "failed"), ((), (), "failed")])
def test_only_an_operator_named_low_risk_rule_may_ship_failing(tmp_path, monkeypatch, named, risk, state):
    rig, out = run(tmp_path, monkeypatch, route=None, noncritical_rules=named, inputs=Inputs({}, risk))
    assert out["state"] == state, out["detail"]
    record = evidence(out)["release_decision"]
    assert record["failures"][0]["rule"] == "body" and record["released_despite_failed_checks"] is (state == "released")
    assert any("Failed hidden check (non-critical): rule body" in rig.gh.remote_log(f) for f in rig.gh.repos) is (state == "released")


@pytest.mark.parametrize("repair,state", [(TESTS, "released"), ("def test_x():\n    assert False\n", "failed")])
def test_failing_builder_tests_block_unless_an_escalation_makes_them_pass(tmp_path, monkeypatch, repair, state):
    failing = files(GOOD, "def test_friendly_tone():\n    assert False\n")            # a presentation-looking name gets no special treatment
    rig = Rig(tmp_path, monkeypatch, routes={**ROUTES, "implement.escalate": ESC}, builder_files=failing, escalate_runs=2)
    rig.agents["implement.escalate"] = rig.esc = ScriptAgent(model_id="id-strong", scripts=[files(GOOD, repair)])
    rig.pipeline = rig.make()
    out = rig.run()
    assert out["state"] == state, out["detail"]
    assert len(rig.builder.prompts) == 3 and "test_friendly_tone" in rig.esc.prompts[0] and "assert False" in rig.esc.prompts[0]
    assert len(rig.esc.prompts) == (1 if state == "released" else 2)
    assert evidence(out)["visible_tests"]["severity"] == "critical" if state == "failed" else True


def test_discovered_product_grounds_only_client_quoted_rules():
    record = {"requirements": [{"rule_id": "C-1", "class": "client_stated", "sources": [{"ref": "a1", "quote": "refund it"}]},
                               {"rule_id": "D-1", "class": "derived", "sources": []}]}
    assert DiscoveredProduct().evidence({"requirements": record}) == {"C-1": 'a1 "refund it"'}


def test_the_switches_read_the_environment():
    c = pl.PipelineConfig.from_env(env={"RELEASE_NONCRITICAL_RULES": " R-1, R-2 ,"})
    assert c.noncritical_rules == ("R-1", "R-2") and pl.PipelineConfig.from_env(env={}).noncritical_rules == ()


def test_a_repaired_release_keeps_the_whole_history(tmp_path, monkeypatch):
    rig, out = run(tmp_path, monkeypatch)
    seen = evidence(out)
    assert seen["release_decision"]["passed"] is True and [v["passed"] for v in seen["verdict_history"]] == [False, True]
    assert seen["escalation"][-1]["outcome"] == "ok" and "rule body" in seen["escalation"][-1]["prompt"]
    (line,) = [l for l in rig.ledger(out["run_id"]) if l.get("role") == "implement.escalate"]
    assert line["escalation"]["tier"] == "free"


def test_an_unfinished_repair_never_releases(tmp_path, monkeypatch):
    def unfinished(n, wd, stop):
        rig_box[0].esc.finished = False
    rig_box = []
    rig = Rig(tmp_path, monkeypatch, routes={**ROUTES, "implement.escalate": ESC}, builder_files=files(WRONG_BODY), escalate_runs=2)
    rig_box.append(rig)
    rig.agents["implement.escalate"] = rig.esc = ScriptAgent(model_id="id-strong", scripts=[files(GOOD)], finished=False)
    rig.pipeline = rig.make()
    out = rig.run()
    assert out["state"] == "failed" and out["release"] is None and len(rig.esc.prompts) == 1


def test_a_substituted_repair_model_refuses_the_run(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, routes={**ROUTES, "implement.escalate": ESC}, builder_files=files(WRONG_BODY))
    rig.agents["implement.escalate"] = ScriptAgent(model_id="some-other-model", scripts=[files(GOOD)])
    rig.pipeline = rig.make()
    out = rig.run()
    assert out["state"] == "refused" and out["reason"] == "model_substituted" and out["release"] is None


def test_an_exhausted_run_budget_stops_and_says_so(tmp_path, monkeypatch):
    rig, out = run(tmp_path, monkeypatch, budget_runs=4)
    assert out["state"] == "stopped" and out["reason"] == "budget_runs" and not rig.esc.prompts
    assert "budget_runs" in evidence(out)["escalation"][-1]["why"]


def test_what_may_fail_cannot_be_widened_after_the_verdict(tmp_path, monkeypatch):
    rig, out = run(tmp_path, monkeypatch, route=None, inputs=Inputs({}, ()))
    assert out["state"] == "failed"
    rig.cfg.noncritical_rules = ("body",)
    again = rig.make().run(rig.spec, resume=True)
    assert again["state"] == "refused" and again["reason"] == "rules_changed" and again["release"] is None


def test_a_tool_using_agent_may_not_repair_hidden_check_failures(tmp_path, monkeypatch):
    rig, out = run(tmp_path, monkeypatch, route={**ESC, "agent": "claude-code"})
    assert out["state"] == "failed" and "file access" in evidence(out)["escalation"][-1]["why"]


def test_an_empty_or_harmful_repair_keeps_the_judged_code(tmp_path, monkeypatch):
    def empty(*a, **k):
        raise AgentError("api_agent: the answer has no usable `files` list", code="bad_answer")
    for name, kw in (("empty", {"on_repair": empty}), ("harmful", {"repairs": (OTHER_BROKEN,)})):
        (tmp_path / name).mkdir()
        rig, out = run(tmp_path / name, monkeypatch, **kw)
        assert out["state"] == "failed" and out["reason"] == "verdict_failed" and out["release"] is None
        kept = rig.pipeline._snapshot_dir(type("R", (), {"id": out["run_id"]}))
        if name == "harmful":
            kept += ".before-repair-" + str(max(int(p.rsplit("-", 1)[1]) for p in __import__("glob").glob(kept + ".before-repair-*")))
        with open(kept + "/temperature.py") as fh:
            assert fh.read() == WRONG_BODY


INTAKE_RULE = "A missing item is a complaint to refund, never a meal swap."
INTAKE_CASES = {"cases": [{"call": "intake:classify", "args": ["One meal is missing from my box"], "expect": "missing_item", "covers": "intake"}]}


@pytest.mark.parametrize("answer, state", [("swap", "failed"), ("missing_item", "released")])
def test_a_build_that_takes_a_missing_item_complaint_for_a_swap_is_never_released(tmp_path, monkeypatch, answer, state):
    """The gate, not the classifier: the app is written during a run, so this holds when a rule about it reaches the checks."""
    code = {"intake.py": f"def classify(text):\n    return {answer!r}\n", "test_intake.py": OK_TEST}
    rig = Rig(tmp_path, monkeypatch, cases=INTAKE_CASES, builder_files=code)
    rig.spec["rules"] = {"intake": INTAKE_RULE}
    out = rig.run()
    assert out["state"] == state and (out["release"] is None) is (state == "failed")
