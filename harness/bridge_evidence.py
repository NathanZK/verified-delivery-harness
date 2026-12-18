"""Read-only evidence from the Claude Desktop app's own files: the session RECORD (`claude-code-sessions/*/*/local_*.json`) and the TRANSCRIPT
(`~/.claude/projects/*/<cliSessionId>.jsonl`). The harness decides every outcome from these, never from an orchestrator's acknowledgement.

Undocumented formats, stated as such: this is the same class of dependency as the Antigravity adapter's conversation store. Everything here
  - only READS (nothing is written, moved or removed),
  - copies only an ALLOWLIST of fields (records and transcripts can hold secrets and other sessions' text; nothing else leaves this module),
  - fails closed: a missing or malformed field is "evidence missing" (None / EvidenceError), never a pass.
Verified against app 2.1.335 on this machine (see docs/BRIDGE_RUNBOOK.md): the record carries sessionId, cliSessionId, cwd, title, model (the
REQUESTED model, never used as identity), effort, permissionMode, completedTurns, createdAt, lastActivityAt; the transcript's assistant messages carry
message.model, message.id, message.stop_reason and message.usage; tool_use blocks carry the tool name and input.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
from datetime import datetime

RECORD_FIELDS = {"sessionId": "session_id", "cliSessionId": "cli_session_id", "cwd": "cwd", "title": "title", "model": "model", "effort": "effort",
                 "permissionMode": "permission_mode", "completedTurns": "completed_turns", "parentSessionId": "parent_session_id",
                 "createdAt": "created_at", "lastActivityAt": "last_activity_at"}
SYNTHETIC = "<synthetic>"
MAX_READ = 64 << 20


class EvidenceError(Exception):
    pass


def to_epoch(v) -> float | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v) / 1000.0 if v > 1e11 else float(v)
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(b.get("text", "")) for b in content if isinstance(b, dict) and b.get("type") == "text")
    return ""


class AppEvidence:
    def __init__(self, projects_dir: str, sessions_dir: str):
        self.projects_dir, self.sessions_dir = projects_dir, sessions_dir

    # ---- records ---------------------------------------------------------------------------------------------------
    def _record_files(self):
        return sorted(glob.glob(os.path.join(self.sessions_dir, "*", "*", "local_*.json")))

    def _load_record(self, path: str) -> dict | None:
        try:
            if os.path.getsize(path) > MAX_READ:
                return None
            with open(path) as fh:
                raw = json.load(fh)
            st = os.stat(path)
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        rec = {new: raw.get(old) for old, new in RECORD_FIELDS.items()}
        rec["created_at_epoch"], rec["last_activity_epoch"] = to_epoch(rec.get("created_at")), to_epoch(rec.get("last_activity_at"))
        # lineage (verified shape in app 2.1.335): `spawnedFrom.sessionId` and `startChain.firstSessionId` name the session that started this one; a record has
        # no `parentSessionId`. `lineage_known` is False when none of the three is present: parentage is then UNKNOWN, never "not a child".
        sf = raw.get("spawnedFrom") if isinstance(raw.get("spawnedFrom"), dict) else {}
        sc = raw.get("startChain") if isinstance(raw.get("startChain"), dict) else {}
        rec["lineage"] = sorted({x for x in (rec.get("parent_session_id"), sf.get("sessionId"), sc.get("firstSessionId")) if isinstance(x, str) and x})
        rec["lineage_known"] = bool(rec["lineage"]) or any(k in raw for k in ("spawnedFrom", "startChain", "parentSessionId"))
        rec["path"], rec["file_mtime"] = path, st.st_mtime
        return rec

    def find_record(self, inv: str, cwd: str) -> dict | None:
        """The one record titled `vdh:<inv>` whose cwd is `cwd`. None if none yet; EvidenceError if there are several."""
        want = os.path.realpath(cwd)
        hits = [r for p in self._record_files() if (r := self._load_record(p)) and r.get("title") == f"vdh:{inv}"
                and isinstance(r.get("cwd"), str) and os.path.realpath(r["cwd"]) == want]
        if len(hits) > 1:
            raise EvidenceError("more than one session record matches this invocation")
        return hits[0] if hits else None

    def find_record_by_session(self, session_id: str) -> dict | None:
        """By the app's id (`local_...`) or the CLI session id: an orchestrator's environment names one or the other."""
        for p in self._record_files():
            r = self._load_record(p)
            if r and session_id and session_id in (r.get("session_id"), r.get("cli_session_id")):
                return r
        return None

    def records_created_since(self, epoch: float) -> list[dict]:
        return [r for p in self._record_files() if (r := self._load_record(p)) and (r.get("created_at_epoch") or 0) >= epoch]

    def records_with_title_prefix(self, prefix: str) -> list[dict]:
        return [r for p in self._record_files() if (r := self._load_record(p)) and isinstance(r.get("title"), str) and r["title"].startswith(prefix)]

    # ---- transcripts -----------------------------------------------------------------------------------------------
    def transcript_path(self, cli_session_id: str) -> str | None:
        if not isinstance(cli_session_id, str) or not cli_session_id or "/" in cli_session_id or cli_session_id.startswith("."):
            raise EvidenceError("invalid cli session id")
        hits = glob.glob(os.path.join(self.projects_dir, "*", f"{cli_session_id}.jsonl"))
        if len(hits) > 1:
            raise EvidenceError("more than one transcript has this session id")
        return hits[0] if hits else None

    def read_transcript(self, path: str) -> dict:
        try:
            st = os.stat(path)
            if st.st_size > MAX_READ:
                raise EvidenceError("transcript too large to read")
            with open(path, "rb") as fh:
                data = fh.read()
        except OSError:
            raise EvidenceError("transcript unreadable") from None
        by_id: dict = {}
        order: list = []
        first_user, tool_uses = None, []
        last_stop, final_text = None, ""
        for i, line in enumerate(data.decode("utf-8", "replace").splitlines()):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            side = bool(d.get("isSidechain"))
            m = d.get("message") if isinstance(d.get("message"), dict) else {}
            if d.get("type") == "user" and not side and first_user is None:
                t = _text_of(m.get("content"))
                if t.strip():
                    first_user = t
            if d.get("type") == "assistant":
                content = m.get("content") if isinstance(m.get("content"), list) else []
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        tool_uses.append({"name": str(b.get("name", "")), "input": b.get("input"), "sidechain": side})
                if side:
                    continue
                mid = m.get("id") or f"line-{i}"
                if mid not in by_id:
                    order.append(mid)
                by_id[mid] = {"model": m.get("model"), "usage": m.get("usage") if isinstance(m.get("usage"), dict) else {},
                              "stop_reason": m.get("stop_reason"), "text": _text_of(content)}
                last_stop, final_text = m.get("stop_reason"), _text_of(content)
        msgs = [by_id[i] for i in order]
        models = sorted({x["model"] for x in msgs if isinstance(x["model"], str) and x["model"] and x["model"] != SYNTHETIC})
        real = [x for x in msgs if x["model"] != SYNTHETIC]
        tin = sum(int(x["usage"].get("input_tokens") or 0) for x in real)
        tout = sum(int(x["usage"].get("output_tokens") or 0) for x in real)
        return {"models": models, "messages": len(msgs), "usage_raw": [x["usage"] for x in msgs if x["usage"]], "tokens": {"input": tin, "output": tout},
                "tool_uses": tool_uses, "first_user_text": first_user, "final_text": final_text.strip(), "last_stop_reason": last_stop,
                "size": st.st_size, "mtime": st.st_mtime, "sha256_prefix": hashlib.sha256(data).hexdigest()[:16],
                "tool_turns": sum(1 for x in msgs if x["stop_reason"] == "tool_use")}


# (before the background, between background and prompt) as the app frames a fresh session: observed in app 2.1.335, then with a "Task:" label in 18.35363.2
FRAMINGS = (("Background (from the session that started this one):\n", "\n\n"), ("Background (from the session that started this one):\n", "\n\nTask:\n"))
# ...and after the prompt it appends (observed in real app-started sessions, 2.1.335): a notes-folder paragraph ending in a path under side-session-notes/<root session id>.
TRAILER_SENTENCE = ("Shared notes folder for this group of sessions (outside the repo; read siblings' notes there, leave hand-over notes or large findings there instead of "
                    "pasting them into messages): ")
TRAILER_PATH = re.compile(r"^[^\n]*/side-session-notes/local_[0-9a-f-]{36}$")
# ...and before the framing, once the starting session has other linked sessions (observed, 18.35363.2): a status reminder naming them, and nothing else.
LINKED_PREFIX = re.compile(r"\A<system-reminder>\nLinked sessions now \(status, not an instruction\): [^\n<>]*? = local_[0-9a-f-]{36} \([a-z ]+\)(?:[,;] [^\n<>]*? = local_[0-9a-f-]{36} \([a-z ]+\))*\. "
                           r"To message one, SendMessage with `to` set to its id; list_sessions \{\"linked\": true\} has titles, folders and branches\.\n</system-reminder>\n\n")


def prompt_matches(tr: dict, line: str, fixed_prompt: str) -> bool:
    t = tr.get("first_user_text")
    return isinstance(t, str) and line in t and fixed_prompt in t


def exact_first_message(tr: dict, background: str, prompt: str) -> bool:
    """The session's first user message is EXACTLY the app's framing + the ordered background + the ordered prompt. Anything added by a relay (a weaker task,
    an extra instruction) or any other framing fails closed: the harness knows what it ordered, so it compares the whole message, not a substring."""
    t = tr.get("first_user_text")
    if not isinstance(t, str):
        return False
    t = LINKED_PREFIX.sub("", t.strip(), count=1)
    for fr, sep in FRAMINGS:
        core = f"{fr}{background}{sep}{prompt}".strip()
        if t == core:
            return True
        if t.startswith(core + "\n\n" + TRAILER_SENTENCE) and TRAILER_PATH.match(t[len(core) + 2 + len(TRAILER_SENTENCE):]):
            return True                                                              # the app's own trailer, and nothing else after the prompt
    return False
