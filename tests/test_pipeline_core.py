"""Core lifecycle with the pipeline: only a released build reaches mark_build_complete, with the pipeline's commit and repository."""
import time

import pytest

from harness.config import Config
from harness.core import Core
from harness.store import Store
from tests.fakes import FakeWorld
from tests.support import ChargeProduct
from tests.test_core_lifecycle import REAL, Env


class StubPipeline:
    def __init__(self, out):
        self.out, self.specs = out, []

    def run(self, spec, run_id=None, resume=False):
        self.specs.append(spec)
        return self.out


class RuledProduct(ChargeProduct):
    def rules(self, brief, findings):
        return {"r1": "charges once"}


def env_with(tmp_path, out, product=None):
    e = Env(tmp_path)
    e.stub = StubPipeline(out)
    e.core = Core(e.cfg, e.store, product or RuledProduct(), world_factory=e._factory, commit_fn=lambda: "abc1234", pipeline=e.stub)
    return e


def completes(e):
    return [c for c in e.fw.calls if c[1] == "mark_build_complete"]


def test_released_build_reports_the_pipelines_commit_and_repository(tmp_path):
    e = env_with(tmp_path, {"state": "released", "reason": "", "release": {"commit": "f" * 40, "repo_url": "https://github.com/bot/product", "issue": 4}})
    e.order("o1", "run1")
    e.wait("o1", "live")
    rel = completes(e)[0][2]["release"]
    assert rel["commit_sha"] == "f" * 40 and rel["repo_url"] == "https://github.com/bot/product"
    spec = e.stub.specs[0]
    assert spec["order_id"] == "o1" and spec["rules"] == {"r1": "charges once"} and "charge desk" in spec["brief"]


@pytest.mark.parametrize("state,reason", [("refused", "model_substituted"), ("failed", "verdict_failed"), ("stopped", "kill_switch"), ("busy", "busy"), ("refused", "no_rules")])
def test_anything_but_released_fails_the_order_with_no_world_completion(tmp_path, state, reason):
    e = env_with(tmp_path, {"state": state, "reason": reason, "release": None, "detail": "SECRET DETAIL"})
    e.order("o1", "run1")
    st = e.wait("o1", "failed")
    assert f"{state}: {reason}" in st["note"] and "SECRET" not in st["note"] and not completes(e)


def test_a_product_with_no_rules_never_reaches_the_pipeline(tmp_path):
    e = env_with(tmp_path, {"state": "refused", "reason": "no_rules", "release": None}, product=ChargeProduct())
    st = e.order("o1", "run1") and e.wait("o1", "failed")
    assert "refused: no_rules" in st["note"] and e.stub.specs == []                       # refused by the seam: the pipeline was never asked


def test_default_off_path_is_unchanged(tmp_path):
    e = Env(tmp_path)
    assert e.core.pipeline is None
    e.live()
    assert completes(e)[0][2]["release"]["commit_sha"] == "abc1234"


def test_smoke_wiring_passes_the_selected_products_spec_to_the_pipeline(tmp_path, capsys):
    from harness import smoke
    stub = StubPipeline({"state": "refused", "reason": "writes_not_approved", "release": None})
    out = smoke.run(env={"EVIDENCE_DIR": str(tmp_path / "ev"), "SMOKE_ORDER": "o-smoke", "HARNESS_PRODUCT": "examples.temperature.product:TemperatureProduct"}, pipeline=stub, store=Store(str(tmp_path / "s.db")))
    spec = stub.specs[0]
    assert out["reason"] == "writes_not_approved" and spec["order_id"] == "o-smoke" and set(spec["rules"]) == {"c2f", "negative", "fractional"}
    assert spec["planted"] and "SMOKE " in capsys.readouterr().out and (tmp_path / "ev" / "smoke.json").exists()


# ---- Core with the REAL pipeline (fake GitHub, scripted agents) -----------------------------------------------------------------

def core_with_real_pipeline(tmp_path, monkeypatch):
    from harness.pipeline import Pipeline
    from tests.pipeline_support import RULES, Rig
    (tmp_path / "p").mkdir()
    rig = Rig(tmp_path / "p", monkeypatch)
    class P(ChargeProduct):
        name = "Temp desk"
        def rules(self, brief, findings):
            return dict(RULES)
    e = Env(tmp_path)
    pipe = Pipeline(rig.cfg, e.store, rig.routes, github=rig.gh.gateway(), agents=rig.agents)
    e.core = Core(e.cfg, e.store, P(), world_factory=e._factory, commit_fn=lambda: "abc1234", pipeline=pipe)
    return e, rig


def test_an_order_flows_through_core_and_the_real_pipeline_and_the_release_is_honest_about_deployment(tmp_path, monkeypatch):
    e, rig = core_with_real_pipeline(tmp_path, monkeypatch)
    e.order("o1", "run1")
    e.wait("o1", "live", timeout=60)
    rel = completes(e)[0][2]["release"]
    assert len(rel["commit_sha"]) == 40 and rel["commit_sha"] != "abc1234" and rel["repo_url"].startswith("https://github.com/")
    assert "not deployed" in rel["notes"] and "separate change" in rel["notes"]
    assert len(rig.builder.prompts) == 1


def test_a_second_sim_hours_run_that_reuses_the_order_id_is_built_again(tmp_path, monkeypatch):
    e, rig = core_with_real_pipeline(tmp_path, monkeypatch)
    e.order("o1", "run1")
    e.wait("o1", "live", timeout=60)
    e.order("o1", "run2")
    end = time.time() + 60
    while len(completes(e)) < 2 and time.time() < end:
        time.sleep(0.05)
    assert len(completes(e)) == 2 and len(rig.builder.prompts) == 2                           # a new build, not the first run's recorded outcome
    assert completes(e)[0][2]["release"]["repo_url"] != completes(e)[1][2]["release"]["repo_url"]


def test_with_no_rules_defined_every_order_fails_clearly(tmp_path, monkeypatch):
    e, rig = core_with_real_pipeline(tmp_path, monkeypatch)
    e.core.product = ChargeProduct()                                                         # a product that defines no rules()
    e.order("o1", "run1")
    st = e.wait("o1", "failed", timeout=60)
    assert "no_rules" in st["note"] and not completes(e) and not rig.builder.prompts
