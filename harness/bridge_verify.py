"""Detective controls for the Claude Desktop bridge. SUPPLEMENTARY: they notice access AFTER it happened, from the transcripts the app wrote.
They are not isolation and not prevention, and nothing in the confidentiality claim depends on them (that rests on ordering: harness/bridge_boundary.py).

Limits, stated: the match is by substring in tool inputs, so indirect path construction evades it; a child with a shell can edit its own transcript (same
macOS user); sub-agent (sidechain) tool use may not be fully visible; and a transcript with assistant tool turns but no recorded tool_use is treated as
missing evidence and fails closed. It catches careless or accidental access, not a determined adversary.
"""
from __future__ import annotations

import json
import os
import re

SESSION_TOOL_PREFIX = "mcp__ccd_session"
SESSION_READ_TOOLS = ("list_events", "export_transcript", "search_session_transcripts", "read_cloud_session", "get_session", "list_sessions")
SUBAGENT_TOOLS = ("Task", "Agent")
APP_PATH_FRAGMENTS = (".claude/projects", "claude-code-sessions", "Application Support/Claude", "side-session-notes")


def _flat(obj) -> str:
    try:
        return json.dumps(obj, default=str)
    except (TypeError, ValueError):
        return str(obj)


def violation(code: str, detail: str) -> dict:
    return {"code": code, "detail": detail[:200]}


def verify_child(role: str, tr: dict | None, order: dict, extra_forbidden=(), checks_file="__absent__") -> list[dict]:
    """Violations in one child's transcript: [] when clean. `checks_file` (examiner only, finished) is the text of checks.json as the harness read it: it must be what the
    examiner's OWN last Write recorded, or a process that outlived a builder could have replaced the examiner's checks with trivially passing ones."""
    if tr is None:
        return [violation("evidence_mismatch", "no transcript to verify")]
    out = []
    if tr.get("tool_turns", 0) > 0 and not tr.get("tool_uses"):
        out.append(violation("evidence_mismatch", "the transcript has tool turns but records no tool use"))        # fail closed
    forbidden = tuple(APP_PATH_FRAGMENTS) + tuple(f for f in extra_forbidden if f)
    for u in tr.get("tool_uses", []):
        name, text = u["name"], _flat(u.get("input"))
        if name.startswith(SESSION_TOOL_PREFIX):
            out.append(violation("isolation_violation", f"a session tool was used ({name})"))
        elif name in SUBAGENT_TOOLS:
            out.append(violation("isolation_violation", "a sub-agent was started; its tool use is not fully visible"))
        elif role != "checks":
            hit = next((f for f in forbidden if f in text), None)
            if hit:
                out.append(violation("isolation_violation", f"a tool input mentions a protected location ({os.path.basename(hit) or hit})"))
    if role == "checks":
        for u in tr.get("tool_uses", []):              # the app invites every session to leave notes in a shared folder: the examiner must not leave checks there
            if "side-session-notes" in _flat(u.get("input")) and u["name"] not in ("Read", "Glob", "Grep"):
                out.append(violation("isolation_violation", "the examiner wrote to the shared notes folder"))
                break
    if role == "checks":                               # blind examiner: only Read and Write, only inside its own directory (detected, not prevented: the app cannot restrict tools)
        home = os.path.realpath(order.get("cwd") or "/nonexistent") + os.sep
        for u in tr.get("tool_uses", []):
            fp = str((u.get("input") or {}).get("file_path", ""))
            if u["name"].startswith(SESSION_TOOL_PREFIX) or u["name"] in SUBAGENT_TOOLS:
                continue                                   # already reported above
            if u["name"] not in ("Read", "Write"):
                out.append(violation("isolation_violation", f"the examiner used a tool other than Read and Write ({u['name']})"))
                break
            if not fp or not os.path.realpath(fp).startswith(home):
                out.append(violation("isolation_violation", "the examiner opened a file outside its own directory"))
                break
    if role == "checks" and tr.get("last_stop_reason") == "end_turn" and not _final_text_ok(str(tr.get("final_text", "")), checks_file):
        out.append(violation("isolation_violation", "the examiner's final text was neither the single word asked for nor a short reply free of the checks' content"))
    if role == "checks" and checks_file != "__absent__":
        writes = [u for u in tr.get("tool_uses", []) if not u.get("sidechain") and u["name"] in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Bash")]
        last_write = next((i for i in range(len(writes) - 1, -1, -1) if writes[i]["name"] == "Write" and str((writes[i].get("input") or {}).get("file_path", "")).endswith("checks.json")), None)
        later = writes[(last_write + 1):] if last_write is not None else []
        if last_write is None or any("checks.json" in _flat(u.get("input")) for u in later):
            out.append(violation("evidence_mismatch", "checks.json cannot be tied to the examiner's own Write"))      # fail closed
        elif checks_file is None or str(writes[last_write]["input"].get("content", "")).strip() != checks_file.strip():
            out.append(violation("isolation_violation", "checks.json is not what the examiner wrote"))
    return out


FINAL_TEXT_MAX = 2000


def _final_text_ok(final: str, checks_file) -> bool:
    """`done`, or (the app asks every session for a closing summary) a short reply that carries none of checks.json: no line of it and no value in it.
    Without the file to compare against, only `done` passes."""
    if re.sub(r"[^a-z]", "", final.lower()) == "done":
        return True
    if not isinstance(checks_file, str) or checks_file == "__absent__" or len(final) > FINAL_TEXT_MAX:
        return False
    try:
        data = json.loads(checks_file)
    except ValueError:
        return False
    leaves, stack = set(), [data]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
        elif not isinstance(x, bool) and x is not None and len(str(x)) >= 3:
            leaves.add(str(x))
    leaves |= {ln.strip() for ln in checks_file.splitlines() if len(ln.strip()) >= 12}
    return not any(v in final for v in leaves)


def unordered_sessions(ev, ordered_invs) -> list[dict]:
    """Any app record titled `vdh:*` that this run did not order: a session the harness never asked for."""
    ordered = set(ordered_invs)
    return [violation("isolation_violation", f"an unordered session exists: {r['title']}") for r in ev.records_with_title_prefix("vdh:")
            if r["title"][4:] not in ordered]


def orchestrator_scan(ev, orchestrator_session: str | None, protected: dict) -> list[dict]:
    """Violations in an orchestrator's own transcript: reads of protected paths or of any other session's content.
    `protected` = {"paths": [...], "session_ids": [...]} (the examiner session's ids, the scratch root, the ledger, kv and checks locations)."""
    if not orchestrator_session:
        return [violation("evidence_mismatch", "the orchestrator's session id is unknown")]
    rec = ev.find_record_by_session(orchestrator_session)
    if not rec or not rec.get("cli_session_id"):
        return [violation("evidence_mismatch", "the orchestrator's session record was not found")]
    path = ev.transcript_path(rec["cli_session_id"])
    if not path:
        return [violation("evidence_mismatch", "the orchestrator's transcript was not found")]
    tr = ev.read_transcript(path)
    out = []
    ids = tuple(protected.get("session_ids", []))
    for u in tr["tool_uses"]:
        name, text = u["name"], _flat(u.get("input"))
        if name.startswith(SESSION_TOOL_PREFIX) and any(name.endswith(t) for t in ("list_events", "export_transcript", "search_session_transcripts", "read_cloud_session")):
            out.append(violation("isolation_violation", f"the orchestrator read session content ({name.rsplit('__', 1)[-1]})"))
        elif name.startswith(SESSION_TOOL_PREFIX) and name.endswith("get_session") and any(i in text for i in ids):
            out.append(violation("isolation_violation", "the orchestrator inspected the examiner session"))
        elif any(p and p in text for p in tuple(protected.get("paths", [])) + APP_PATH_FRAGMENTS):
            out.append(violation("isolation_violation", "the orchestrator touched a protected location"))
    return out
