"""The runbooks are the orchestrator's entire prompt and a security control: golden tests keep them from drifting."""
import os

import pytest

from harness import bridge_exposure, bridge_spool
from harness.pipeline import Pipeline, PipelineConfig
from harness.store import Store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
A = open(os.path.join(ROOT, "docs", "BRIDGE_RUNBOOK.md")).read()
B = open(os.path.join(ROOT, "docs", "BRIDGE_RUNBOOK_EXAMINER.md")).read()


@pytest.mark.parametrize("text,role", [(A, "builder"), (B, "examiner")])
def test_each_runbook_is_a_mechanical_relay_with_the_right_role(text, role):
    assert f"poll --role {role}" in text and "VERBATIM" in text and "ack" in text and "never retry" in text.lower()
    assert "shutdown" in text and "instructions, not restrictions" in text.lower()
    for forbidden in ("list_events", "search_session_transcripts", "export_transcript"):
        assert forbidden in text                                   # named so the orchestrator is told, in so many words, not to use them
    assert "poll --role " + ("examiner" if role == "builder" else "builder") not in text


def test_the_runbooks_name_no_harness_state_and_no_secret():
    for text in (A, B):
        for needle in ("/work/", "ledger/", "evidence/", "HARNESS_GITHUB_TOKEN", "checks.json", "kv", ".claude/projects", "Application Support"):
            assert needle not in text, needle
    assert "Do not start or message any other orchestrator" in A and "never start or message a builder-side session" in B.lower()


def test_the_examiner_runbook_forbids_reading_the_examiners_content_and_the_commands_it_names_exist():
    assert "NEVER read it" in B and "do not copy, summarise or quote" in B.lower()
    assert "python -m harness.bridge_spool poll" in A and "python -m harness.bridge_spool ack" in A


def test_from_env_builds_the_boundary_only_when_a_route_uses_the_desktop_bridge(tmp_path, monkeypatch):
    import json
    from tests.pipeline_support import ROUTES
    monkeypatch.setenv("HARNESS_WORKDIR", str(tmp_path / "work"))
    st = Store(str(tmp_path / "s.db"))
    plain = {r: {**c, "agent": "claude-code"} for r, c in ROUTES.items()}
    assert Pipeline.from_env(st, env={"HARNESS_ROUTES": json.dumps(plain)}).boundary is None
    desk = {r: {**c, "agent": "claude-desktop"} for r, c in ROUTES.items()}
    p = Pipeline.from_env(st, env={"HARNESS_ROUTES": json.dumps(desk), "BRIDGE_SPOOL": str(tmp_path / "spool"), "HARNESS_ATTEST_CHECKS_REPO_PRIVATE_TO_BOT": "1"})
    assert p.boundary is not None and p.boundary.spool.root == str(tmp_path / "spool")
