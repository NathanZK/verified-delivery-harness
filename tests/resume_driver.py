"""Runs the real `python -m harness` entry point in its own process with the world, models, pipeline and relay replaced by fakes.
Modes: "hang-interview" / "hang-build" submit one order and stall there (to be killed); "finish" waits for the order to go live;
"ended" is a world whose run is over; "down" is a world that does not answer `view`."""
import json
import os
import sys
import threading
import time

import harness.core
import harness.pipeline
import harness.relay
import harness.world
from harness.world import Refused, Unavailable
from tests.fakes import FakeWorld
from tests.test_discovery_adaptive import Model, ask, stop, unk

MODE, LOG = sys.argv[1], sys.argv[2]


def log(kind, what=""):
    with open(LOG, "a") as fh:
        fh.write(json.dumps([MODE, kind, what]) + "\n")


def hang():
    log("hanging")
    threading.Event().wait()


fw = FakeWorld()
fw.people = [{"id": "tomas", "name": "T"}]


def transport(token, tool, args):
    log("world", tool)
    if tool == "view" and MODE == "ended":
        raise Refused('{"error":{"code":"run_ended"}}')
    if tool == "view" and MODE == "down":
        raise Unavailable("503")
    return fw.transport(token, tool, args)


def answer(prompt):
    asked = len(prompt["transcript"])
    log("model", asked)
    if asked == 0:
        return {"updates": [unk("u1", "limit")], "next": ask("tomas", "What is the limit?", "u1")}
    if MODE == "hang-interview":
        hang()
    return {"updates": [{"id": "u1", "kind": "confirmed", "text": "a limit", "sources": [{"ref": "a1", "quote": "answer from tomas"}]}], "next": stop("done")}


class Build:
    cfg = None

    def run(self, spec, resume=False):
        log("build", resume)
        if MODE == "hang-build":
            hang()
        return {"state": "released", "reason": "", "release": {"commit": "f" * 40, "repo_url": "https://github.com/bot/p"}}


class Relay:
    def __init__(self, core, store, cfg):
        self.core = core

    def start(self):
        if MODE.startswith("hang"):
            self.core.submit_order({"order_id": "o1", "run_id": "run1", "kind": "new_product",
                                    "world": {"mcp_url": "https://fake", "factory_token": "F", "app_token": "A"}})
            return
        end = time.time() + 30
        while self.core.order_status("o1")["state"] != "live" and time.time() < end:
            time.sleep(0.05)
        log("state", self.core.order_status("o1")["state"])
        os._exit(0)

    def stop(self):
        pass


harness.world.mcp_transport = lambda *a, **k: transport
harness.core.model_from_env = lambda: Model(answer)
harness.pipeline.Pipeline.from_env = classmethod(lambda cls, store: Build())
harness.relay.RelayRunner = Relay

from harness.__main__ import main  # noqa: E402

main()
