"""LEARNING_RELEASE=1: a failed examiner verdict or failing builder checks are recorded as failed and the release is made anyway, marked as such.
Everything else still fails."""
import json
import os

import pytest

from harness.agent import AgentError
from harness import examiner
from harness.core import Core, learning_note
from harness.pipeline import PipelineConfig
from tests.pipeline_support import GOOD, ROUTES, RULES, TESTS, Rig, ScriptAgent
from tests.test_core_lifecycle import Env
from tests.test_pipeline_core import RuledProduct, completes

WRONG = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + (32 if c == 100 else 30)\n"
FAILS_HIDDEN = {"temperature.py": WRONG, "test_temperature.py": TESTS}        # passes its own test, wrong on the hidden ones
OWN_TEST_FAILS = "def test_x():\n    assert False\n"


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


@pytest.mark.parametrize("code, verdict, reason", [(GOOD, "PASSED", "learning_release_tests_failed"), (WRONG, "FAILED", "learning_release_verdict_failed")])
def test_failing_builder_checks_still_release_and_are_never_called_passing(tmp_path, monkeypatch, code, verdict, reason):
    rig = rig_(tmp_path, monkeypatch, builder_files={"temperature.py": code, "test_temperature.py": OWN_TEST_FAILS})
    out = rig.run()
    assert out["state"] == "released" and out["reason"] == reason, out
    mark = out["release"]["learning"]
    assert mark["builder_checks"] == ["test_temperature.py::test_x"]
    assert "builder's own checks FAILED" in learning_note(out["release"]) and f"examiner verdict was {verdict}" in learning_note(out["release"])
    assert json.load(open(out["evidence_path"]))["visible_tests"]["passed"] is False
    message = released_message(rig)
    assert "builder's own checks FAILED" in message and "Not a passing build" in message and f"examiner verdict {verdict}" in message


def test_with_the_mode_off_failing_builder_checks_release_nothing(tmp_path, monkeypatch):
    out = rig_(tmp_path, monkeypatch, learning=False, builder_files={"temperature.py": GOOD, "test_temperature.py": OWN_TEST_FAILS}).run()
    assert out["state"] == "failed" and out["reason"] == "tests_failed" and out["release"] is None


def defects(out):
    return " | ".join(out["release"]["learning"].get("defects", []))


def released_but(rig):
    out = rig.run()
    assert out["state"] == "released", out
    assert json.load(open(out["evidence_path"]))["learning_release"]["commit"] == out["release"]["commit"]
    assert "LEARNING RELEASE" in released_message(rig) and "Not a passing build" in released_message(rig)
    return out


APP = "def double(x):\n    return {'y': x * 2}\n\n\ndef handle(message, world):\n    return {}\n"
CONTRACT = [{"function": "app:double", "args": {"x": "a number"}, "returns": {"y": "twice x"}, "behavior": "doubles"}]
APP_CASES = {"cases": [{"call": "app:double", "args": [1], "expect": {"y": 2}, "covers": "c2f"},
                       {"call": "app:double", "args": [2], "expect": {"y": 4}, "covers": "body"}]}


@pytest.mark.parametrize("learning", [True, False])
def test_an_interface_violation_is_released_only_in_learning_mode(tmp_path, monkeypatch, learning):
    rig = rig_(tmp_path, monkeypatch, learning=learning, cases=APP_CASES, interface=CONTRACT,
               builder_files={"app.py": APP, "test_app.py": "def test_ok():\n    pass\n"})
    if not learning:
        out = rig.run()
        assert out["state"] == "failed" and out["reason"] == "tests_failed" and out["release"] is None
        return
    out = released_but(rig)
    assert out["release"]["learning"]["builder_checks"] == ["interface: app.double(x) is never reached from handle"]
    assert out["release"]["learning"]["cases"] == 2 and out["release"]["learning"]["failed"] == 0


@pytest.mark.parametrize("cases", [{"cases": []}, {"nothing": 1}])
def test_unusable_checks_release_as_not_examined(tmp_path, monkeypatch, cases):
    out = released_but(rig_(tmp_path, monkeypatch, cases=cases))
    assert out["reason"] == "learning_release_unexamined" and out["release"]["learning"]["cases"] == 0
    assert "bad_checks" in defects(out) and "NOT EXAMINED" in learning_note(out["release"])


def test_defective_checks_still_examine_with_the_usable_cases(tmp_path, monkeypatch):
    partial = {"cases": [{"call": "temperature:celsius_to_fahrenheit", "args": [0], "expect": 32, "covers": "c2f"}, {"call": "bad"}]}
    out = released_but(rig_(tmp_path, monkeypatch, cases=partial))
    assert out["release"]["learning"]["cases"] == 1 and out["release"]["learning"]["failed"] == 1
    assert "checks_incomplete" in defects(out)


def test_unusable_analysis_and_plan_do_not_stop_the_build(tmp_path, monkeypatch):
    rig = rig_(tmp_path, monkeypatch)
    rig.analyst.finished = rig.planner.finished = False
    out = released_but(rig)
    assert "analyse_failed" in defects(out) and "plan_failed" in defects(out)


def test_an_unfinished_builder_that_wrote_code_is_still_released(tmp_path, monkeypatch):
    rig = rig_(tmp_path, monkeypatch)
    rig.builder.finished = False
    assert "implement_agent_unfinished" in defects(released_but(rig))


def test_a_file_the_freeze_refuses_is_left_out_and_recorded(tmp_path, monkeypatch):
    out = released_but(rig_(tmp_path, monkeypatch, builder_files={**FAILS_HIDDEN, "json.py": "x = 1\n"}))
    assert "json.py (shadows_stdlib)" in defects(out)
    assert not os.path.exists(out["release"]["snapshot"] + "/json.py")


@pytest.mark.parametrize("error", [RuntimeError("boom"), AgentError("no answer", code="bad_answer")])
def test_a_repair_that_errors_ships_the_judged_code(tmp_path, monkeypatch, error):
    routes = {**ROUTES, "implement.escalate": {"agent": "fake", "model": "m-strong", "accepts": ["id-strong"], "tier": "free"}}
    rig = rig_(tmp_path, monkeypatch, routes=routes)

    def boom(*a):
        raise error
    rig.agents["implement.escalate"] = ScriptAgent(model_id="id-strong", on_run=boom)
    rig.pipeline = rig.make()
    out = released_but(rig)
    assert open(out["release"]["snapshot"] + "/temperature.py").read() == WRONG


def test_many_quality_gates_failing_in_one_run_still_release(tmp_path, monkeypatch):
    rig = rig_(tmp_path, monkeypatch, builder_files={"temperature.py": WRONG, "test_temperature.py": OWN_TEST_FAILS, "json.py": ""})
    rig.analyst.finished = False
    out = released_but(rig)
    mark = out["release"]["learning"]
    assert mark["failed"] == 2 and mark["builder_checks"] and "analyse_failed" in defects(out) and "json.py" in defects(out)
    evidence = json.load(open(out["evidence_path"]))
    assert evidence["release_decision"]["passed"] is False and evidence["visible_tests"]["passed"] is False and evidence["defects"]


def test_no_code_a_kill_switch_and_a_failed_push_still_release_nothing(tmp_path, monkeypatch):
    (tmp_path / "none").mkdir()
    rig = rig_(tmp_path / "none", monkeypatch)
    rig.builder.scripts, rig.builder.finished = [{}], False
    out = rig.run()
    assert out["state"] == "failed" and out["release"] is None, out
    (tmp_path / "kill").mkdir()
    rig = rig_(tmp_path / "kill", monkeypatch)
    rig.builder.on_run = lambda *a: rig.kill()
    out = rig.run()
    assert out["state"] == "stopped" and out["release"] is None, out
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


class Deployed(Temperature):
    app = "app:handle"                    # the builder wrote no app.py: the released code cannot start


def test_a_release_that_cannot_be_deployed_is_still_submitted_and_says_so(tmp_path, monkeypatch):
    rig = rig_(tmp_path, monkeypatch)
    env = Env(tmp_path)
    env.core = Core(env.cfg, env.store, Deployed(), world_factory=env._factory, commit_fn=lambda: "abc1234", pipeline=rig.pipeline)
    env.order("o1", "run1"); st = env.wait("o1", "live", timeout=60)
    sent = completes(env)
    assert len(sent) == 1 and "deployment FAILED" in sent[0][2]["release"]["notes"] and "deployment FAILED" in st["note"]
    assert "passed its health check" not in sent[0][2]["release"]["notes"]


# ---- the strongest examined candidate is what ships --------------------------------------------------------------------
HALF = "def celsius_to_fahrenheit(c):\n    return c * 9 / 5 + (32 if c in (100, -40) else 30)\n"      # passes its own test, fails 1 of 2 hidden
NONE = WRONG + "# repaired\n"                                                                          # passes its own test, fails 2 of 2 hidden


def repaired(tmp_path, monkeypatch, first, second):
    routes = {**ROUTES, "implement.escalate": {"agent": "fake", "model": "m-strong", "accepts": ["id-strong"], "tier": "free"}}
    rig = rig_(tmp_path, monkeypatch, routes=routes, builder_files={"temperature.py": first, "test_temperature.py": TESTS})
    rig.agents["implement.escalate"] = ScriptAgent(model_id="id-strong", scripts=[{"temperature.py": second}])
    rig.pipeline = rig.make()
    rig.pipeline.cfg.learning_release = True
    return rig


def shipped(out):
    return open(out["release"]["snapshot"] + "/temperature.py").read()


@pytest.mark.parametrize("first, second, best, failed", [(HALF, NONE, HALF, 1), (WRONG, HALF, HALF, 1), (WRONG, NONE, NONE, 2)],
                         ids=["a worse repair is dropped", "a better repair is kept", "all fail: the latest, marked failed"])
def test_the_strongest_examined_candidate_ships_still_marked_failed(tmp_path, monkeypatch, first, second, best, failed):
    rig = repaired(tmp_path, monkeypatch, first, second)
    out = released_but(rig)
    assert shipped(out) == best and out["release"]["learning"]["failed"] == failed
    decision = json.load(open(out["evidence_path"]))["release_decision"]
    assert decision["passed"] is False and decision["failed"] == failed and decision["tree_digest"] == out["release"]["tree_digest"]
    assert f"examiner verdict FAILED, {failed} of 2" in released_message(rig)
    assert rig.run(resume=True)["release"]["commit"] == out["release"]["commit"]


def test_a_repair_that_cannot_be_examined_does_not_replace_an_examined_candidate(tmp_path, monkeypatch):
    rig = repaired(tmp_path, monkeypatch, HALF, NONE)
    real, calls = examiner.examine, []

    def once(*a, **k):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("examiner down")
        return real(*a, **k)
    monkeypatch.setattr(examiner, "examine", once)
    out = released_but(rig)
    assert len(calls) == 2 and shipped(out) == HALF and out["release"]["learning"]["failed"] == 1


def test_when_every_build_round_fails_the_latest_code_is_released_as_failed(tmp_path, monkeypatch):
    rig = rig_(tmp_path, monkeypatch)
    rig.agents["implement"] = ScriptAgent(scripts=[{"temperature.py": WRONG + f"# round {n}\n", "test_temperature.py": OWN_TEST_FAILS} for n in (1, 2, 3)])
    rig.pipeline = rig.make()
    rig.pipeline.cfg.learning_release = True
    out = released_but(rig)
    assert shipped(out).endswith("# round 3\n") and out["release"]["learning"]["builder_checks"]


def test_a_crash_while_restoring_still_releases_the_candidate_with_its_failed_checks_named(tmp_path, monkeypatch):
    rig = repaired(tmp_path, monkeypatch, HALF, NONE)
    rig.builder.finished = False                                 # recorded as failed builder checks, with the one repair still unused
    real, seen = rig.store.kv_set, []

    class Crash(BaseException):
        pass

    def crashing(key, value):
        if key.endswith("step:evaluate") and value:
            seen.append(value["failed"])
            if len(seen) == 3:                                   # the restore writing the earlier verdict back
                raise Crash
        real(key, value)
    monkeypatch.setattr(rig.store, "kv_set", crashing)
    with pytest.raises(Crash):
        rig.run()
    out = rig.run(resume=True)
    assert seen[:3] == [1, 2, 1] and out["state"] == "released", (seen, out)
    assert shipped(out) == HALF and out["release"]["learning"]["builder_checks"]
    assert "builder's own checks FAILED" in released_message(rig) and "examiner verdict FAILED, 1 of 2" in released_message(rig)
    ev = json.load(open(out["evidence_path"]))
    assert ev["release_decision"]["tree_digest"] == out["release"]["tree_digest"] and ev["verdict"]["failed"] == 1
    assert open(out["release"]["snapshot"] + ".replaced/temperature.py").read() == NONE


def test_an_unexaminable_repair_never_replaces_even_a_wholly_failed_examination(tmp_path, monkeypatch):
    rig = repaired(tmp_path, monkeypatch, WRONG, NONE)
    real, calls = examiner.examine, []

    def once(*a, **k):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("examiner down")
        return real(*a, **k)
    monkeypatch.setattr(examiner, "examine", once)
    out = released_but(rig)
    assert shipped(out) == WRONG and "examiner verdict FAILED, 2 of 2" in released_message(rig)
    assert "a later repair was not released" in released_message(rig)


def test_failing_to_keep_a_copy_never_erases_the_recorded_verdict(tmp_path, monkeypatch):
    rig = rig_(tmp_path, monkeypatch)
    real = rig.pipeline._keep

    def full_disk(d, files):
        if ".best" in d:
            raise OSError("disk full")
        real(d, files)
    monkeypatch.setattr(rig.pipeline, "_keep", full_disk)
    out = released_but(rig)
    assert out["release"]["learning"]["failed"] == 2 and "examiner verdict FAILED, 2 of 2" in released_message(rig)
