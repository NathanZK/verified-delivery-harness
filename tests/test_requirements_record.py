"""T1: atomic evidence writers and the record's class mapping (issue #22)."""
import json
import os

import pytest

from harness import requirements as rq
from harness.evidence import Evidence


def test_kind_maps_to_class_and_old_ledgers_load():
    brief = {"kind": "confirmed", "sources": [{"ref": "brief", "quote": "x"}]}
    answer = {"kind": "confirmed", "sources": [{"ref": "a1", "quote": "x"}]}
    doc = {"kind": "confirmed", "sources": [{"ref": "d1", "quote": "x"}]}
    mixed = {"kind": "confirmed", "sources": [{"ref": "d1", "quote": "x"}, {"ref": "a2", "quote": "y"}]}
    assert [rq.klass(i) for i in (brief, answer, doc, mixed)] == ["client_stated", "client_stated", "evidence", "client_stated"]
    for k in ("derived", "delegated", "assumption", "unresolved", "conflict"):
        assert rq.klass({"kind": k}) == k
    assert rq.klass({"kind": "something-new"}) == "unresolved"          # an unknown kind is never trusted
    assert rq.item_type({"type": "journey"}) == "journey" and rq.item_type({"type": "bogus"}) == "rule" and rq.item_type({}) == "rule"


def test_only_the_current_schema_is_usable():
    assert rq.usable({"schema": 1, "requirements": []})
    assert not rq.usable({"schema": 2, "requirements": []}) and not rq.usable({"requirements": []}) and not rq.usable(None)


def test_a_failed_write_leaves_the_old_file_and_no_temp_file(tmp_path, monkeypatch):
    ev = Evidence(str(tmp_path))
    ev.requirements("o1", {"v": 1}); ev.mold("p", "old mold")
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        ev.requirements("o1", {"v": 2})
    with pytest.raises(OSError):
        ev.mold("p", "new mold")
    monkeypatch.undo()
    assert json.loads((tmp_path / "requirements" / "o1.json").read_text()) == {"v": 1}
    assert (tmp_path / "mold" / "p.md").read_text() == "old mold"
    assert not [n for d in ("requirements", "mold") for n in os.listdir(tmp_path / d) if n.startswith(".tmp-")]


def test_trace_is_written_beside_the_record(tmp_path):
    ev = Evidence(str(tmp_path))
    ev.requirements("o1", {"a": 1}); ev.trace("o1", {"b": 2})
    assert json.loads((tmp_path / "requirements" / "o1.trace.json").read_text()) == {"b": 2}
    assert json.loads((tmp_path / "requirements" / "o1.json").read_text()) == {"a": 1}
