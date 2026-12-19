"""LEARNING_RELEASE=1: a failed examiner verdict is recorded as failed and the release is made anyway, marked as such. Everything else still fails."""
import json

from harness.core import Core
from harness.pipeline import PipelineConfig
from tests.pipeline_support import ROUTES, RULES, TESTS, Rig, ScriptAgent
from tests.test_core_lifecycle import Env
from tests.test_pipeline_core import RuledProduct, completes

WRONG = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + (32 if c == 100 else 30)\n"
FAILS_HIDDEN = {"temperature.py": WRONG, "test_temperature.py": TESTS}        # passes its own test, wrong on the hidden ones


def rig_(tmp_path, monkeypatch, learning=True, **kw):
    kw.setdefault("builder_files", FAILS_HIDDEN)
    rig = Rig(tmp_path, monkeypatch, **kw)
    rig.pipeline.cfg.learning_release = learning
    return rig


def released_message(rig):
    full = next(r for r in rig.gh.repos if not r.endswith("vdh-checks"))
    return rig.gh.remote_log(full)


def test_it_is_off_unless_named_and_then_a_failed_verdict_releases_nothing(tmp_path, monkeypatch):
    assert PipelineConfig.from_env({}).learning_release is False and PipelineConfig.from_env({"LEARNING_RELEASE": "true"}).learning_release is False
    assert PipelineConfig.from_env({"LEARNING_RELEASE": "1"}).learning_release is True
    out = rig_(tmp_path, monkeypatch, learning=False).run()
    assert out["state"] == "failed" and out["reason"] == "verdict_failed" and out["release"] is None


def test_a_failed_verdict_is_kept_as_failed_and_the_release_is_marked(tmp_path, monkeypatch):
    rig = rig_(tmp_path, monkeypatch)
    out = rig.run()
    assert out["state"] == "released" and out["reason"] == "learning_release_verdict_failed", out
    assert out["release"]["learning"] == {"cases": 2, "failed": 2, "rules": ["body", "c2f"]}
    ev = json.load(open(out["evidence_path"]))
    assert ev["release_decision"]["passed"] is False and len(ev["release_decision"]["failures"]) == 2
    assert ev["release_decision"]["released_despite_failed_checks"] is False and ev["learning_release"]["failed"] == 2
    assert ("evaluate", "verdict_failed") in rig.stages(out["run_id"]) and ("release", "ok") in rig.stages(out["run_id"])
    assert "LEARNING RELEASE" in released_message(rig) and "examiner verdict FAILED" in released_message(rig)
    assert rig.run(resume=True)["release"]["commit"] == out["release"]["commit"]


def test_an_abandoned_repair_does_not_block_and_the_judged_code_is_what_ships(tmp_path, monkeypatch):
    routes = {**ROUTES, "implement.escalate": {"agent": "fake", "model": "m-strong", "accepts": ["id-strong"], "tier": "free"}}
    rig = rig_(tmp_path, monkeypatch, routes=routes)
    rig.agents["implement.escalate"] = ScriptAgent(model_id="id-strong", scripts=[{"temperature.py": "broken(", "extra.py": "x = 1\n"}])
    rig.pipeline = rig.make()
    rig.pipeline.cfg.learning_release = True
    out = rig.run()
    assert out["state"] == "released" and rig.agents["implement.escalate"].prompts, out
    assert open(out["release"]["snapshot"] + "/temperature.py").read() == WRONG
    assert open(out["release"]["snapshot"] + ".abandoned-repair/temperature.py").read() == "broken("


def test_build_checks_and_push_failures_still_fail_honestly(tmp_path, monkeypatch):
    for name, kw, reason in (("build", {"builder_files": {"temperature.py": WRONG, "test_temperature.py": "def test_x():\n    assert False\n"}}, "tests_failed"),
                             ("checks", {"cases": {"cases": []}}, "bad_checks")):
        (tmp_path / name).mkdir()
        out = rig_(tmp_path / name, monkeypatch, **kw).run()
        assert out["state"] == "failed" and out["reason"] == reason and out["release"] is None
    (tmp_path / "push").mkdir()
    rig = rig_(tmp_path / "push", monkeypatch)
    rig.builder.on_run = lambda *a: setattr(rig.pipeline.gh, "push", lambda *a, **k: {"verified": False})     # after preflight, before the release
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "release_failed" and out["release"] is None


def test_a_resume_cannot_turn_the_mode_on_for_a_run_started_without_it(tmp_path, monkeypatch):
    rig = rig_(tmp_path, monkeypatch, learning=False)
    assert rig.run()["state"] == "failed"
    rig.pipeline.cfg.learning_release = True
    out = rig.run(resume=True)
    assert out["state"] == "refused" and out["reason"] == "rules_changed"


class Temperature(RuledProduct):
    def rules(self, brief, findings):
        return dict(RULES)


def test_the_world_is_told_of_the_learning_release_and_told_it_failed(tmp_path, monkeypatch):
    """The failure that prompted this: every hidden check failed and nothing was ever submitted."""
    rig = rig_(tmp_path, monkeypatch)
    env = Env(tmp_path)
    env.core = Core(env.cfg, env.store, Temperature(), world_factory=env._factory, commit_fn=lambda: "abc1234", pipeline=rig.pipeline)
    env.order("o1", "run1"); st = env.wait("o1", "live", timeout=60)
    assert "LEARNING RELEASE" in st["note"] and "2 of 2" in st["note"]
    sent = completes(env)
    assert len(sent) == 1 and sent[0][2]["release"]["notes"].startswith("LEARNING RELEASE: the examiner verdict was FAILED (2 of 2 hidden checks failed)")
    assert env.store.diags("release.learning")[0]["failed"] == 2
