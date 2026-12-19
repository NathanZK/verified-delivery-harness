"""Resume as it really happens: a harness process is killed and another one is started on the same database."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


class Harness:
    def __init__(self, tmp_path):
        self.tmp, self.db, self.log = tmp_path, tmp_path / "h.db", tmp_path / "calls.jsonl"
        self.live = []

    def start(self, mode, start):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "PYTHONPATH": str(ROOT), "TRANSPORT": "relay", "SIMHOURS_RELAY_URL": "https://relay.invalid",
               "SIMHOURS_RELAY_KEY": "dummy", "HARNESS_PRODUCT": "tests.test_pipeline_core:RuledProduct", "PIPELINE": "1", "DISCOVERY": "1",
               "DISCOVERY_MODEL_SOURCE": "api", "HARNESS_DB": str(self.db), "HARNESS_START": start, "EVIDENCE_DIR": str(self.tmp / "ev")}
        p = subprocess.Popen([sys.executable, str(ROOT / "tests" / "resume_driver.py"), mode, str(self.log)], cwd=self.tmp, env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.live.append(p)
        return p

    def run(self, mode, start="resume"):
        p = self.start(mode, start)
        out, err = p.communicate(timeout=60)
        return p.returncode, err

    def calls(self, mode, kind=None):
        rows = [json.loads(x) for x in self.log.read_text().splitlines()] if self.log.exists() else []
        return [w for m, k, w in rows if m == mode and (kind is None or k == kind)]

    def until_hanging(self, mode):
        p = self.start(mode, "fresh")
        end = time.time() + 30
        while "hanging" not in [json.loads(x)[1] for x in (self.log.read_text().splitlines() if self.log.exists() else [])]:
            assert p.poll() is None and time.time() < end, p.communicate()[1]
            time.sleep(0.05)
        return p

    def files(self):
        return {f.name: f.read_bytes() for f in (self.db, Path(f"{self.db}-wal")) if f.exists()}


@pytest.fixture
def h(tmp_path):
    h = Harness(tmp_path)
    yield h
    for p in h.live:
        if p.poll() is None:
            p.kill()


def test_a_killed_interview_resumes_without_asking_or_deciding_again(h):
    h.until_hanging("hang-interview").kill()
    code, err = h.run("finish")
    assert code == 0, err
    assert h.calls("finish", "state") == ["live"]
    assert h.calls("hang-interview", "model") == [0, 1] and 0 not in h.calls("finish", "model")      # the decision already made is not made again
    assert "ask_person" not in h.calls("finish", "world") and h.calls("finish", "build") == [True]


def test_a_killed_build_resumes_without_any_interview_call(h):
    h.until_hanging("hang-build").kill()
    code, err = h.run("finish")
    assert code == 0 and h.calls("finish", "state") == ["live"], err
    assert h.calls("finish", "model") == [] and "ask_person" not in h.calls("finish", "world")


@pytest.mark.parametrize("mode,why", [("ended", "run_ended"), ("down", "cannot confirm")])
def test_an_ended_or_unreachable_run_is_refused_and_the_database_is_untouched(h, mode, why):
    h.until_hanging("hang-build").kill()
    h.live[0].wait()
    before = h.files()
    code, err = h.run(mode)
    assert code != 0 and why in err and h.files() == before
    assert h.calls(mode, "build") == [] and h.calls(mode, "model") == []


@pytest.mark.parametrize("start", ["resume", "fresh", ""])
def test_a_second_process_cannot_use_a_database_that_is_in_use(h, start):
    first = h.until_hanging("hang-build")
    before = h.files()
    code, err = h.run("finish", start)
    assert code != 0 and "another harness" in err and h.files() == before
    assert first.poll() is None and h.calls("finish") == []


def test_a_fresh_start_never_overwrites_an_existing_database(h):
    h.until_hanging("hang-build").kill()
    h.live[0].wait()
    before = h.files()
    code, err = h.run("finish", "fresh")
    assert code != 0 and "exists" in err and h.files() == before and h.calls("finish") == []
