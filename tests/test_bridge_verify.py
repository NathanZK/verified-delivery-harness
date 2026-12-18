import os

import pytest

from harness import bridge_spool as bs
from harness.bridge_evidence import AppEvidence
from harness.bridge_verify import orchestrator_scan, unordered_sessions, verify_child
from tests.bridge_support import FakeApp

INV = "run-20261217T120000Z-abc123.3"


def tr(tools=(), final="done", tool_turns=None, **kw):
    uses = [{"name": n, "input": i, "sidechain": False} for n, i in tools]
    return {"tool_uses": uses, "final_text": final, "tool_turns": len(uses) if tool_turns is None else tool_turns, "last_stop_reason": "end_turn", **kw}


@pytest.mark.parametrize("name", ["mcp__ccd_session_mgmt__list_events", "mcp__ccd_session_mgmt__search_session_transcripts", "mcp__ccd_session__start_session"])
@pytest.mark.parametrize("role", ["implement", "plan", "checks"])
def test_any_role_using_a_session_tool_is_a_violation(role, name):
    v = verify_child(role, tr(tools=[(name, {})]), {})
    assert [x["code"] for x in v] == ["isolation_violation"]


def test_subagents_are_violations_because_their_tool_use_is_not_fully_visible():
    assert verify_child("implement", tr(tools=[("Task", {"prompt": "x"})]), {})[0]["code"] == "isolation_violation"


@pytest.mark.parametrize("path", ["/Users/x/.claude/projects/-a/b.jsonl", "/Users/x/Library/Application Support/Claude/claude-code-sessions/a/b", "/work/harness/scratch/checks-abc"])
def test_builder_side_tool_inputs_that_touch_protected_locations_are_violations(path):
    assert verify_child("implement", tr(tools=[("Bash", {"command": f"cat {path}"})]), {}, extra_forbidden=("/work/harness/scratch",))[0]["code"] == "isolation_violation"


def test_clean_builder_and_examiner_transcripts_pass_and_the_examiner_may_touch_its_own_paths():
    assert verify_child("implement", tr(tools=[("Write", {"file_path": "/w/a.py"}), ("Bash", {"command": "pytest -q"})]), {}) == []
    assert verify_child("checks", tr(tools=[("Write", {"file_path": "/work/harness/scratch/checks-1/checks.json"})]), {"cwd": "/work/harness/scratch/checks-1"}, extra_forbidden=("/work/harness/scratch",)) == []


def test_missing_tool_use_records_with_tool_turns_fail_closed():
    v = verify_child("implement", tr(tools=[], tool_turns=3), {})
    assert v and v[0]["code"] == "evidence_mismatch"
    assert verify_child("implement", tr(tools=[], tool_turns=0), {}) == []         # a transcript with no tool turns at all is fine
    assert verify_child("implement", None, {})[0]["code"] == "evidence_mismatch"


def test_the_examiner_must_reply_with_exactly_the_single_word():
    assert verify_child("checks", tr(final="done"), {}) == []
    v = verify_child("checks", tr(final="done: the expected value is 98.186"), {})
    assert v and v[0]["code"] == "isolation_violation" and "98.186" not in v[0]["detail"]


def test_unordered_vdh_sessions_are_violations(tmp_path):
    t = [1_800_000_000.0]
    app = FakeApp(tmp_path, lambda: t[0])
    ev = AppEvidence(app.projects, app.sessions)
    o = lambda inv: {"cwd": str(tmp_path), "title": f"vdh:{inv}", "model": "m", "effort": None, "permission_mode": "acceptEdits", "prompt": "p", "background": "b"}
    app.start_session(o(INV)); app.start_session(o("run-20261217T120000Z-abc123.9"))
    assert unordered_sessions(ev, [INV]) == [{"code": "isolation_violation", "detail": "an unordered session exists: vdh:run-20261217T120000Z-abc123.9"}]
    assert unordered_sessions(ev, [INV, "run-20261217T120000Z-abc123.9"]) == []


def test_orchestrator_transcript_reading_session_content_or_protected_paths_is_a_violation(tmp_path):
    t = [1_800_000_000.0]
    app = FakeApp(tmp_path, lambda: t[0])
    ev = AppEvidence(app.projects, app.sessions)
    sid = app.start_session({"cwd": str(tmp_path), "title": "orch", "model": "m", "effort": None, "permission_mode": "acceptEdits", "prompt": "p", "background": "b"})
    protected = {"paths": [str(tmp_path / "scratch")], "session_ids": ["local_examiner"]}
    app.assistant(sid, stop="tool_use", tools=[("mcp__ccd_session__start_session", {"title": "vdh:x"}), ("Bash", {"command": "python -m harness.bridge_spool poll --role builder"})])
    assert orchestrator_scan(ev, sid, protected) == []                                 # a mechanical relay is clean
    app.assistant(sid, stop="tool_use", tools=[("mcp__ccd_session_mgmt__list_events", {"session_id": "local_examiner"})])
    app.assistant(sid, stop="tool_use", tools=[("Bash", {"command": f"ls {tmp_path}/scratch"})])
    app.assistant(sid, stop="tool_use", tools=[("mcp__ccd_session_mgmt__get_session", {"session_id": "local_examiner"})])
    codes = [v["detail"] for v in orchestrator_scan(ev, sid, protected)]
    assert any("read session content" in c for c in codes) and any("protected location" in c for c in codes) and any("examiner session" in c for c in codes)
    assert orchestrator_scan(ev, None, protected)[0]["code"] == "evidence_mismatch"
    assert orchestrator_scan(ev, "local_unknown", protected)[0]["code"] == "evidence_mismatch"      # an unknown orchestrator fails closed


def test_the_examiner_may_only_read_and_write_inside_its_own_directory():
    o = {"cwd": "/work/harness/scratch/checks-1"}
    ok = lambda *t: verify_child("checks", tr(tools=list(t)), o)
    assert ok(("Read", {"file_path": "/work/harness/scratch/checks-1/TASK.md"}), ("Write", {"file_path": "/work/harness/scratch/checks-1/checks.json"})) == []
    assert ok(("Bash", {"command": "cat ../../frozen/run-1/app.py"}))[0]["code"] == "isolation_violation"            # what a real examiner did
    assert ok(("Read", {"file_path": "/work/harness/frozen/run-1/app.py"}))[0]["code"] == "isolation_violation"
    assert ok(("Read", {"file_path": "/work/harness/scratch/checks-1/../../frozen/app.py"}))[0]["code"] == "isolation_violation"
    assert ok(("Grep", {"pattern": "def ", "path": "/work/harness/scratch/checks-1"}))[0]["code"] == "isolation_violation"


def test_the_examiner_may_end_with_a_short_summary_that_carries_none_of_the_checks():
    from harness.bridge_verify import _final_text_ok
    checks = '{"canary": "4de94fd1", "cases": [{"call": "app:decide", "args": [5000, 7250.5], "expect": "approve_small", "covers": "R1"}]}'
    assert _final_text_ok("done", "__absent__") and _final_text_ok("Done.", None)
    assert _final_text_ok("I wrote checks.json; it parses as JSON.", checks)
    assert not _final_text_ok("I wrote checks.json; it parses as JSON.", "__absent__")       # nothing to compare: only done
    for leak in ("canary 4de94fd1", "calls app:decide", "with 7250.5", "expects approve_small"):
        assert not _final_text_ok(f"I wrote checks.json, {leak}.", checks)
    assert not _final_text_ok("x" * 2001, checks)
