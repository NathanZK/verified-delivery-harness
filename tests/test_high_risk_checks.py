"""High-risk rules: a product names them, every one of their cases runs at least twice in separate executions, and release needs both on record."""
import json

import pytest

from harness import examiner
from harness.product import DiscoveredProduct, NullProduct, ProductError, resolve_inputs, rules_digest
from tests.pipeline_support import RULES, Rig

RISKY = sorted(RULES)[0]


class Product(NullProduct):
    """Says nothing about its domain: two rules, one of them high-risk."""
    def rules(self, brief, findings):
        return dict(RULES)

    def high_risk(self, rules):
        return [RISKY]


def rig_(tmp_path, monkeypatch, product=Product, **kw):
    r = Rig(tmp_path, monkeypatch, **kw)
    r.spec["inputs"] = resolve_inputs(product(), "brief", None)
    return r


def counting(monkeypatch, answer=None):
    """Counts real executions; `answer(n, raw)` may replace what the n-th execution of a case returned."""
    seen, real = {}, examiner.run_case

    def run_case(case, code_dir, timeout=15, meta=None):
        key = json.dumps(case, sort_keys=True)
        seen.setdefault(key, []).append(code_dir)
        raw = real(case, code_dir, timeout, meta)
        return answer(case, len(seen[key]), raw) if answer else raw
    monkeypatch.setattr(examiner, "run_case", run_case)
    return seen


def executions(r, run_id):
    return [x for x in r.ledger(run_id) if x.get("stage") == "check_execution"]


def test_each_high_risk_case_runs_twice_separately_and_both_are_on_record(tmp_path, monkeypatch):
    seen = counting(monkeypatch)
    r = rig_(tmp_path, monkeypatch)
    out = r.run()
    assert out["state"] == "released"
    for key, dirs in seen.items():
        assert len(dirs) == (2 if json.loads(key)["covers"] == RISKY else 1)
        assert len(set(dirs)) == len(dirs)                      # each execution gets its own copy of the code
    lines = executions(r, out["run_id"])
    assert lines and {x["rule"] for x in lines} == {RISKY} and {x["outcome"] for x in lines} == {"ok"}
    assert len({x["execution"] for x in lines}) == len(lines) == 2 * len({x["case"] for x in lines})
    frozen = json.load(open(out["evidence_path"]))["frozen"]
    assert all(x["tree_digest"] == frozen["tree_digest"] and x["checks_blob_sha"] for x in lines)      # the ledger alone says which code and checks
    verdict = json.load(open(out["evidence_path"]))["verdict"]
    assert verdict["runs_per_rule"][RISKY] == 2 and all(len(e["runs"]) == 2 for e in verdict["high_risk"])


def test_ordinary_checks_are_run_and_recorded_as_before(tmp_path, monkeypatch):
    seen = counting(monkeypatch)
    r = Rig(tmp_path, monkeypatch)
    out = r.run()
    assert out["state"] == "released" and all(len(d) == 1 for d in seen.values()) and not executions(r, out["run_id"])


@pytest.mark.parametrize("failing", [1, 2])
def test_either_execution_failing_blocks_release_and_both_are_recorded(tmp_path, monkeypatch, failing):
    counting(monkeypatch, lambda case, n, raw: b"" if case["covers"] == RISKY and n == failing else raw)
    r = rig_(tmp_path, monkeypatch)
    out = r.run()
    assert out["state"] == "failed" and out["reason"] == "verdict_failed"
    lines = executions(r, out["run_id"])
    assert sorted(x["outcome"] for x in lines if x["case"] == lines[0]["case"]) == ["check_failed", "ok"]


def _drop_second(runs):
    del runs[1:]


def _reuse_first(runs):
    runs[1] = dict(runs[0])


@pytest.mark.parametrize("tamper", [_drop_second, _reuse_first, None])
def test_release_refuses_a_verdict_without_two_distinct_executions(tmp_path, monkeypatch, tamper):
    real = examiner.examine

    def examine(*a, **k):
        v = real(*a, **k)
        if tamper:
            tamper(v["executions"][0]["runs"])
        else:
            v["executions"] = []                                # the whole record is missing
        return v                                                # still says passed
    monkeypatch.setattr(examiner, "examine", examine)
    r = rig_(tmp_path, monkeypatch)
    out = r.run()
    assert out["state"] == "failed" and out["release"] is None and ("release", "ok") not in r.stages(out["run_id"])


def test_a_resume_cannot_drop_the_high_risk_label(tmp_path, monkeypatch):
    r = rig_(tmp_path, monkeypatch, cases="not json")
    first = r.run()
    r.spec["inputs"] = resolve_inputs(type("P", (Product,), {"high_risk": lambda self, rules: []})(), "brief", None)
    again = r.run(resume=True)
    assert first["state"] == "failed" and again["state"] == "refused" and again["reason"] == "rules_changed"


@pytest.mark.parametrize("answer", [["no-such-rule"], RISKY, [1], None])
def test_a_malformed_risk_declaration_refuses_the_build(answer):
    p = Product()
    p.high_risk = lambda rules: answer
    with pytest.raises(ProductError) as e:
        resolve_inputs(p, "brief", None)
    assert e.value.code == "bad_risk"


def test_the_label_is_recorded_and_does_not_change_the_rules_digest():
    got = resolve_inputs(Product(), "brief", None)
    assert got.high_risk == (RISKY,) and got.record()["high_risk_rules"] == [RISKY] and got.digest == rules_digest(RULES)
    assert resolve_inputs(NullProductWithRules(), "brief", None).high_risk == ()


class NullProductWithRules(NullProduct):
    def rules(self, brief, findings):
        return dict(RULES)


def test_a_discovered_product_treats_every_rule_as_high_risk():
    assert sorted(DiscoveredProduct().high_risk({"C-1": "a", "D-2": "b"})) == ["C-1", "D-2"]


def test_the_demonstration_money_product_names_its_credit_rules():
    from demo.simworld.product import RULES as CREDIT, CreditDeskProduct
    assert resolve_inputs(CreditDeskProduct(), "brief", None).high_risk == tuple(sorted(CREDIT))
