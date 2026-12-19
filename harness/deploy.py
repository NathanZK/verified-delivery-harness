"""Runs released versions and says which one is live. Reusable: it knows a snapshot directory, an entry point and a label, nothing about the product.

One process per version on this host (harness/apphost.py), started on a harness-owned read-only copy of the released snapshot with an empty
environment: the app holds no token and reaches the world only through `world_call`, which Core answers with the run's live copy.
A delivery takes a reference on the handle it is dispatched to, so a version is stopped only after what it accepted is answered.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

from harness.build import read_files

HOST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apphost.py")
MAX_LINE = 4 << 20                                       # a longer line from the app is ignored, never buffered without bound


class DeployError(Exception):
    pass


class SnapshotChanged(DeployError):
    """What would run is not what was judged: integrity, so never passed over."""


def _digest(files: dict) -> str:
    from harness.pipeline import tree_digest                 # the pipeline's own function: one definition of "the same tree"
    return tree_digest(files)


def _rmtree(root):
    for d, _, _ in os.walk(root):
        os.chmod(d, 0o755)
    shutil.rmtree(root, ignore_errors=True)


class Handle:
    def __init__(self, run_id, label, commit, snapshot, entry, n, world_call, tree_digest=None):
        self.run, self.label, self.commit, self.snapshot, self.entry, self.n = run_id, label, commit, snapshot, entry, n
        self.tree_digest, self.refs, self.stopped, self.dead = tree_digest, 0, threading.Event(), False
        self._world, self._lock, self._pending, self._seq = world_call, threading.Lock(), {}, 0
        self._pool = ThreadPoolExecutor(16)
        self.root = tempfile.mkdtemp(prefix="vdh-app-")
        try:
            code = os.path.join(self.root, "code")
            shutil.copytree(snapshot, code)
            if tree_digest and _digest(read_files(code)) != tree_digest:        # what runs is what was judged, or nothing runs
                raise SnapshotChanged("the snapshot does not match its recorded digest")
            for d, dirs, files in os.walk(code, topdown=False):         # read-only: the app cannot rewrite the code it was judged on
                for f in files:
                    os.chmod(os.path.join(d, f), 0o444)
                os.chmod(d, 0o555)
            tmp = os.path.join(self.root, "tmp")
            os.mkdir(tmp)
            self.proc = subprocess.Popen([sys.executable, "-I", "-B", HOST, code, entry], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin", "HOME": tmp, "TMPDIR": tmp},
                                         cwd=tmp, close_fds=True, start_new_session=True, text=True)
        except BaseException:
            self._pool.shutdown(wait=False)
            _rmtree(self.root)
            raise
        threading.Thread(target=self._read, daemon=True).start()

    @property
    def alive(self) -> bool:
        return not self.dead and self.proc.poll() is None

    def record(self) -> dict:
        return {"version": self.label, "n": self.n, "commit": self.commit, "snapshot": self.snapshot, "entry": self.entry, "tree_digest": self.tree_digest}

    def _send(self, obj):
        with self._lock:
            self.proc.stdin.write(json.dumps(obj, default=str) + "\n")
            self.proc.stdin.flush()

    def _lines(self):
        while True:
            line = self.proc.stdout.readline(MAX_LINE)
            if not line:
                return
            if len(line) == MAX_LINE and not line.endswith("\n"):          # oversized: drop it up to its end
                while (rest := self.proc.stdout.readline(MAX_LINE)) and not rest.endswith("\n"):
                    pass
                continue
            yield line

    def _read(self):
        try:
            for line in self._lines():
                try:
                    d = json.loads(line)
                    if not isinstance(d, dict):
                        continue
                    if isinstance(d.get("world"), dict) and isinstance(d.get("wid"), int):
                        self._pool.submit(self._answer_world, d["wid"], d["world"])
                    elif isinstance(d.get("id"), int) and (fut := self._pending.pop(d["id"], None)) is not None:
                        fut.set_exception(DeployError(str(d["error"])[:300])) if "error" in d else fut.set_result(d.get("reply"))
                except Exception:                                   # one bad line never ends the reader
                    continue
        finally:
            with self._lock:                                        # the process is gone: nothing more will answer, and nothing new may wait
                self.dead, pending = True, list(self._pending.values())
            for fut in pending:
                if not fut.done():
                    fut.set_exception(DeployError("the app process ended"))

    def _answer_world(self, wid, w):
        try:
            try:
                msg = {"wid": wid, "result": self._world(self.run, w.get("tool"), w.get("args") or {})}
            except Exception as e:
                msg = {"wid": wid, "error": {"class": type(e).__name__, "message": str(e)[:300]}}
            self._send(msg)
        except Exception:
            pass                                                    # the app went away while waiting

    def request(self, msg: dict, timeout: float) -> dict:
        fut = Future()
        with self._lock:
            self._seq += 1
            i = self._seq
            if self.dead:
                raise DeployError("the app process is not running")
            self._pending[i] = fut
        try:
            self._send({"id": i, "msg": msg})
            return fut.result(timeout)
        except TimeoutError:
            raise DeployError("the app did not answer in time") from None
        except (BrokenPipeError, ValueError, OSError):
            raise DeployError("the app process is not running") from None
        finally:
            self._pending.pop(i, None)

    def stop(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(2)
        except Exception:
            pass
        try:
            os.killpg(self.proc.pid, 9)
        except OSError:
            pass
        self.proc.wait()
        self._pool.shutdown(wait=False)
        _rmtree(self.root)
        self.stopped.set()


class Deployments:
    """The live version of each run and the processes behind it. `world_call(run_id, tool, args)` answers the app's world calls."""

    def __init__(self, store, world_call, health_s=10.0, drain_s=30.0):
        self.s, self._world, self.health_s, self.drain_s = store, world_call, health_s, drain_s
        self._live: dict[str, Handle] = {}
        self._all: list[Handle] = []
        self._lock, self._rlock = threading.Lock(), threading.RLock()

    def start(self, run_id, label, snapshot, entry, commit, n=1, tree_digest=None) -> Handle:
        h = Handle(run_id, label, commit, snapshot, entry, n, self._world, tree_digest)
        with self._lock:
            self._all = [x for x in self._all if not x.stopped.is_set()] + [h]
        try:
            if h.request({"op": "health"}, self.health_s) != {"ok": True}:
                raise DeployError("unhealthy")
        except Exception as e:                       # includes an import error (the process exits) and a timeout: never switched live
            h.stop()
            raise DeployError(f"version {label} failed its health check ({type(e).__name__})") from None
        return h

    def live(self, run_id) -> Handle | None:
        return self._live.get(run_id)

    def acquire(self, run_id) -> Handle | None:
        """The live handle with a reference taken, atomically with the lookup: a switch cannot slip between the two."""
        with self._lock:
            h = self._live.get(run_id)
            if h and h.alive:
                h.refs += 1
                return h
        if h is None:
            return None
        with self._rlock:                                    # the live process died: start the recorded version again, once
            with self._lock:
                cur = self._live.get(run_id)
            if cur is h and not h.stopped.is_set():
                self.restore(run_id)
                h.stop()
        with self._lock:
            h = self._live.get(run_id)
            if h and h.alive:
                h.refs += 1
                return h
        return None

    def release(self, h: Handle):
        with self._lock:
            h.refs -= 1

    def switch(self, run_id, new: Handle) -> Handle | None:
        """Repoint traffic and record it; returns the version that was live. The caller retires it once the switch is reported."""
        with self._lock:
            old, self._live[run_id] = self._live.get(run_id), new
        self.s.kv_set(f"live:{run_id}", new.record())
        return old

    def retire(self, old: Handle | None):
        """Let what the old version accepted finish (bounded), then stop it."""
        if old is None:
            return

        def drain():
            end = time.monotonic() + self.drain_s
            while old.refs > 0 and time.monotonic() < end:
                time.sleep(0.02)
            old.stop()
        threading.Thread(target=drain, daemon=True).start()

    def deploy_release(self, run_id, commit, snapshot, entry, label_of, tree_digest=None) -> tuple[Handle, Handle | None]:
        """Start the released commit beside the live one and switch to it once healthy. Returns (new, old); (live, None) if it already is live
        (a restart that resumes after the switch)."""
        cur = self.live(run_id)
        if cur and cur.commit == commit:
            return cur, None
        n = (cur.n if cur else 0) + 1
        new = self.start(run_id, label_of(n), snapshot, entry, commit, n, tree_digest)
        return new, self.switch(run_id, new)

    def restore(self, run_id):
        """After a restart, run the recorded live version again; a failure leaves the run with no live version (never a stale one)."""
        rec = self.s.kv_get(f"live:{run_id}") if run_id else None
        if not rec:
            return
        try:
            h = self.start(run_id, rec["version"], rec["snapshot"], rec["entry"], rec["commit"], rec.get("n", 1), rec.get("tree_digest"))
            with self._lock:
                self._live[run_id] = h
        except Exception as e:
            self.s.diag("deploy.restore_failed", {"run": run_id, "err": f"{type(e).__name__}: {e}"[:200]})

    def stop_all(self):
        for h in list(self._all):
            h.stop()
