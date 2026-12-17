"""The factory works for different kinds of software without a harness change, and the factory/product boundary holds.

Two unrelated demonstration products (examples/temperature, examples/slugify) go through the SAME harness code: product-owned rules, acceptance
criteria and instructions in; recorded digests, a gated release and the right desk out. Nothing here edits harness/.
"""
import json
import os
import re
import subprocess

import pytest

from examples.slugify.product import BRIEF as SLUG_BRIEF, SlugProduct
from examples.temperature.product import BRIEF as TEMP_BRIEF, TemperatureProduct
from harness.core import Core
from harness.pipeline import tree_digest
from harness.product import ProductInputs, resolve_inputs, rules_digest
from harness.store import scope
from tests.pipeline_support import BOT, CASES as TEMP_CASES, GOOD as TEMP_GOOD, TESTS as TEMP_TESTS, Rig
from tests.test_core_lifecycle import Env

SLUG_GOOD = "import re\n\n\ndef slugify(text):\n    return re.sub(r\"[^a-z0-9]+\", \"-\", text.lower()).strip(\"-\")\n"
SLUG_TESTS = "from slugs import slugify\n\n\ndef test_basic():\n    assert slugify('Hello World') == 'hello-world'\n"
S = "slugs:slugify"
SLUG_CASES = {"cases": [{"call": S, "args": ["Hello World"], "expect": "hello-world", "covers": "lower"},
                        {"call": S, "args": ["a  --  b"], "expect": "a-b", "covers": "separator"},
                        {"call": S, "args": ["  x! "], "expect": "x", "covers": "trim"},
                        {"call": S, "args": ["!!!"], "expect": "", "covers": "empty"}]}
T = "temperature:celsius_to_fahrenheit"
TEMP_CHECKS = {"cases": [{"call": T, "args": [0], "expect": 32, "covers": "c2f"}, {"call": T, "args": [-40], "expect": -40, "covers": "negative"},
                         {"call": T, "args": [37], "expect": 98.6, "tol": 1e-6, "covers": "fractional"}]}

PRODUCTS = {
    "temperature": (TemperatureProduct, TEMP_BRIEF, {"temperature.py": TEMP_GOOD, "test_temperature.py": TEMP_TESTS}, TEMP_CHECKS),
    "slugify": (SlugProduct, SLUG_BRIEF, {"slugs.py": SLUG_GOOD, "test_slugs.py": SLUG_TESTS}, SLUG_CASES),
}


def build(tmp_path, monkeypatch, name, **cfg):
    cls, brief, files, cases = PRODUCTS[name]
    product = cls()
    rig = Rig(tmp_path, monkeypatch, cases=cases, builder_files=files, planted=product.planted, **cfg)
    inputs = resolve_inputs(product, brief, None)
    rig.spec = {"product": name, "order_id": f"order-{name}", "brief": brief, "rules": inputs.rules, "inputs": inputs, "planted": product.planted}
    return rig, product, inputs


@pytest.mark.parametrize("name", sorted(PRODUCTS))
def test_each_product_is_built_gated_and_released_by_the_same_harness(tmp_path, monkeypatch, name):
    rig, product, inputs = build(tmp_path, monkeypatch, name)
    out = rig.run()
    assert out["state"] == "released", out
    lines = [l for l in rig.ledger(out["run_id"])]
    assert lines and all(l["rules_digest"] == inputs.digest and l["rules_version"] == product.rules_version for l in lines)     # what the run was judged against
    ev = json.load(open(out["evidence_path"]))
    assert ev["product_inputs"]["rule_ids"] == sorted(inputs.rules) and ev["product_inputs"]["rules_source"] == product.rules_source
    assert ev["verdict"]["failed"] == 0
    assert {p["id"]: p["status"] for p in ev["planted"]} == {m["id"]: "caught" for m in product.planted}       # the product's own planted bugs, all caught
    # the released files are exactly the frozen and evaluated ones
    run_id = out["run_id"]
    frozen = rig.store.kv_get(scope(run_id, "step:freeze"))["tree_digest"]
    evaluated = rig.store.kv_get(scope(run_id, "step:evaluate"))["tree_digest"]
    bare = next(r["clone_url"][7:] for n, r in rig.gh.repos.items() if not n.endswith("vdh-checks"))
    git = lambda *a: subprocess.run(["git", "--git-dir", bare, *a], capture_output=True, text=True, check=True).stdout
    shipped = {f: git("show", f"main:{f}") for f in git("ls-tree", "-r", "--name-only", "main").split()}
    assert frozen == evaluated == tree_digest(shipped)


def test_the_two_products_are_recorded_against_different_criteria_by_the_same_code(tmp_path, monkeypatch):
    digests = {}
    for name in PRODUCTS:
        sub = tmp_path / name; sub.mkdir()
        rig, product, inputs = build(sub, monkeypatch, name)
        assert rig.run()["state"] == "released"
        digests[name] = inputs.digest
    assert digests["temperature"] != digests["slugify"] and len(set(digests.values())) == 2


def test_checks_for_another_products_rules_cannot_pass_the_gate(tmp_path, monkeypatch):
    rig, product, inputs = build(tmp_path, monkeypatch, "slugify")
    rig.checker.scripts = [{"checks.json": TEMP_CASES}]                       # the examiner wrote checks for a different product's rules
    out = rig.run()
    assert out["state"] == "failed" and out["reason"] == "incomplete_checks" and out["release"] is None


def test_a_resume_with_different_rules_is_refused(tmp_path, monkeypatch):
    rig, product, inputs = build(tmp_path, monkeypatch, "slugify")
    rig.kill()
    first = rig.run()
    assert first["state"] == "stopped"
    os.remove(os.path.join(rig.cfg.control_dir, "KILL"))
    changed = {**inputs.rules, "lower": "`slugs.slugify(text)` upper-cases the text."}
    rig.spec = {**rig.spec, "rules": changed, "inputs": ProductInputs(changed, rules_digest(changed))}
    again = rig.run(resume=True)
    assert again["state"] == "refused" and again["reason"] == "rules_changed" and not rig.builder.prompts


def test_inputs_that_disagree_with_the_rules_handed_over_are_refused(tmp_path, monkeypatch):
    rig, _, inputs = build(tmp_path, monkeypatch, "slugify")
    rig.spec["rules"] = {**inputs.rules, "lower": "something else"}            # recorded digest would not be what is judged
    out = rig.run()
    assert out["state"] == "refused" and out["reason"] == "bad_rules" and not rig.builder.prompts


def test_the_pipeline_itself_refuses_missing_or_malformed_rules(tmp_path, monkeypatch):
    for bad, code in ((None, "no_rules"), ({}, "no_rules"), ({"bad id": "x"}, "bad_rules"), ({"a": ""}, "bad_rules")):
        sub = tmp_path / re.sub(r"\W", "_", repr(bad)); sub.mkdir()
        rig, _, _ = build(sub, monkeypatch, "slugify")
        rig.spec = {**rig.spec, "rules": bad}
        out = rig.run()
        assert out["state"] == "refused" and out["reason"] == code and not rig.builder.prompts and not rig.gh.writes()


def test_product_constraints_can_only_tighten_the_harness_budget(tmp_path, monkeypatch):
    rig, product, inputs = build(tmp_path, monkeypatch, "slugify", budget_runs=12)
    rig.spec["inputs"] = ProductInputs(inputs.rules, inputs.digest, constraints={"budget_agent_runs": 2})
    out = rig.run()
    assert out["state"] == "stopped" and out["reason"] == "budget_runs" and len(rig.analyst.prompts) + len(rig.planner.prompts) + len(rig.builder.prompts) == 2
    sub = tmp_path / "raise"; sub.mkdir()
    rig2, _, inputs2 = build(sub, monkeypatch, "slugify", budget_runs=2)
    rig2.spec["inputs"] = ProductInputs(inputs2.rules, inputs2.digest, constraints={"budget_agent_runs": 99})   # asking for more than the harness allows
    assert rig2.run()["reason"] == "budget_runs"


def test_instructions_reach_the_builder_and_never_the_examiner(tmp_path, monkeypatch):
    rig, product, inputs = build(tmp_path, monkeypatch, "temperature")
    assert rig.run()["state"] == "released"
    assert "Product instructions" in rig.builder.prompts[0] and product.instructions in rig.builder.prompts[0]
    assert not any(product.instructions in p for p in rig.checker.prompts)


# ---- Core: the right product's desk serves its own deliveries --------------------------------------------------------------------

@pytest.mark.parametrize("cls,kind,payload,summary", [(TemperatureProduct, "convert.c2f", {"c": 100}, "212"), (SlugProduct, "text.slugify", {"text": " Hello, World! "}, "hello-world")])
def test_core_serves_each_products_deliveries_through_its_own_desk(tmp_path, cls, kind, payload, summary):
    env = Env(tmp_path)
    env.core = Core(env.cfg, env.store, cls(), world_factory=env._factory, commit_fn=lambda: "abc1234")
    assert env.live()["state"] == "live"
    out = env.core.deliver({"request_id": "d1", "product_id": "P-run1", "kind": kind, "virtual_now": "2025-12-14T09:00:00Z", "payload": payload})
    assert out["status"] == "handled" and out["summary"] == summary
    other = "text.slugify" if kind == "convert.c2f" else "convert.c2f"
    miss = env.core.deliver({"request_id": "d2", "product_id": "P-run1", "kind": other, "virtual_now": "2025-12-14T09:00:00Z", "payload": {}})
    assert "No action for kind" in miss["summary"]                          # one product's kind is not silently handled by another's desk


def test_core_refuses_to_build_on_invalid_product_rules_and_never_asks_the_pipeline(tmp_path):
    class Bad(TemperatureProduct):
        def rules(self, brief, findings):
            return {"not a valid id": "text"}
    class Spy:
        calls = 0
        def run(self, *a, **k):
            Spy.calls += 1
    env = Env(tmp_path)
    env.core = Core(env.cfg, env.store, Bad(), world_factory=env._factory, commit_fn=lambda: "abc1234", pipeline=Spy())
    env.order("o1", "run1")
    st = env.wait("o1", "failed")
    assert "refused: bad_rules" in st["note"] and Spy.calls == 0 and not env.calls("mark_build_complete")


# ---- the boundary stays a boundary -------------------------------------------------------------------------------------------------

DOMAIN_WORDS = re.compile(r"refund|halden|helpdesk|help desk|payments_|teamchat|customer|\bticket|\bsku\b|invoice|\bcents?\b", re.I)


def test_no_domain_vocabulary_in_the_generic_harness():
    root = os.path.join(os.path.dirname(os.path.dirname(__file__)), "harness")
    hits = []
    for dp, _, fs in os.walk(root):
        for f in fs:
            if f.endswith(".py"):
                for n, line in enumerate(open(os.path.join(dp, f), encoding="utf-8"), 1):
                    if DOMAIN_WORDS.search(line) and "legacy-names" not in line:
                        hits.append(f"{f}:{n}: {line.strip()[:90]}")
    assert hits == [], "product vocabulary leaked into the harness:\n" + "\n".join(hits)


def test_the_harness_imports_no_product_or_test_code():
    root = os.path.join(os.path.dirname(os.path.dirname(__file__)), "harness")
    bad = []
    for dp, _, fs in os.walk(root):
        for f in fs:
            if f.endswith(".py"):
                for n, line in enumerate(open(os.path.join(dp, f), encoding="utf-8"), 1):
                    if re.match(r"\s*(from|import)\s+(examples|tests)\b", line):
                        bad.append(f"{f}:{n}")
    assert bad == []
