import json
import os

import pytest

from tests.pipeline_support import BOT, BUGGY, CASES, EXPECT, GOOD, TESTS, Rig


def test_one_order_end_to_end_yields_repo_issues_checks_ledger_and_a_release(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    out = rig.run()
    assert out["state"] == "released", out
    rel = out["release"]
    full = f"{BOT}/vdh-temp-order-1-" + out["release"]["repo_url"].rsplit("-", 1)[1]
    assert rel["repo_url"].startswith("https://github.com/") and rel["commit"] == rel["remote_sha"] and rel["issue"] == 4
    assert [i["title"] for i in rig.gh.issues[full]] == ["temp: order order-1", "temp: analyse", "temp: plan", "temp: implement"]
    log = rig.gh.remote_log(full)
    assert f"Refs #4" in log and f"Run: {out['run_id']}" in log and "Refs #1" in log        # every commit names its issue and run
    assert rig.gh.repos[full]["private"] and rig.gh.repos[full]["description"] == "vdh:order=order-1"
    checks_path = f"temp/order-1/{out['run_id']}/checks.json"
    assert rig.gh.file(f"{BOT}/vdh-checks", checks_path) == CASES            # the checks live in the private checks repo
    ws = os.path.join(str(tmp_path / "work"), "builder", out["run_id"])
    assert "checks.json" not in os.listdir(ws)                                # never in the workspace
    st = rig.stages(out["run_id"])
    assert [s for s, _ in st if s in ("preflight", "checks", "analyse", "plan", "implement", "freeze", "evaluate", "release")] == \
        ["preflight", "analyse", "plan", "implement", "freeze", "checks", "evaluate", "release"] and all(o == "ok" for _, o in st)
    imp = next(l for l in rig.ledger(out["run_id"]) if l["stage"] == "implement")
    assert imp["requested_model"] == "m-build" and imp["model"] == ["id-build"] and imp["identity_source"] == "execution_record" and imp["tokens"] is None
    last = rig.ledger(out["run_id"])[-1]
    assert last["summary"] and last["state"] == "released" and last["agent_runs"] == 4


def test_hidden_values_never_reach_the_builder_workspace_prompts_ledger_kv_issues_or_note(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    out = rig.run()
    needle = str(EXPECT)
    hay = [p for a in (rig.analyst, rig.planner, rig.builder) for p in a.prompts]
    hay += [open(os.path.join(rig.cfg.ledger_dir, f)).read() for f in os.listdir(rig.cfg.ledger_dir)]
    hay += [json.dumps(i) for v in rig.gh.issues.values() for i in v]
    hay += [json.dumps(out), json.dumps([r["v"] for r in rig.store.query("select v from kv")])]
    ws = os.path.join(str(tmp_path / "work"), "builder", out["run_id"])
    for dp, _, fs in os.walk(ws):
        hay += [open(os.path.join(dp, f), errors="ignore").read() for f in fs]
    assert not any(needle in h for h in hay)
    assert "covers" not in "".join(rig.builder.prompts)


def test_forced_verdict_failure_blocks_the_release(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, builder_files={"temperature.py": BUGGY, "test_temperature.py": TESTS})
    pushes = []
    orig = rig.pipeline.gh.push
    rig.pipeline.gh.push = lambda d, url, branch="main": (pushes.append(url), orig(d, url, branch))[1]
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "verdict_failed" and out["release"] is None
    assert len(pushes) == 1                                             # only the initial commit; nothing was released
    full = next(iter(rig.gh.repos))
    assert "Release" not in rig.gh.remote_log(full)
    assert ("evaluate", "verdict_failed") in rig.stages(out["run_id"]) and not any(s == "release" for s, _ in rig.stages(out["run_id"]))
    ev = json.load(open(out["evidence_path"]))
    assert ev["verdict"]["failed_rules"]                                # the rule detail is in harness evidence only
    assert "failed_rules" not in json.dumps(out)
    assert rig.run()["state"] == "failed" and rig.run(resume=True)["reason"] == "verdict_failed"     # no retry loop


def test_tree_edited_after_evaluate_refuses_release(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    orig = rig.pipeline._planted
    def tamper(run, ws):
        open(os.path.join(ws, "temperature.py"), "a").write("\n# changed after the verdict\n")
        return orig(run, ws)
    rig.pipeline._planted = tamper
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "release_failed" and "changed after" in out["detail"]


def test_checks_blob_changed_refuses(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    orig = rig.pipeline._checks
    def swap(run, ws=None):
        orig(run, ws)
        key = (f"{BOT}/vdh-checks", run.get("step:checks")["path"])
        rig.gh.files[key] = {**rig.gh.files[key], "sha": "tampered"}
    rig.pipeline._checks = swap
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "verdict_failed" and "checks changed" in out["detail"]


def test_planted_bugs_are_reported_and_never_gate(tmp_path, monkeypatch):
    muts = [{"id": "p1", "rule": "c2f", "file": "temperature.py", "old": "+ 32", "new": "+ 31"},
            {"id": "p2", "rule": "c2f", "file": "temperature.py", "old": "absent text", "new": "x"}]
    rig = Rig(tmp_path, monkeypatch, planted=muts)
    out = rig.run()
    assert out["state"] == "released"
    rep = {r["id"]: r["status"] for r in json.load(open(out["evidence_path"]))["planted"]}
    assert rep == {"p1": "caught", "p2": "invalid"}


def test_no_rules_and_no_approval_and_bad_routes_are_refused_before_any_write(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.spec["rules"] = {}
    assert rig.run()["reason"] == "no_rules" and rig.gh.writes() == []
    (tmp_path / "c").mkdir()
    rig3 = Rig(tmp_path / "c", monkeypatch)
    rig3.cfg.allow_writes = False
    out = rig3.run()
    assert out["state"] == "refused" and out["reason"] == "writes_not_approved" and rig3.gh.writes() == []


def test_a_bad_routes_environment_is_refused(tmp_path, monkeypatch):
    from harness.pipeline import Pipeline
    rig = Rig(tmp_path, monkeypatch)
    p = Pipeline.from_env(rig.store, env={"HARNESS_ROUTES": "{"})
    out = p.run(rig.spec)
    assert out["state"] == "refused" and out["reason"] == "bad_routes"
