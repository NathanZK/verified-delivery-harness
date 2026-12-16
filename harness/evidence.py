"""Evidence written from real records only: deliveries/<run>.jsonl, RELEASES.md, conversations/<order>.md, mold/."""
from __future__ import annotations

import json
import os
import threading
import time


class Evidence:
    def __init__(self, root: str):
        self.root, self._lock = root, threading.Lock()

    def _path(self, *p):
        path = os.path.join(self.root, *p)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        return path

    def delivery(self, run_id: str, rec: dict):
        rec = {"wall_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **rec}
        with self._lock, open(self._path("deliveries", f"{run_id}.jsonl"), "a") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    def release(self, version, commit, run_id, note=""):
        path = self._path("RELEASES.md")
        with self._lock:
            new = not os.path.exists(path)
            with open(path, "a") as f:
                if new:
                    f.write("# Releases\n\n| Version | Commit | Time (UTC) | Sim Hours run | Note |\n|---|---|---|---|---|\n")
                f.write(f"| {version} | {commit} | {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} | {run_id} | {note} |\n")

    def conversation(self, order_id, lines: list[str]):
        with self._lock, open(self._path("conversations", f"{order_id}.md"), "w") as f:
            f.write("\n".join(lines) + "\n")

    def requirements(self, order_id, result: dict):
        """The discovery result as data for the coding stage: items carry kind (confirmed|assumption|unresolved|conflict), sources and quotes."""
        with self._lock, open(self._path("requirements", f"{order_id}.json"), "w") as f:
            json.dump(result, f, indent=1, ensure_ascii=False, default=str)

    def mold(self, name, text):
        with self._lock, open(self._path("mold", f"{name}.md"), "w") as f:
            f.write(text)
