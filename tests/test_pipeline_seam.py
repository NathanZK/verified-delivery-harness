"""The adapter seam (ctx, reason codes, tokens/evidence) and the freeze: the builder's tree is fixed before any check exists."""
import json
import os

from harness.agentbase import AgentError
from tests.pipeline_support import BOT, GOOD, ScriptAgent, TESTS, Rig


class CtxAgent(ScriptAgent):
    wants_ctx = True

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.ctxs = []

    def run(self, prompt, workdir, title="", stop=None, ctx=None):
        self.ctxs.append(ctx)
        rec = super().run(prompt, workdir, title, stop)
        rec["tokens"] = {"input": 11, "output": 7}
        rec["evidence"] = {"messages": 3}
        return rec


def test_ctx_goes_only_to_adapters_that_ask_for_it_and_carries_the_scoped_kv(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.builder = rig.agents["implement"] = CtxAgent(scripts=[{"temperature.py": GOOD, "test_temperature.py": TESTS}])
    rig.analyst.run  # untouched adapters keep the old signature (no ctx kwarg): a TypeError here would fail the run
    out = rig.run()
    assert out["state"] == "released", out
    c = rig.builder.ctxs[0]
    assert c["role"] == "implement" and c["stage"] == "implement" and c["frozen"] is False and c["ordinal"] == 3
    assert c["deadline_epoch"] > rig.now[0] and callable(c["kv_get"]) and callable(c["kv_set"])
    c["kv_set"]("probe", {"x": 1})
    assert c["kv_get"]("probe") == {"x": 1}


def test_tokens_and_evidence_reach_the_ledger_only_when_the_adapter_reports_them(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.builder = rig.agents["implement"] = CtxAgent(scripts=[{"temperature.py": GOOD, "test_temperature.py": TESTS}])
    out = rig.run()
    led = {l["stage"]: l for l in rig.ledger(out["run_id"]) if l.get("role") in ("implement", "analyse")}
    assert led["implement"]["tokens"] == {"input": 11, "output": 7} and led["implement"]["evidence"] == {"messages": 3}
    assert led["analyse"]["tokens"] is None and led["analyse"]["evidence"] is None


def test_an_adapter_error_code_becomes_the_run_reason(tmp_path, monkeypatch):
    class Coded(AgentError):
        code = "orchestrator_lost"
    rig = Rig(tmp_path, monkeypatch)
    def boom(n, wd, stop):
        raise Coded("the relay vanished")
    rig.builder.on_run = boom
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "orchestrator_lost"
    rig2 = Rig(tmp_path / "t", monkeypatch) if (tmp_path / "t").mkdir() is None else None
    rig2.analyst.on_run = boom
    assert rig2.run()["reason"] == "orchestrator_lost"                          # text stages carry it too


def test_freeze_precedes_checks_and_the_snapshot_is_what_is_examined_and_released(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    seen = {}
    orig = rig.pipeline._checks
    def after_freeze(run, ws=None):
        seen["before_checks"] = run.get("step:freeze")
        seen["checker_prompts_before"] = len(rig.checker.prompts)
        # a lingering builder rewrites the workspace AFTER the freeze: the snapshot, not the live tree, is what counts
        open(os.path.join(ws, "temperature.py"), "w").write("def celsius_to_fahrenheit(c):\n    return 0\n")
        return orig(run, ws)
    rig.pipeline._checks = after_freeze
    out = rig.run()
    assert seen["before_checks"]["tree_digest"] and seen["checker_prompts_before"] == 0
    assert out["state"] == "failed" and out["reason"] == "release_failed" and "workspace changed after it was frozen" in out["detail"]
    full = next(r for r in rig.gh.repos if not r.endswith("vdh-checks"))
    assert "Release" not in rig.gh.remote_log(full)                                    # nothing was released
    ev = json.load(open(out["evidence_path"]))
    assert ev["verdict"]["failed"] == 0                                                 # the verdict was computed on the frozen snapshot, not the doctored tree


def test_checks_cannot_run_before_the_freeze(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.pipeline._freeze = lambda run, ws: os.path.join(str(tmp_path), "none")        # a (mutated) pipeline that skips the freeze record
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "quiescence_failed" and not rig.checker.prompts
