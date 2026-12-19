"""The generic product for a client the repository has never seen: its rules are the frozen discovery record and nothing else, any
change order is rebuilt, and the builder is shown the world's own tool schemas instead of guessing them."""
import pytest

from harness.product import DiscoveredProduct, ProductError, resolve_inputs, validate_product
from harness.requirements import rules_from
from tests.test_pipeline_core import completes, env_with
from tests.test_requirements_trace import run_order


def test_rules_are_exactly_the_frozen_discovery_record_and_nothing_is_invented(tmp_path):
    env = run_order(tmp_path, "pe.json")                                  # a real discovery run through Core with a scripted model
    rec = env.core.s.kv_get("discovery:run1:o1")["done"]["requirements"]
    p = validate_product(DiscoveredProduct())
    assert p.rules("Build a desk.", {"requirements": rec}) == rules_from(rec) and rules_from(rec)


@pytest.mark.parametrize("findings", [None, {}, {"requirements": {"schema": "other"}}, {"requirements": "x"}])
def test_without_a_usable_record_the_build_is_refused_not_guessed(findings):
    with pytest.raises(ProductError, match="no_rules"):
        resolve_inputs(DiscoveredProduct(), "brief", findings)


def test_any_change_text_is_rebuilt_and_an_empty_one_is_not():
    p = DiscoveredProduct()
    assert p.change_from_text("From now on, post every refund in #approvals too.", "2026-01-05T09:02:30Z")   # the live contract check's text
    assert p.change_from_text("  ", "2026-01-05T09:02:30Z") is None and p.change_from_text(None, "") is None
    assert p.requires_pipeline and p.app == "app:handle"


def test_the_builder_is_shown_the_worlds_service_tools_but_never_the_factory_tools(tmp_path):
    e = env_with(tmp_path, {"state": "released", "reason": "", "release": {"commit": "f" * 40, "repo_url": "https://github.com/bot/p"}})
    e.order("o1", "run1")
    e.wait("o1", "live")
    brief = e.stub.specs[0]["brief"]
    assert "charge desk" in brief and "World service tools" in brief and "ledger_charge" in brief
    assert not any(t in brief for t in ("mark_build_complete", "ask_person", "report_change_live", "practice_reset")) and completes(e)


def test_an_app_is_never_built_without_the_worlds_tool_inventory(tmp_path):
    e = env_with(tmp_path, {"state": "released", "reason": "", "release": {"commit": "f" * 40, "repo_url": "https://github.com/bot/p"}})
    e.fw.fail["__list_tools__"] = ["refuse"] * 5
    e.order("o1", "run1")
    e.wait("o1", "failed")
    assert e.stub.specs == [] and not completes(e)
    assert any(d["kind"] == "world.tools_unlisted" for d in e.core.s.query("SELECT kind FROM diagnostics"))


def test_the_harness_refuses_to_start_this_product_without_the_pipeline(monkeypatch, tmp_path):
    from harness.__main__ import main
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TRANSPORT", "https"); monkeypatch.setenv("HARNESS_PRODUCT", "harness.product:DiscoveredProduct"); monkeypatch.delenv("PIPELINE", raising=False)
    with pytest.raises(SystemExit, match="PIPELINE=1"):
        main()


def test_the_builder_is_shown_how_sim_hours_delivers_work(tmp_path):
    """view.scenario.instruction_md holds the message kinds and payloads; an app built without it routes none of them."""
    e = env_with(tmp_path, {"state": "released", "reason": "", "release": {"commit": "f" * 40, "repo_url": "https://github.com/bot/p"}})
    e.fw.view_extra = {"scenario": {"instruction_md": "Tickets arrive as `ticket.created`."}}
    e.order("o1", "run1")
    e.wait("o1", "live")
    assert "ticket.created" in e.stub.specs[0]["brief"]
