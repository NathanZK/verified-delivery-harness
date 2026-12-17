"""The product seam: HARNESS_PRODUCT selects a product, there is no silent default, and a product's inputs are validated and recorded."""
import pytest

from harness.core import Core
from harness.product import NullProduct, ProductError, load_product, resolve_inputs, rules_digest, validate_rules
from harness.world import Tools
from tests.test_core_lifecycle import Env, REAL  # noqa: F401  (fixture helpers)


def test_an_unset_or_unknown_product_refuses_instead_of_falling_back():
    for bad in ("", "  ", "no.such.module:Thing", "harness.product:Missing", "nocolon", ":X", "tests.support:"):
        with pytest.raises(ProductError) as e:
            load_product(bad)
        assert e.value.code in ("no_product", "unknown_product")
    assert isinstance(load_product("null"), NullProduct)                 # the do-nothing product is an explicit choice
    assert type(load_product("tests.support:ChargeProduct")).__name__ == "ChargeProduct"


def test_a_class_that_is_not_a_product_is_refused():
    with pytest.raises(ProductError) as e:
        load_product("tests.test_product_seam:NotAProduct")
    assert e.value.code == "bad_product"


class NotAProduct:
    name = "x"                                                            # no version_label / mold / change_from_text / make_desk


def test_a_product_that_declares_no_tools_gets_the_empty_tool_policy():
    assert NullProduct.tools == Tools() and not NullProduct.tools.mutating


def test_the_neutral_product_goes_live_and_acknowledges_every_delivery(tmp_path):
    env = Env(tmp_path)
    env.core = Core(env.cfg, env.store, NullProduct(), world_factory=env._factory, commit_fn=lambda: "abc1234")
    st = env.live()
    assert st["state"] == "live" and st["release"] == "1.0.0"
    assert (tmp_path / "ev" / "mold" / "generic.md").exists()
    out = env.core.deliver({"request_id": "d1", "product_id": "P-run1", "kind": "anything.at.all", "virtual_now": "2025-12-14T09:00:00Z", "payload": {}})
    assert out["status"] == "handled" and "No action for kind anything.at.all" in out["summary"]
    assert env.store.diags("deliver.unknown_kind")


@pytest.mark.parametrize("rules", [None, {}, [], "text", {"": "x"}, {"a b": "x"}, {"a": ""}, {"a": "  "}, {"a": 3}, {"a": "x" * 4001}, {f"r{i}": "x" for i in range(201)}])
def test_malformed_rules_are_refused(rules):
    with pytest.raises(ProductError) as e:
        validate_rules(rules)
    assert e.value.code in ("no_rules", "bad_rules")


class P(NullProduct):
    def rules(self, brief, findings):
        return {"a": "text a", "b": "text b"}


def test_resolved_inputs_carry_a_digest_that_follows_the_rules_not_their_order():
    one = resolve_inputs(P(), "", None)
    assert one.digest == rules_digest({"b": "text b", "a": "text a"}) and one.record()["rule_ids"] == ["a", "b"]
    class Q(P):
        def rules(self, brief, findings):
            return {"a": "text a CHANGED", "b": "text b"}
    assert resolve_inputs(Q(), "", None).digest != one.digest


def test_a_product_without_rules_or_whose_rules_raise_is_refused_without_leaking_the_error():
    with pytest.raises(ProductError) as e:
        resolve_inputs(NullProduct(), "", None)
    assert e.value.code == "no_rules"
    class Boom(P):
        def rules(self, brief, findings):
            raise RuntimeError("secret-looking detail")
    with pytest.raises(ProductError) as e:
        resolve_inputs(Boom(), "", None)
    assert e.value.code == "rules_failed" and "secret-looking" not in str(e.value)


@pytest.mark.parametrize("cons", [{"nope": 1}, {"budget_seconds": 0}, {"budget_seconds": -5}, {"budget_agent_runs": True}, {"budget_seconds": "9"}, "x"])
def test_malformed_constraints_are_refused(cons):
    class C(P):
        constraints = cons
    with pytest.raises(ProductError) as e:
        resolve_inputs(C(), "", None)
    assert e.value.code == "bad_constraints"


def test_rule_ids_must_match_fully_and_constraints_must_be_finite_whole_numbers():
    with pytest.raises(ProductError):
        validate_rules({"a\n": "x"})
    for cons in ({"budget_seconds": float("inf")}, {"budget_agent_runs": float("nan")}, {"budget_agent_runs": 0.5}):
        class C(P):
            constraints = cons
        with pytest.raises(ProductError):
            resolve_inputs(C(), "", None)
    assert rules_digest({"a": "\ud800"})                                 # a lone surrogate no longer crashes the digest
