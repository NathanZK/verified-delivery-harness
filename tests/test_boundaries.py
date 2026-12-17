"""Reuse boundary (no client code in the generic package) and no secrets in git."""
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
GENERIC = sorted(f.stem for f in (ROOT / "harness").glob("*.py") if f.stem not in ("__init__", "__main__"))


def test_generic_modules_never_import_client_code():
    """Client code lives outside harness/ (or in a subpackage chosen with HARNESS_PRODUCT); no generic module may import a subpackage."""
    assert not [p for p in (ROOT / "harness").iterdir() if p.is_dir() and p.name != "__pycache__"], "client code must not live in harness/"
    for name in GENERIC:
        src = (ROOT / "harness" / f"{name}.py").read_text()
        assert not re.search(r"^\s*(from|import)\s+harness\.\w+\.", src, re.M), name
        assert not re.search(r"halden", src, re.I), name


def test_secret_bearing_paths_are_gitignored():
    out = subprocess.run(["git", "check-ignore", ".env", "data/harness.db", "x.db", ".env.local"], cwd=ROOT,
                         capture_output=True, text=True).stdout.split()
    assert {".env", "data/harness.db", "x.db", ".env.local"} <= set(out)


def test_no_obvious_secrets_in_tracked_files():
    files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    pat = re.compile(r"(swrelay\.v1\.[A-Za-z0-9_-]{10,}|whsec_[A-Za-z0-9+/=]{20,}|ghp_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9]{20,})")
    for f in files:
        if f.startswith("tests/") or f.endswith(".md") and f.startswith("docs/"):
            continue                                         # tests build throwaway secrets at run time
        text = (ROOT / f).read_text(errors="ignore")
        assert not pat.search(text), f
