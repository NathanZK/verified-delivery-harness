"""Fake Claude Desktop app files and a fake orchestrator, for the bridge tests. No app, no model, no network."""
from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone

from harness import bridge_spool as bs


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z")


class FakeApp:
    """Writes records and transcripts in the app's observed shapes under a temp dir."""

    def __init__(self, root, clock):
        self.projects = os.path.join(str(root), "projects")
        self.sessions = os.path.join(str(root), "app", "claude-code-sessions")          # what the app calls claude-code-sessions; records sit two levels down
        self._rec_dir = os.path.join(self.sessions, "acct", "org")
        os.makedirs(self.projects, exist_ok=True)
        os.makedirs(self._rec_dir, exist_ok=True)
        self.clock, self.n = clock, 0

    def start_session(self, order: dict, model=None, parent=None, effort="same", permission="same", title=None, background=None, prompt=None) -> str:
        """What `start_session` does: a record plus a transcript whose first user message holds the ordered prompt."""
        self.n += 1
        sid = f"local_{uuid.uuid4()}"
        cli = str(uuid.uuid4())
        now = self.clock()
        rec = {"sessionId": sid, "cliSessionId": cli, "cwd": order["cwd"], "title": title or order["title"], "model": model or order["model"],
               "effort": order["effort"] if effort == "same" else effort, "permissionMode": order["permission_mode"] if permission == "same" else permission,
               "completedTurns": 0, "createdAt": iso(now), "lastActivityAt": iso(now), "parentSessionId": parent,
               "postTurnSummary": {"status_detail": ""}, "lastTurnReport": ""}
        self._put_record(rec)
        d = os.path.join(self.projects, "-" + order["cwd"].strip("/").replace("/", "-"))
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"{cli}.jsonl")
        with open(path, "w") as fh:
            fh.write(json.dumps({"type": "user", "message": {"role": "user", "content": "Background (from the session that started this one):\n"
                                                              f"{background if background is not None else order['background']}\n\n{prompt if prompt is not None else order['prompt']}"
                                                              f"{self.trailer(parent)}"}}) + "\n")
        return sid

    @staticmethod
    def trailer(parent) -> str:
        """What the real app appends to the first message of a session it starts (observed): the shared-notes paragraph with a path under side-session-notes."""
        return ("\n\nShared notes folder for this group of sessions (outside the repo; read siblings' notes there, leave hand-over notes or large findings there instead of "
                "pasting them into messages): /Users/x/Library/Application Support/Claude/side-session-notes/local_6efe196c-f997-4ca7-b865-788dcdf1915c")

    def _record_path(self, sid):
        return os.path.join(self._rec_dir, f"{sid}.json")

    def _put_record(self, rec):
        json.dump(rec, open(self._record_path(rec["sessionId"]), "w"))

    def record(self, sid):
        return json.load(open(self._record_path(sid)))

    def update_record(self, sid, **kw):
        r = self.record(sid)
        r.update(kw)
        self._put_record(r)

    def transcript(self, sid):
        cli = self.record(sid)["cliSessionId"]
        for dp, _, fs in os.walk(self.projects):
            if f"{cli}.jsonl" in fs:
                return os.path.join(dp, f"{cli}.jsonl")

    def assistant(self, sid, model="claude-haiku-5-5", mid=None, stop="end_turn", text="", tools=(), usage=(10, 5), sidechain=False):
        mid = mid or f"msg_{uuid.uuid4().hex[:8]}"
        content = [{"type": "text", "text": text}] if text else []
        for name, inp in tools:
            content.append({"type": "tool_use", "name": name, "input": inp})
        line = {"type": "assistant", "isSidechain": sidechain, "message": {"id": mid, "model": model, "stop_reason": stop, "content": content,
                                                                         "usage": {"input_tokens": usage[0], "output_tokens": usage[1]}}}
        with open(self.transcript(sid), "a") as fh:
            fh.write(json.dumps(line) + "\n")
        self.touch(sid)

    def touch(self, sid):
        self.update_record(sid, lastActivityAt=iso(self.clock()))

    def finish(self, sid, text="done", model="claude-haiku-5-5", marker_dir=None, tools=()):
        self.assistant(sid, model=model, stop="end_turn", text=text, tools=tools)
        self.update_record(sid, completedTurns=1, lastActivityAt=iso(self.clock()))
        if marker_dir:                                   # a compliant agent creates the marker ONLY if its task file asks for it (the adapter must ask)
            task = os.path.join(marker_dir, "TASK.md")
            if os.path.exists(task) and "AGENT_DONE" in open(task).read():
                open(os.path.join(marker_dir, "AGENT_DONE"), "w").write("")

    def add_orchestrator(self, sid, created, last_activity, parent=None, cwd="/orchestrator", cli=None, lineage=True, title=None):
        """A long-lived orchestrator session's record and (empty) transcript, as the app keeps them. Real records carry lineage in `spawnedFrom` and `startChain`
        (not `parentSessionId`); with lineage=False the record carries none of them, like a session the user started by hand."""
        cli = cli or str(uuid.uuid4())
        rec = {"sessionId": sid, "cliSessionId": cli, "cwd": cwd, "title": title or f"orchestrator {sid}", "model": "claude-sonnet-5-5", "effort": "low",
               "permissionMode": "acceptEdits", "completedTurns": 1, "createdAt": iso(created), "lastActivityAt": iso(last_activity)}
        if lineage:
            if parent:
                rec["spawnedFrom"] = {"sessionId": parent, "taskId": "t"}
                rec["startChain"] = {"firstSessionId": parent, "depth": 1}
            else:
                rec["startChain"] = {"firstSessionId": sid, "depth": 0}
        self._put_record(rec)
        d = os.path.join(self.projects, "-orchestrator")
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, f"{cli}.jsonl"), "w").write("")
        return sid

    def orchestrator_transcript(self, sid):
        return self.transcript(sid)

    def remove_transcript(self, sid):
        p = self.transcript(sid)
        if p:
            os.remove(p)


class FakeOrchestrator:
    """Executes spool orders the way a Desktop orchestrator would, one step per call. `behaviour` decides what the started child does."""

    def __init__(self, spool, app, role="builder", session="local_orch", behaviour=None, clock=None):
        self.spool, self.app, self.role, self.session, self.clock = spool, app, role, session, clock
        self.behaviour = behaviour or (lambda order, sid: self.app.finish(sid, marker_dir=order["cwd"]))
        self.alive = True
        self.started: list[str] = []
        self.stopped: list[str] = []
        self.deleted: list[str] = []
        self.sessions: dict[str, dict] = {}
        self.polls = 0
        self.delete_ok = False

    def step(self):
        if not self.alive:
            return
        self.polls += 1
        o = self.spool.poll(self.role, 0, session=self.session, sleep=lambda s: None)
        k = o.get("kind")
        if k == "start":
            sid = self.app.start_session(o)
            self.started.append(sid)
            self.sessions[o["inv"]] = {"sid": sid, "order": o}
            self.spool.ack(o["inv"], "started", o["sha256"], sid)
            self.behaviour(o, sid)
        elif k == "stop":
            self.stopped.append(o["session_id"])
            self.spool.ack(o["inv"], "stopped", o["sha256"], o["session_id"])
        elif k == "delete":
            self.deleted.append(o["session_id"])
            if self.delete_ok:
                self.app.remove_transcript(o["session_id"])
            self.spool.ack(o["inv"], "deleted", o["sha256"], o["session_id"])
        elif k == "shutdown":
            self.alive = False
