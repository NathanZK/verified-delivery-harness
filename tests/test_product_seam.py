"""The product seam: the neutral default works end to end, and HARNESS_PRODUCT selects a client product."""
import pytest

from harness.__main__ import load_product
from harness.product import NullProduct
from harness.world import Tools
from tests.test_core_lifecycle import Env, REAL  # noqa: F401  (fixture helpers)
from harness.core import Core


def test_the_default_product_is_the_neutral_one_and_a_spec_selects_another():
    assert isinstance(load_product(""), NullProduct)
    assert type(load_product("tests.support:ChargeProduct")).__name__ == "ChargeProduct"
    with pytest.raises((ImportError, AttributeError)):
        load_product("no.such.module:Thing")
    with pytest.raises(AttributeError):
        load_product("harness.product:Missing")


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
