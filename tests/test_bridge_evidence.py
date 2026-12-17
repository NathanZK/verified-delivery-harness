import json
import os

import pytest

from harness import bridge_spool as bs
from harness.bridge_evidence import AppEvidence, EvidenceError, prompt_matches, to_epoch
from tests.bridge_support import FakeApp, iso

INV = "run-20261217T120000Z-abc123.3"


@pytest.fixture
def env(tmp_path):
    t = [1_800_000_000.0]
    app = FakeApp(tmp_path, lambda: t[0])
    sp = bs.Spool(str(tmp_path / "spool"), clock=lambda: t[0])
    cwd = str(tmp_path / "ws"); os.makedirs(cwd)
    o = sp.make_order(inv=INV, run="r", role="implement", nonce="a" * 16, cwd=cwd, model="haiku", effort="low", permission_mode="acceptEdits", deadline_epoch=t[0] + 900)
    ev = AppEvidence(app.projects, app.sessions)
    return t, app, o, ev, cwd


def test_record_found_by_title_and_realpath_cwd_with_an_allowlist(env, tmp_path):
    t, app, o, ev, cwd = env
    assert ev.find_record(INV, cwd) is None
    sid = app.start_session(o)
    app.update_record(sid, oauthToken="SECRET-SHOULD-NOT-BE-COPIED", postTurnSummary={"x": "secret summary"})
    r = ev.find_record(INV, cwd)
    assert r["session_id"] == sid and r["effort"] == "low" and r["permission_mode"] == "acceptEdits" and r["created_at_epoch"] == t[0]
    assert not any("SECRET" in json.dumps(v, default=str) for v in r.values())                  # only allowlisted fields leave the module
    link = str(tmp_path / "link"); os.symlink(cwd, link)
    assert ev.find_record(INV, link)["session_id"] == sid                                       # cwd is compared by realpath


def test_two_matching_records_and_other_titles(env):
    t, app, o, ev, cwd = env
    app.start_session(o)
    app.start_session(dict(o, title="vdh:other"))
    assert ev.find_record(INV, cwd)["title"] == f"vdh:{INV}"
    app.start_session(o)
    with pytest.raises(EvidenceError):
        ev.find_record(INV, cwd)
    assert len(ev.records_with_title_prefix("vdh:")) == 3


def test_transcript_by_cli_id_is_exact_and_unreadable_ids_are_refused(env, tmp_path):
    t, app, o, ev, cwd = env
    sid = app.start_session(o)
    cli = app.record(sid)["cliSessionId"]
    assert ev.transcript_path(cli) == app.transcript(sid)
    assert ev.transcript_path("nope") is None
    for bad in ("", "../x", "a/b", ".hidden", None):
        with pytest.raises(EvidenceError):
            ev.transcript_path(bad)
    other = os.path.join(app.projects, "-elsewhere"); os.makedirs(other)
    open(os.path.join(other, f"{cli}.jsonl"), "w").write("{}")
    with pytest.raises(EvidenceError):
        ev.transcript_path(cli)                                                                 # the same id in two places is ambiguous


def test_prompt_and_nonce_are_checked_against_the_ordered_text(env):
    t, app, o, ev, cwd = env
    sid = app.start_session(o)
    tr = ev.read_transcript(app.transcript(sid))
    line = bs.prompt_line(INV, "a" * 16, "implement")
    assert prompt_matches(tr, line, bs.FIXED_PROMPT)
    assert not prompt_matches(tr, bs.prompt_line(INV, "b" * 16, "implement"), bs.FIXED_PROMPT)            # a different nonce
    sid2 = app.start_session(dict(o, prompt=f"{line}\nDo something else entirely."))
    assert not prompt_matches(ev.read_transcript(app.transcript(sid2)), line, bs.FIXED_PROMPT)           # prompt substitution


def test_identity_tokens_and_completion_signals_from_the_transcript(env):
    t, app, o, ev, cwd = env
    sid = app.start_session(o)
    app.assistant(sid, model="claude-haiku-5-5", mid="m1", stop="tool_use", tools=[("Write", {"file_path": "x"})], usage=(100, 20))
    app.assistant(sid, model="claude-haiku-5-5", mid="m1", stop="tool_use", tools=[("Write", {"file_path": "x"})], usage=(100, 20))   # streamed duplicate id
    app.assistant(sid, model="<synthetic>", mid="s1", stop="stop_sequence", text="x", usage=(999, 999))                                    # excluded
    app.assistant(sid, model="claude-haiku-5-5", mid="side", sidechain=True, text="sub-agent", usage=(500, 500))                           # sidechain excluded
    app.assistant(sid, model="claude-haiku-5-5", mid="m2", stop="end_turn", text="done", usage=(40, 5))
    tr = ev.read_transcript(app.transcript(sid))
    assert tr["models"] == ["claude-haiku-5-5"] and tr["messages"] == 3                        # m1 once, the synthetic one, m2
    assert tr["tokens"] == {"input": 140, "output": 25}                                         # m1 once (deduplicated), m2; synthetic and sidechain excluded
    assert tr["last_stop_reason"] == "end_turn" and tr["final_text"] == "done" and tr["tool_turns"] == 1
    assert [u["name"] for u in tr["tool_uses"] if not u["sidechain"]] == ["Write", "Write"]


def test_synthetic_messages_do_not_count_as_a_model_or_tokens(env):
    t, app, o, ev, cwd = env
    sid = app.start_session(o)
    app.assistant(sid, model="<synthetic>", mid="s1", usage=(900, 900))
    app.assistant(sid, model="claude-haiku-5-5", mid="m2", usage=(40, 5))
    tr = ev.read_transcript(app.transcript(sid))
    assert tr["models"] == ["claude-haiku-5-5"]


def test_no_model_in_the_transcript_means_no_identity(env):
    t, app, o, ev, cwd = env
    sid = app.start_session(o)
    tr = ev.read_transcript(app.transcript(sid))
    assert tr["models"] == [] and tr["last_stop_reason"] is None and tr["tool_uses"] == []


def test_malformed_lines_are_skipped_and_a_missing_file_is_evidence_error(env, tmp_path):
    t, app, o, ev, cwd = env
    sid = app.start_session(o)
    with open(app.transcript(sid), "a") as fh:
        fh.write("{not json\n[1,2]\n")
    app.assistant(sid, mid="m1")
    assert ev.read_transcript(app.transcript(sid))["messages"] == 1
    with pytest.raises(EvidenceError):
        ev.read_transcript(str(tmp_path / "gone.jsonl"))


def test_evidence_reads_never_write(env):
    t, app, o, ev, cwd = env
    sid = app.start_session(o); app.assistant(sid)
    def snap():
        return sorted((dp, f, os.stat(os.path.join(dp, f)).st_mtime_ns, os.path.getsize(os.path.join(dp, f))) for base in (app.projects, app.sessions) for dp, _, fs in os.walk(base) for f in fs)
    before = snap()
    ev.find_record(INV, cwd); ev.read_transcript(app.transcript(sid)); ev.records_with_title_prefix("vdh:"); ev.find_record_by_session(sid)
    assert snap() == before


def test_timestamps_parse_iso_and_epoch_and_reject_junk():
    assert to_epoch("2026-12-17T14:58:04.280Z") == pytest.approx(1797519484.28, abs=1)
    assert to_epoch(1_800_000_000) == 1_800_000_000.0 and to_epoch(1_800_000_000_000) == 1_800_000_000.0
    assert to_epoch("junk") is None and to_epoch(None) is None and to_epoch(True) is None
