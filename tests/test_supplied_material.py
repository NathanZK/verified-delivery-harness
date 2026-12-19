"""Earlier client answers become evidence rules; the operator reference is context that discovery and the builder see but can never quote."""
import json

import pytest

from harness.core import Core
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
