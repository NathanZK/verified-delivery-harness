"""Generic guards that used to be tested through the Halden product: error classification, argument filtering, release shape,
unreadable webhooks, synthetic orders on a live run, and that the product's tool declaration reaches the world client."""
import httpx
import pytest

from harness import world
from harness.core import Core, RunWorld
from harness.store import Store
from tests.support import ChargeProduct
from tests.test_core_lifecycle import Env, REAL, SYN


def test_an_http_503_inside_an_exception_group_is_recognised_as_unavailable():
    req = httpx.Request("POST", "https://x/mcp")
    err = httpx.HTTPStatusError("boom", request=req, response=httpx.Response(503, request=req))
    assert world._is_503(world.describe_error(ExceptionGroup("unhandled errors in a TaskGroup", [err])))


def test_run_world_sends_only_the_arguments_the_worlds_schema_lists(rig):
    rig.go_live()
    rig.store.kv_set("schemas:run1", {"notes_post": {"properties": {"text": {}, "idempotency_key": {}}}})
    RunWorld(rig.core, "run1").call("notes_post", {"text": "x", "not_in_the_schema": 1}, key="k-b3")
    sent = rig.fw.effects_of("notes_post")[0][2]
    assert set(sent) == {"text"}                                      # the unlisted argument is dropped, the key still goes out
    assert rig.fw.effects_of("notes_post")[0][1] == "k-b3"


@pytest.mark.parametrize("repo,want", [("", None), ("git@github.com:x/y.git", None), ("http://github.com/x/y", None), ("https://github.com/x/y", "https://github.com/x/y")])
def test_the_release_never_sends_an_empty_or_non_https_repo_url(tmp_path, repo, want):
    e = Env(tmp_path)
    e.cfg.repo_url = repo
    e.order("o1", "run1")
    e.wait("o1", "live")
    (call,) = e.calls("mark_build_complete")
    assert call[2]["release"]["repo_url"] == want


@pytest.mark.parametrize("raw", ["[1]", '"text"', '{"type": 5}', '{"type": "x", "data": 3}'])
def test_a_webhook_we_cannot_read_is_recorded_and_closed_never_retried_forever(tmp_path, raw):
    e = Env(tmp_path)
    e.order("o1", "run1"); e.wait("o1", "live")
    assert e.core.accept_webhook("m1", "run1", raw) == "new" and e.core.accept_webhook("m1", "run1", raw) == "seen"     # duplicate: once
    e.core.process_event("m1")
    assert e.store.diags("webhook.malformed") and not e.store.unprocessed_events()


def test_a_synthetic_order_reusing_the_live_run_id_does_not_disable_the_live_run(tmp_path):
    env = Env(tmp_path)
    env.live("o1", "run1")
    env.order("s9", "run1", world=SYN, product_id="P-syn")
    out = env.core.deliver({"request_id": "d1", "product_id": "P-run1", "kind": "work.created",
                            "virtual_now": "2025-12-14T09:00:00Z", "payload": {"account": "acct1"}})
    assert out["status"] == "handled" and [e[2]["amount"] for e in env.fw.effects_of("ledger_charge")] == [100]


def test_the_core_gives_the_products_tool_declaration_to_the_world_client(tmp_path):
    cfg = Env(tmp_path).cfg
    store = Store(str(tmp_path / "other.db"))
    core = Core(cfg, store, ChargeProduct(), commit_fn=lambda: "abc")          # the default world factory, nothing injected
    store.kv_set("worlds:r1", [REAL])
    assert core.world("r1").tools is ChargeProduct.tools
