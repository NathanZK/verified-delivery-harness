"""Code that cannot be imported never counts as tested. Reproduces the 2026-12-19 release: a lone `n` at module level."""
import os

from harness import isolation as iso
from harness.build import build
from tests.test_build import FakeAgent

STRAY = "def handle(message, world):\n    return {}\nn\n\n"
FIXED = STRAY.replace("\nn\n", "\n")
TESTS = "import app\ndef test_a():\n    assert app.handle({}, None) == {}\n"


def put(ws, files):
    for name, text in files.items():
        with open(os.path.join(ws, name), "w") as fh:
            fh.write(text)
    return str(ws)


def test_a_stray_character_is_reported_as_an_import_failure_with_its_line(tmp_path):
    code, out = iso.visible_tests(put(tmp_path, {"app.py": STRAY, "test_app.py": TESTS}))
    assert code != 0 and "IMPORT CHECK FAILED" in out and 'app.py", line 3' in out and "NameError" in out


def test_passing_tests_do_not_hide_an_app_that_cannot_be_imported(tmp_path):
    code, out = iso.visible_tests(put(tmp_path, {"app.py": STRAY, "test_app.py": "def test_a():\n    pass\n"}))
    assert code != 0 and "NameError" in out


def test_tests_that_only_skip_are_not_a_pass(tmp_path):
    ws = put(tmp_path, {"app.py": FIXED, "test_app.py": "import pytest\n@pytest.mark.skip\ndef test_a():\n    pass\n"})
    assert iso.visible_tests(ws)[0] != 0


def test_the_next_round_gets_the_traceback_and_must_fix_it(tmp_path):
    agent = FakeAgent([{"app.py": STRAY, "test_app.py": TESTS}, {"app.py": FIXED}])
    result = build("task", str(tmp_path), agent, iso.visible_tests, product="p")
    assert result.ok and result.rounds == 2 and "NameError" in agent.prompts[1] and "IMPORT CHECK FAILED" in agent.prompts[1]
