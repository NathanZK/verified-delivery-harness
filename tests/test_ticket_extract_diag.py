"""Diagnostics around ticket-text extraction: structure only, and no change to what is extracted or decided."""
import json
from types import SimpleNamespace as NS

import pytest

from harness.halden import adapters as ad
from harness.shape import candidate_report
from harness.world import WorldPair, _from_mcp
from tests.fakes import FakeWorld
from tests.test_pipeline_interim import Env

MSG = "I bought a rain jacket for jane.doe@example.com and the zip broke. Order A-1001, card 4111 1111 1111 1111."
INNER = {"text": MSG, "ticket": {"text": MSG, "id": "TK-101", "customer": "CUST-9812", "channel": "email"}}
SECRETS = ["jane.doe@example.com", "4111", "A-1001", "TK-101", "CUST-9812", "rain jacket"]


def env_with_ticket_response(tmp_path, build):
    """An Env whose world answers helpdesk_get_ticket with `build(MCP-like result)`, converted by the real _from_mcp / unwrap path."""
    fw = FakeWorld()
    env = Env(tmp_path, fw=fw)

    def factory(w):
        pair = WorldPair("https://w", "F", "A", sleep=lambda s: None, observer=env.core._observe_world,
                         transport=lambda token, tool, args: (_from_mcp(build(), tool, token, tap=pair._tap) if tool == "helpdesk_get_ticket"
                                                              else fw.transport(token, tool, args)))
        return pair
    env.core.world_factory = factory
    env.live()
    return env


def deliver(env, tid="TK-101"):
    return env.core.deliver({"request_id": tid, "kind": "ticket.created", "product_id": "P-run1", "virtual_now": "2025-12-14T10:00:00Z",
                             "payload": {"ticket_id": tid, "order_id": "A-1001"}})


def mcp(content=None, structured=None, resource=False):
    parts = [NS(type="resource", resource=NS(text=t, uri="x")) if resource else NS(type="text", text=t) for t in (content or [])]
    return NS(content=parts, structuredContent=structured, isError=False)


def dumped(x):
    return json.dumps(x, default=str)


FOUND = [("structured flat", lambda: mcp(structured=INNER)),
         ("structured envelope", lambda: mcp(structured={"ok": True, "data": INNER, "error": None, "grade": None})),
         ("text json flat", lambda: mcp([json.dumps(INNER)]))]
NOT_FOUND = [("ok + result", lambda: mcp(structured={"ok": True, "result": INNER}), ["result.text", "result.ticket.text"]),
             ("structured {result}", lambda: mcp(structured={"result": INNER}), ["result.text", "result.ticket.text"]),
             ("envelope data {result}", lambda: mcp(structured={"ok": True, "data": {"result": INNER}, "error": None, "grade": None}),
              ["result.text", "result.ticket.text"]),
             ("text json ok+result", lambda: mcp([json.dumps({"ok": True, "result": INNER})]), ["result.text", "result.ticket.text"]),
             ("embedded resource", lambda: mcp([json.dumps(INNER)], resource=True), []),
             ("nothing at all", lambda: mcp([]), [])]


@pytest.mark.parametrize("name,build", FOUND, ids=[n for n, _ in FOUND])
def test_a_shape_the_extractor_reads_is_reported_as_found_and_still_processed(tmp_path, name, build):
    env = env_with_ticket_response(tmp_path, build)
    res = deliver(env)
    assert "ticket text unavailable" not in res["summary"] if isinstance(res, dict) else "ticket text unavailable" not in res.summary
    d = env.store.diags("ticket.extract")
    assert d and d[0]["ok"] is True and d[0]["candidates"]["text"].startswith("str:")
    assert not env.store.diags("ticket.fetch_failed")


@pytest.mark.parametrize("name,build,paths", NOT_FOUND, ids=[n for n, _, _ in NOT_FOUND])
def test_a_shape_the_extractor_cannot_read_is_reported_with_where_the_text_is_and_behaviour_is_unchanged(tmp_path, name, build, paths):
    env = env_with_ticket_response(tmp_path, build)
    res = deliver(env)
    summary = res["summary"] if isinstance(res, dict) else res.summary
    assert "ticket text unavailable" in summary                                 # extraction is exactly as before: the ticket is handed over
    assert env.store.diags("ticket.fetch_failed")[0]["err"] == "empty text"
    d = env.store.diags("ticket.extract")[0]
    assert d["ok"] is False and set(d["candidates"].values()) == {"missing"}      # every path the extractor reads was absent ...
    assert [p["path"] for p in d["text_paths"] if p["len"].startswith("str:2")] == [p for p in paths if p.endswith("text")] or not paths
    for p in paths:
        assert any(t["path"] == p for t in d["text_paths"])                      # ... and the diagnostic says where the text is instead
    assert set(d["candidates"]) == set(ad.GET_TEXT_PATHS)
    shape = env.store.diags("world.shape")
    assert shape and shape[0]["transport"] is not None                           # the raw MCP result was described before conversion


def test_the_mcp_level_facts_are_recorded_for_each_shape(tmp_path):
    env = env_with_ticket_response(tmp_path, lambda: mcp([json.dumps({"ok": True, "result": INNER})]))
    deliver(env)
    t = env.store.diags("world.shape")[0]["transport"]
    assert t["has_structured_content"] is False and t["content_parts"] == 1 and t["content"][0]["type"] == "text"
    assert t["content"][0]["json"]["result"]["text"] == "str:21-200" and t["content"][0]["json"]["ok"] == "bool"
    env2 = env_with_ticket_response(tmp_path / "b", lambda: mcp(structured={"result": INNER})) if (tmp_path / "b").mkdir() is None else None
    deliver(env2)
    t2 = env2.store.diags("world.shape")[0]["transport"]
    assert t2["has_structured_content"] is True and t2["structured"]["result"]["text"] == "str:21-200" and t2["content_parts"] == 0
    env3 = env_with_ticket_response(tmp_path / "c", lambda: mcp([json.dumps(INNER)], resource=True)) if (tmp_path / "c").mkdir() is None else None
    deliver(env3)
    t3 = env3.store.diags("world.shape")[0]["transport"]
    assert t3["content"][0] == {"type": "resource", "resource_text": "str:201+"}      # text one level down is visible, not lost


@pytest.mark.parametrize("name,build", [(n, b) for n, b in FOUND] + [(n, b) for n, b, _ in NOT_FOUND], ids=lambda x: x if isinstance(x, str) else "")
def test_no_diagnostic_contains_a_value(tmp_path, name, build):
    env = env_with_ticket_response(tmp_path, build)
    deliver(env)
    logged = dumped([env.store.diags("ticket.extract"), env.store.diags("world.shape")])       # the new diagnostics only
    for s in SECRETS + [MSG[:25]]:
        assert s not in logged, s


def test_each_distinct_outcome_is_recorded_once_and_the_total_is_bounded(tmp_path):
    env = env_with_ticket_response(tmp_path, lambda: mcp(structured={"result": INNER}))
    for i in range(5):
        deliver(env, f"TK-{200 + i}")
    assert len(env.store.diags("ticket.extract")) == 1
    assert len(env.store.diags("ticket.fetch_failed")) == 5                           # the existing per-ticket diagnostic is untouched


def test_candidate_report_states_missing_blank_other_and_text_without_values():
    r = candidate_report({"text": "", "ticket": {"text": MSG, "body": 5}, "message": ["x"]}, ad.GET_TEXT_PATHS, ad.dig)
    assert r == {"text": "str:blank", "ticket.text": "str:21-200",
                 "ticket.body": "not_a_string:int", "body": "missing", "message": "not_a_string:list", "ticket.message": "missing"}
    assert MSG not in dumped(r)


def test_extraction_behaviour_is_unchanged_for_every_documented_and_wrapped_shape():
    for resp, expect in ((INNER, True), ({"result": INNER}, False), ({"ok": True, "result": INNER}, False), ({"text": "", "ticket": {"text": MSG}}, True),
                         ({}, False)):
        assert bool(ad.ticket_from_get(resp, "TK-101").text.strip()) is expect
