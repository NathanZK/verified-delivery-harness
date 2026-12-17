"""T6: requirement -> rule -> verdict traceability (issue #22). The pipeline is a stub that returns what the real one writes to harness evidence."""
import json

import pytest

from harness.core import Core
from harness.requirements import freeze, rules_from, trace
from tests.test_requirements_rules import ITEMS, Opting, model, result
from tests.test_discovery_adaptive import DEnv


def evidence(path, failed=("C-1",), verdict=True):
    path.write_text(json.dumps({"verdict": {"cases": 4, "failed": 1, "failed_rules": list(failed), "isolated": True}} if verdict else {"frozen": {}}))
    return str(path)


def test_a_failed_rule_maps_back_to_its_requirement_and_unruled_ones_say_why():
    rec = freeze(result(ITEMS))
    t = trace(rec, {"run_id": "r1", "state": "failed", "reason": "verdict_failed"}, {"verdict": {"cases": 4, "failed_rules": ["C-1", "D-1", "ZZ-9"]}, "frozen": {}})
    assert t["failed_requirements"] == ["c1", "d1"] and t["unmapped_failed_rules"] == ["ZZ-9"] and t["stages_reached"] == ["frozen", "verdict"]
    assert t["requirements"]["c1"] == {"rule_ids": ["C-1"], "failed": True} and t["requirements"]["c2"] == {"rule_ids": ["C-2"], "failed": False}
    assert t["unruled"]["d2"] == "flagged decision" and t["unruled"]["u1"] == "class not checkable" and "u1" not in t["requirements"]
    assert set(t["requirements"]) | set(t["unruled"]) == {r["id"] for r in rec["requirements"]}            # every requirement is accounted for
    assert {rid for v in t["requirements"].values() for rid in v["rule_ids"]} == set(rules_from(rec))        # every rule traces to exactly one requirement


def test_no_trace_without_a_verdict_or_a_usable_record():
    rec = freeze(result(ITEMS))
    assert trace(rec, {}, {"frozen": {}}) is None and trace(rec, {}, {}) is None and trace(rec, {}, None) is None
    assert trace({**rec, "schema": 9}, {}, {"verdict": {}}) is None and trace(None, {}, {"verdict": {}}) is None


def run_order(tmp_path, ev_name, **kw):
    stub_out = {"state": "failed", "reason": "verdict_failed", "release": None, "run_id": "r1", "evidence_path": evidence(tmp_path / ev_name, **kw)}

    class Stub:
        specs = []

        def run(self, spec, run_id=None, resume=False):
            self.specs.append(spec)
            return stub_out
    env = DEnv(tmp_path, model())
    env.stub = Stub()
    env.core = Core(env.cfg, env.store, Opting(), world_factory=env._factory, commit_fn=lambda: "abc1234", pipeline=env.stub, model=model())
    env.fw.people = [{"id": "tomas", "name": "T"}]
    env.order("o1", "run1", request_text="Build a desk."); env.wait("o1", "failed")
    return env


def test_core_writes_the_trace_beside_the_record_when_the_pipeline_reached_a_verdict(tmp_path):
    env = run_order(tmp_path, "pe.json")
    t = json.loads((tmp_path / "ev" / "requirements" / "o1.trace.json").read_text())
    rec = json.loads((tmp_path / "ev" / "requirements" / "o1.json").read_text())
    assert env.stub.specs[0]["rules"] == rules_from(rec) == {"C-1": rec["requirements"][0]["rule_text"]}      # the pipeline was handed exactly the frozen rules
    assert t["failed_requirements"] == [rec["requirements"][0]["id"]] and t["state"] == "failed" and t["reason"] == "verdict_failed"


def test_no_trace_file_when_the_run_ended_before_a_verdict(tmp_path):
    run_order(tmp_path, "pe.json", verdict=False)
    assert (tmp_path / "ev" / "requirements" / "o1.json").exists() and not (tmp_path / "ev" / "requirements" / "o1.trace.json").exists()
