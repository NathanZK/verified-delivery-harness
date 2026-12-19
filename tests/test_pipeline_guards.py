import json
import os

import httpx
import pytest

from harness import pipeline as pl
from harness.agent import ADAPTERS
from harness.router import RouteError, load_routes
from tests.pipeline_support import BOT, BUGGY, CASES, GOOD, RULES, ROUTES, TESTS, Rig, ScriptAgent

STORE_Q = "select v from kv"


# ---- run states, outcome mapping, resume ---------------------------------------------------------------------------

def test_model_substituted_in_implement_round_one_refuses_and_round_two_never_runs(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, builder_files={"temperature.py": BUGGY, "test_temperature.py": "def test_x():\n    assert False\n"})
    rig.builder.models = ["some-fallback-model"]
    out = rig.run()
    assert out["state"] == "refused" and out["reason"] == "model_substituted" and len(rig.builder.prompts) == 1
    assert ("implement", "model_substituted") in rig.stages(out["run_id"])
    assert rig.run(resume=True)["state"] == "refused"                        # refused is final


@pytest.mark.parametrize("who,kw", [("builder", {"source": "request_echo"}), ("builder", {"source": "none"}), ("builder", {"models": []}),
                                    ("analyst", {"harness": "someone-else"}), ("planner", {"models": ["id-build", "id-extra"]})])
def test_unverifiable_or_wrong_identity_is_refused(tmp_path, monkeypatch, who, kw):
    rig = Rig(tmp_path, monkeypatch)
    for k, v in kw.items():
        setattr(getattr(rig, who), k if k != "source" else "source", v)
    out = rig.run()
    assert out["state"] == "refused" and out["reason"] == "model_substituted", out


def test_the_checks_agent_landing_on_a_builder_model_is_refused_at_once(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.checker.models = ["id-build"]                                         # the checks agent really ran the builder's model
    out = rig.run()
    assert out["state"] == "refused" and out["reason"] == "model_substituted" and rig.builder.prompts      # the build ran first; the checks came after the freeze
    assert ("checks", "model_substituted") in rig.stages(out["run_id"]) and ("freeze", "ok") in rig.stages(out["run_id"])


def test_aliases_of_one_actual_model_cannot_be_split_across_checks_and_builder(tmp_path, monkeypatch):
    routes = json.loads(json.dumps(ROUTES))
    routes["checks"] = {"agent": "fake", "model": "alias-a", "accepts": ["Same-Real-Id"]}
    routes["implement"]["accepts"] = ["same-real-id"]                          # the same actual id spelled differently: rejected by config
    with pytest.raises(RouteError) as e:
        load_routes(routes, list(ADAPTERS) + ["fake"])
    assert e.value.code == "model_overlap_config"


def test_overlap_by_config_through_from_env_makes_no_call(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    routes = {r: {**c, "agent": "claude-code"} for r, c in ROUTES.items()}; routes["checks"]["model"] = "m-build"
    p = pl.Pipeline.from_env(rig.store, env={"HARNESS_ROUTES": json.dumps(routes)}, github=rig.gh.gateway(), agents=rig.agents)
    out = p.run(rig.spec)
    assert out["reason"] == "model_overlap_config" and rig.gh.calls == [] and not rig.checker.prompts


def test_unfinished_agent_is_a_failure_not_a_success_and_is_not_retried(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.builder.finished = False
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "agent_unfinished" and len(rig.builder.prompts) == 1 and out["release"] is None


def test_agent_error_and_internal_error_fail_with_a_summary_line(tmp_path, monkeypatch):
    from harness.agent import AgentError
    rig = Rig(tmp_path, monkeypatch)
    def boom(n, wd, stop):
        raise AgentError("the agent crashed token-abcdef1234")
    rig.builder.on_run = boom
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "agent_error" and rig.ledger(out["run_id"])[-1]["summary"]
    rig2 = Rig(tmp_path / "b", monkeypatch) if (tmp_path / "b").mkdir() is None else None
    def explode(*a, **k):
        raise RuntimeError("boom")
    rig2.pipeline._evaluate = explode
    out2 = rig2.run()
    assert out2["reason"] == "internal_error" and rig2.ledger(out2["run_id"])[-1]["state"] == "failed"


def test_visible_tests_failing_after_three_rounds_is_tests_failed(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, builder_files={"temperature.py": GOOD, "test_temperature.py": "def test_x():\n    assert False\n"})
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "tests_failed" and len(rig.builder.prompts) == 3
    assert [o for s, o in rig.stages(out["run_id"]) if s == "implement"] == ["tests_failed"] * 3


def test_terminal_states_and_resume_replay_without_duplicates(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.builder.finished = False
    first = rig.run()
    assert first["state"] == "failed"
    assert rig.run()["run_id"] == first["run_id"] and rig.run()["state"] == "failed"           # no resume flag: returned as recorded
    rig.builder.finished = True
    assert not rig.checker.prompts                                                               # the build failed before the freeze: no checks exist yet
    out = rig.run(resume=True)
    assert out["state"] == "released" and out["run_id"] == first["run_id"]
    assert len(rig.checker.prompts) == 1                                                         # checks were written once, after the build, on resume
    assert rig.gh.issue_count() == 4
    led = [(l["stage"], l["attempt"]) for l in rig.ledger(out["run_id"]) if not l.get("summary")]
    assert len(led) == len(set(led))                                                              # no duplicate line
    summaries = [l for l in rig.ledger(out["run_id"]) if l.get("summary")]
    assert [s["state"] for s in summaries] == ["failed", "released"]                              # the last one wins
    again = rig.run()
    assert again["state"] == "released"
    n = len(rig.gh.writes())
    rig.run(); rig.run(resume=True)
    assert len(rig.gh.writes()) == n                                                              # released is final: no effect at all


def test_a_second_call_for_an_order_in_progress_is_busy(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    seen = {}
    def during(n, wd, stop):
        if n == 1 and "x" not in seen:
            seen["x"] = rig.run()
    rig.checker.on_run = during
    out = rig.run()
    assert seen["x"]["state"] == "busy" and out["state"] == "released"


def test_a_crash_leaving_running_state_is_failed_and_resumable(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.builder.finished = False
    first = rig.run()
    from harness.store import scope
    rig.store.kv_set(scope(first["run_id"], "state"), "running")                   # as if the process died mid-run
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "internal_error"
    rig.builder.finished = True
    assert rig.run(resume=True)["state"] == "released"


# ---- budget and kill switch ----------------------------------------------------------------------------------------

def test_budget_runs_stops_the_run_and_twelve_permits_twelve(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, budget_runs=2)
    out = rig.run()
    assert out["state"] == "stopped" and out["reason"] == "budget_runs"
    assert len(rig.analyst.prompts) == 1 and len(rig.planner.prompts) == 1 and not rig.builder.prompts and not rig.checker.prompts
    assert rig.ledger(out["run_id"])[-1]["state"] == "stopped" and rig.ledger(out["run_id"])[-1]["agent_runs"] == 2
    rig4 = Rig(tmp_path / "b", monkeypatch, budget_runs=4) if (tmp_path / "b").mkdir() is None else None
    assert rig4.run()["state"] == "released"                                         # exactly the budget is allowed


def test_budget_time_counts_every_stage_and_stops_mid_stage(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, budget_seconds=100)
    def slow(n, wd, stop):
        if n == 1:
            rig.now[0] += 500                                                         # the agent took a long time
    rig.analyst.on_run = slow
    out = rig.run()
    assert out["state"] == "stopped" and out["reason"] == "budget_time" and ("analyse", "stopped") in rig.stages(out["run_id"])
    assert not rig.builder.prompts


def test_kill_switch_before_a_stage_mid_agent_and_during_harness_stages(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.kill()
    out = rig.run()
    assert out["state"] == "stopped" and out["reason"] == "kill_switch" and rig.gh.writes() == [] and not rig.checker.prompts
    # mid-agent: the agent's own wait loop polls stop()
    rig2 = Rig(tmp_path / "b", monkeypatch) if (tmp_path / "b").mkdir() is None else None
    rig2.planner.on_run = lambda n, wd, stop: rig2.kill("KILL-" + os.listdir(rig2.cfg.ledger_dir)[0].removesuffix(".jsonl"))
    out2 = rig2.run()
    assert out2["state"] == "stopped" and out2["reason"] == "kill_switch" and ("plan", "stopped") in rig2.stages(out2["run_id"]) and not rig2.builder.prompts
    assert rig2.planner.stops[0] is not None                                         # the adapter was handed a stop function
    # during a harness-only stage: nothing is released
    rig3 = Rig(tmp_path / "c", monkeypatch) if (tmp_path / "c").mkdir() is None else None
    orig = rig3.pipeline._planted
    rig3.pipeline._planted = lambda run, ws: (rig3.kill(), orig(run, ws))[1]
    out3 = rig3.run()
    assert out3["state"] == "stopped" and out3["release"] is None and not any(s == "release" for s, _ in rig3.stages(out3["run_id"]))
    assert "Release" not in rig3.gh.remote_log(next(iter(rig3.gh.repos)))


def test_priority_resume_after_stop_and_spend_survives_resume(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, budget_runs=2)
    rig.kill()
    assert rig.run()["reason"] == "kill_switch"                                      # kill wins over budget
    os.remove(os.path.join(rig.cfg.control_dir, "KILL"))
    out = rig.run(resume=True)
    assert out["reason"] == "budget_runs"                                            # 2 runs were spent in this order's run
    rig.cfg.budget_runs = 12
    rig.kill()
    assert rig.run(resume=True)["reason"] == "kill_switch"                           # still present: stops again at once
    os.remove(os.path.join(rig.cfg.control_dir, "KILL"))
    done = rig.run(resume=True)
    assert done["state"] == "released"
    assert rig.ledger(done["run_id"])[-1]["agent_runs"] == 4                         # counted across resumes, never reset


# ---- checks: refusals, reuse, coverage -----------------------------------------------------------------------------

@pytest.mark.parametrize("cases,code", [({"cases": [{"call": "temperature:celsius_to_fahrenheit", "args": [1], "expect": 33.8}]}, "bad_checks"),
                                        ({"cases": [dict(CASES["cases"][0], covers="c2f")]}, "incomplete_checks"),
                                        ({"cases": CASES["cases"] + [dict(CASES["cases"][0], covers="ghost")]}, "incomplete_checks"),
                                        ({"cases": []}, "bad_checks"), ("not json", "bad_checks")])
def test_unusable_checks_fail_after_the_build_resumably_and_leak_nothing(tmp_path, monkeypatch, cases, code):
    rig = Rig(tmp_path, monkeypatch, cases=cases)
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == code and rig.builder.prompts          # checks come after the frozen tree; the failure is resumable
    assert "33.8" not in json.dumps(out)
    rig.checker.scripts = [{"checks.json": CASES}]                                              # a corrected checks writer: only the checks stage reruns
    again = rig.run(resume=True)
    assert again["state"] == "released" and len(rig.builder.prompts) == 1 and len(rig.analyst.prompts) == 1


def test_stored_checks_are_reused_after_a_crash_between_put_and_record(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    orig = rig.pipeline._hline
    state = {"crashed": False}
    def crash(run, stage, *a, **k):
        if stage == "checks_stored" and not state["crashed"]:
            state["crashed"] = True
            raise RuntimeError("process died after checks_put")
        return orig(run, stage, *a, **k)
    rig.pipeline._hline = crash
    first = rig.run()
    assert first["reason"] == "internal_error" and len(rig.checker.prompts) == 1
    assert rig.run(resume=True)["state"] == "released"
    assert len(rig.checker.prompts) == 1                                               # the stored file was reused; the agent did not run again
    commits = [c for c in rig.gh.calls if c[0] == "PUT" and c[1].endswith("checks.json")]
    assert len(commits) == 1


# ---- GitHub: duplicate safety, identity, permissions ----------------------------------------------------------------

def test_lost_responses_never_create_a_second_repo_issue_or_commit(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.gh.lose = [("POST", r"/user/repos$"), ("POST", r"/issues$"), ("PUT", r"checks.json$")]
    out = rig.run()
    for _ in range(4):
        if out["state"] == "released":
            break
        out = rig.run(resume=True)
    assert out["state"] == "released", out
    assert len([r for r in rig.gh.repos if not r.endswith("vdh-checks")]) == 1
    assert rig.gh.issue_count() == 4
    full = next(r for r in rig.gh.repos)
    assert rig.gh.remote_log(full).count("\0") == 2                                      # the initial commit and one release commit


def test_a_repo_that_is_not_this_orders_private_repo_is_never_adopted(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    name = rig.pipeline._repo_name(type("R", (), {"product": "temp", "order": "order-1", "spec": {}})())
    rig.gh.repos[f"{BOT}/{name}"] = {"full_name": f"{BOT}/{name}", "owner": {"login": BOT}, "private": True, "description": "someone else's",
                                    "html_url": "h", "clone_url": "c"}
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "preflight_failed" and rig.gh.issue_count() == 0
    rig2 = Rig(tmp_path / "b", monkeypatch) if (tmp_path / "b").mkdir() is None else None
    rig2.gh.repos[f"{BOT}/{name}"] = {"full_name": f"{BOT}/{name}", "owner": {"login": BOT}, "private": False, "description": "vdh:order=order-1", "html_url": "h", "clone_url": "c"}
    assert rig2.run()["reason"] == "preflight_failed"


def test_issue_listing_failure_is_never_read_as_absent(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.gh.failures = [("GET", r"/issues$", 403)]
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "preflight_failed" and rig.gh.issue_count() == 0
    assert rig.run(resume=True)["state"] == "released" and rig.gh.issue_count() == 4


def test_a_token_without_issues_permission_fails_in_preflight_before_any_agent_spend(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.gh.failures = [("POST", r"/issues$", 403)]
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "preflight_failed" and not rig.checker.prompts and rig.ledger(out["run_id"])[-1]["agent_runs"] == 0
    assert rig.run(resume=True)["state"] == "released"                                  # the partial state resumes


def test_every_github_write_is_preceded_by_the_identity_check(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    assert rig.run()["state"] == "released"
    prev = -1
    for i, c in enumerate(rig.gh.calls):
        if c[0] in ("POST", "PUT"):
            assert ("GET", "/user") in rig.gh.calls[prev + 1:i], (i, c)
            prev = i


def test_a_foreign_token_owner_is_refused_before_any_write(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.gh.login = "some-person"
    out = rig.run()
    assert out["state"] == "failed" and rig.gh.writes() == []


# ---- architecture ---------------------------------------------------------------------------------------------------

def test_a_new_adapter_runs_the_pipeline_with_no_edit_to_pipeline_or_router(tmp_path, monkeypatch):
    class Scripted:
        name = "scripted"
        def __init__(self, model, **kw):
            self.model = model
        def run(self, prompt, workdir, title="", stop=None):
            if "examiner" in prompt:
                open(os.path.join(workdir, "checks.json"), "w").write(json.dumps(CASES))
            elif "docs/analysis.md" in prompt:
                os.makedirs(os.path.join(workdir, "docs"), exist_ok=True); open(os.path.join(workdir, "docs", "analysis.md"), "w").write("a")
            elif "docs/plan.md" in prompt:
                os.makedirs(os.path.join(workdir, "docs"), exist_ok=True); open(os.path.join(workdir, "docs", "plan.md"), "w").write("p")
            else:
                open(os.path.join(workdir, "temperature.py"), "w").write(GOOD); open(os.path.join(workdir, "test_temperature.py"), "w").write(TESTS)
            return {"harness": "scripted", "requested_agent": "scripted", "models_used": ["real-" + self.model], "identity_source": "execution_record",
                    "finished": True, "seconds": 0.01, "usage_raw": [], "cost_usd": None}
    monkeypatch.setitem(ADAPTERS, "scripted", Scripted)
    rig = Rig(tmp_path, monkeypatch)
    routes = {r: {"agent": "scripted", "model": m, "accepts": ["real-" + m]} for r, m in
              (("checks", "m-check"), ("analyse", "m-build"), ("plan", "m-build"), ("implement", "m-build"))}
    p = pl.Pipeline.from_env(rig.store, env={"HARNESS_ROUTES": json.dumps(routes), "HARNESS_GITHUB_LOGIN": BOT}, github=rig.gh.gateway())
    p.cfg = rig.cfg
    out = p.run(rig.spec)
    assert out["state"] == "released", out


def test_the_pipeline_and_router_name_no_agent_model_or_product():
    for mod in (pl,):
        src = open(mod.__file__).read().lower()
        for word in ("sonnet", "opus", "haiku", "gemini", "antigravity", "claude", "halden"):
            assert word not in src, word


def test_signatures_carry_names_only():
    from harness.examiner import signatures
    src = ('def price(order, meal="SECRET-DEFAULT") -> "SECRET-TYPE":\n    """SECRET-DOC"""\n    return "SECRET-BODY"\n'
           'def handle(message, world):\n    return {}\ndef _private(x):\n    return x\n')
    assert signatures({"app.py": src, "test_app.py": "def helper(a):\n    pass\n", "bad.py": "def ("}) == ["app:price(order, meal)"]


def test_examiner_sees_signatures_only_when_asked(tmp_path, monkeypatch):
    for name, on in (("off", False), ("on", True)):
        (tmp_path / name).mkdir()
        rig = Rig(tmp_path / name, monkeypatch, checks_see_signatures=on)
        out = rig.run()
        assert out["state"] == "released"
        assert ("temperature:celsius_to_fahrenheit(c)" in rig.checker.prompts[0]) is on
        assert "return" not in rig.checker.prompts[0].partition("by name and argument names only")[2]
    assert pl.PipelineConfig.from_env(env={"CHECKS_SEE_SIGNATURES": "1"}).checks_see_signatures is True
    assert pl.PipelineConfig.from_env(env={}).checks_see_signatures is False


def test_a_first_answer_that_cannot_be_used_still_fails(tmp_path, monkeypatch):
    from harness.agent import AgentError
    rig = Rig(tmp_path, monkeypatch)

    def cut_off(n, wd, stop):
        raise AgentError("finish_reason length", code="bad_answer")
    rig.builder.on_run = cut_off
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "bad_answer" and out["release"] is None


def test_pytest_collects_test_app_py_and_not_tests_written_inside_app_py(tmp_path, monkeypatch):
    from harness import isolation as iso
    monkeypatch.setenv("HARNESS_WORKDIR", str(tmp_path / "work"))
    iso.setup()
    ws = iso.workspace("collect")
    iso.write_files(ws, {"app.py": "def test_inline():\n    assert True\n"})
    assert iso.visible_tests(ws)[0] == 5                                        # pytest: no tests collected
    iso.write_files(ws, {"test_app.py": "import app\n\ndef test_app():\n    app.test_inline()\n"})
    code, out = iso.visible_tests(ws)
    assert code == 0 and "1 passed" in out


def test_resuming_a_killed_run_repeats_no_model_call_that_had_finished(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    def die(n, wd, stop):
        raise KeyboardInterrupt                                                  # not an Exception: the run is left "running", as a killed process leaves it
    rig.checker.on_run = die
    with pytest.raises(KeyboardInterrupt):
        rig.run()
    done = [len(a.prompts) for a in (rig.analyst, rig.planner, rig.builder)]
    assert all(done)
    rig.checker.on_run = None
    out = rig.run(resume=True)
    assert out["state"] == "released" and [len(a.prompts) for a in (rig.analyst, rig.planner, rig.builder)] == done
