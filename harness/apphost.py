"""Runs one released version of a product as its own process: `python -I apphost.py <snapshot_dir> <module:function>`.

Reads one JSON object per line on stdin and writes one per line on stdout (the app's own prints go to stderr, never into the protocol).
  harness -> host   {"id": n, "msg": {"op": "health" | "deliver" | "event", ...}}   and   {"wid": n, "result": {...}} | {"wid": n, "error": {...}}
  host -> harness   {"id": n, "reply": {...}} | {"id": n, "error": "..."}           and   {"wid": n, "world": {"tool", "args"}}
The app is `function(message, world) -> dict`; `world.call(tool, args)` is its only way to the world (the harness answers it). Standard library
only. Run as a script under `-I`: the working directory, PYTHONPATH and the user site are not on the path, but the interpreter's own site-packages (a
venv, an editable install of the harness) still are importable. The boundary is the empty environment, not an import sandbox.
The protocol uses a private copy of the original stdout; fd 1 is pointed at stderr, so the app's prints and writes to fd 1 cannot forge a reply.
"""
import importlib
import itertools
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor


class WorldError(Exception):
    """The harness refused or failed a world call; `.info` is {"class", "message"}."""

    def __init__(self, info):
        super().__init__(f"{info.get('class')}: {info.get('message')}")
        self.info = info


def main(snapshot, entry):
    out, wlock = os.fdopen(os.dup(1), "w"), threading.Lock()
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    sys.path.insert(0, snapshot)
    mod, _, fn = entry.partition(":")
    app = getattr(importlib.import_module(mod), fn)
    waiting, wl, seq = {}, threading.Lock(), itertools.count(1)

    def send(obj):
        with wlock:
            out.write(json.dumps(obj, default=str) + "\n")
            out.flush()

    class World:
        def call(self, tool, args=None):
            wid, ev, slot = next(seq), threading.Event(), {}
            with wl:
                waiting[wid] = (ev, slot)
            send({"wid": wid, "world": {"tool": tool, "args": args or {}}})
            ev.wait()
            if "error" in slot:
                raise WorldError(slot["error"])
            return slot["result"]

    world = World()

    def serve(i, msg):
        try:
            reply = {"ok": True} if msg.get("op") == "health" else app(msg, world)
            send({"id": i, "reply": reply})
        except Exception as e:                       # one bad message never takes the host down
            send({"id": i, "error": f"{type(e).__name__}: {e}"[:300]})

    pool = ThreadPoolExecutor(32)
    for line in sys.stdin:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if "wid" in d:
            with wl:
                ev, slot = waiting.pop(d["wid"], (None, None))
            if ev:
                slot.update({k: d[k] for k in ("result", "error") if k in d})
                ev.set()
        elif "id" in d:
            pool.submit(serve, d["id"], d.get("msg") or {})
    with wl:                                         # the harness went away: release anything waiting on a world answer
        for ev, slot in waiting.values():
            slot["error"] = {"class": "Transient", "message": "harness closed"}
            ev.set()
    os._exit(0)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
