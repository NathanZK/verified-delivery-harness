"""Builder / examiner isolation by operating-system identity, not by convention.

Four identities in the container: the harness (root), and three unprivileged users created in the image: `builder`
(runs what the model wrote, in its workspace), `examiner` (may read the stored checks) and `subject` (runs one examined
call at a time; see harness/examiner.py, which decides the verdict).
Layout under SIMHOURS_WORKDIR (default /work):

  <root>/                 root 0711   traversable, not listable
  <root>/harness/         root 0700   harness state, ledger, secrets never leave here
  <root>/builder/         root:builder  0710   only the builder can enter
  <root>/builder/<p>/     builder 0700  the builder's workspace for product p
  <root>/checks/          root:examiner 0710   only the examiner can enter
  <root>/checks/<p>/      root:examiner 0750, files 0640: examiner reads, nobody but root writes
  <root>/subject/         root:subject  0710   only the subject can enter
  <root>/subject/code-*/  root 0755, files 0644: the examined copy of the code, read-only to the subject
  <root>/subject/c-*/     subject 0700  one case's working dir; deleted after the case

Everything the builder runs, runs as `builder` with a minimal environment (no keys, no tokens) and its own TMPDIR. Shared
world-writable directories (/tmp, /var/tmp, /dev/shm, /dev/mqueue) are closed at setup so examined code cannot drop
anything where the builder could read it, and every process and SysV IPC object of a role is removed when its step ends.

When the harness is not root or the users do not exist (a developer laptop), nothing is enforced: every result then says
isolated=False, and nothing may claim isolation from it.
"""
from __future__ import annotations

import os
import re
import pwd
import grp
import shutil
import signal
import subprocess
import sys
import json

BUILDER, EXAMINER, SUBJECT = "builder", "examiner", "subject"
SHARED_TMP = ("/tmp", "/var/tmp", "/dev/shm", "/dev/mqueue", "/run/lock", "/var/lock")
# modules the code under test may not provide: a local pytest.py or json.py would replace the real one
SHADOWED = set(sys.stdlib_module_names) | {"pytest", "_pytest", "py", "pluggy", "iniconfig"}
CONFIG_FILES = {"conftest.py", "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini", ".pytest_cache", "sitecustomize.py", "usercustomize.py"}


def _user(name):
    try:
        return pwd.getpwnam(name)
    except KeyError:
        return None


def enforced() -> bool:
    return os.geteuid() == 0 and all(_user(n) is not None for n in (BUILDER, EXAMINER, SUBJECT))


def root_dir() -> str:
    """HARNESS_WORKDIR (or SIMHOURS_WORKDIR); default /work as root (the image), else ~/.vdh-harness/work (a Mac)."""
    return (os.environ.get("HARNESS_WORKDIR") or os.environ.get("SIMHOURS_WORKDIR")
            or ("/work" if os.geteuid() == 0 else os.path.expanduser("~/.vdh-harness/work")))


def _mk(path, mode, uid=0, gid=0):
    os.makedirs(path, exist_ok=True)
    if enforced():
        os.chown(path, uid, gid)
    os.chmod(path, mode)
    return path


def setup() -> dict:
    """Create the layout and close shared temp dirs. Idempotent; returns what it did."""
    r = root_dir()
    if not enforced():
        for d in ("harness", "builder", "checks", "subject"):
            os.makedirs(os.path.join(r, d), exist_ok=True)
        return {"isolated": False, "root": r}
    b, e = _user(BUILDER), _user(EXAMINER)
    _mk(r, 0o711)
    _mk(os.path.join(r, "harness"), 0o700)
    _mk(os.path.join(r, "builder"), 0o710, 0, b.pw_gid)
    _mk(os.path.join(r, "checks"), 0o710, 0, e.pw_gid)
    _mk(os.path.join(r, "subject"), 0o710, 0, _user(SUBJECT).pw_gid)
    closed = []
    for d in SHARED_TMP:
        if os.path.isdir(d) and not os.path.islink(d):
            try:
                os.chmod(d, 0o1700)          # root only; each role gets its own TMPDIR in its home
                closed.append(d)
            except OSError:
                pass
    for u in (b, e):
        _mk(os.path.join(u.pw_dir, "tmp"), 0o700, u.pw_uid, u.pw_gid)
    return {"isolated": True, "root": r, "closed_tmp": closed}


def workspace(product: str) -> str:
    b = _user(BUILDER) if enforced() else None
    p = os.path.join(root_dir(), "builder", product)
    return _mk(p, 0o700, b.pw_uid, b.pw_gid) if b else _mk(p, 0o755)


def chown_tree(path, role):
    """Hand files the harness wrote (the model's output) to the role that owns the tree."""
    if not enforced():
        return
    u = _user(role)
    for dirpath, dirs, files in os.walk(path):
        for n in [dirpath] + [os.path.join(dirpath, f) for f in files]:
            os.lchown(n, u.pw_uid, u.pw_gid)


def _pids_of(uid: int) -> list[int]:
    """Processes whose real or effective uid is the role's. Read from /proc/<pid>/status, not the owner of /proc/<pid>:
    a process can make itself non-dumpable, and its /proc entry then belongs to root."""
    pids = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/status") as fh:
                st = dict(l.split(":", 1) for l in fh if ":" in l)
            if str(uid) not in st["Uid"].split()[0:2]:
                continue
            if st["State"].split()[0] == "Z":       # dead, runs nothing; when the harness is pid 1, orphans end up its children
                if int(st["PPid"]) == os.getpid():
                    try:
                        os.waitpid(int(pid), os.WNOHANG)    # reap it; subprocess never knew this orphan
                    except ChildProcessError:
                        pass
                continue
            pids.append(int(pid))
        except (FileNotFoundError, ProcessLookupError, KeyError, ValueError, OSError):
            pass
    return pids


def _remove_ipc(uid: int):
    """SysV shared memory, queues and semaphores outlive their processes: remove every one the role owns."""
    for kind, flag in (("shm", "-m"), ("msg", "-q"), ("sem", "-s")):
        try:
            with open(f"/proc/sysvipc/{kind}") as fh:
                rows = [l.split() for l in fh.readlines()[1:]]
        except OSError:
            continue
        head = {"shm": 7, "msg": 7, "sem": 4}[kind]      # column of the owner uid in /proc/sysvipc/<kind>
        for r in rows:
            if len(r) > head and r[head] == str(uid):
                # as the owner: containers usually drop CAP_IPC_OWNER, so root itself may not remove another user's object
                subprocess.run(["ipcrm", flag, r[1]], capture_output=True, user=uid, group=pwd.getpwuid(uid).pw_gid, extra_groups=[], env={"PATH": "/usr/bin:/bin"})


def kill_role(role):
    """SIGKILL every process of the role until none is left (a fork loop cannot outrun it), then drop its IPC objects."""
    if not enforced():
        return 0
    uid, n = _user(role).pw_uid, 0
    for _ in range(50):
        pids = _pids_of(uid)
        if not pids:
            break
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL); n += 1
            except (ProcessLookupError, PermissionError):
                pass
    _remove_ipc(uid)
    return n


def run_as(role: str, argv: list, cwd: str, timeout: float = 120, stdin: str | None = None) -> tuple[int, str]:
    """Run argv as the role with a clean environment; returns (exit, combined output). The role's processes are killed after."""
    u = _user(role) if enforced() else None
    home = u.pw_dir if u else os.path.expanduser("~")
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": home, "TMPDIR": os.path.join(home, "tmp") if u else os.environ.get("TMPDIR", "/tmp"),
           "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1"}
    kw = dict(user=u.pw_uid, group=u.pw_gid, extra_groups=[], umask=0o077) if u else {}
    try:
        p = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, input=stdin, **kw)
        code, out = p.returncode, (p.stdout + p.stderr)
    except subprocess.TimeoutExpired as e:
        code, out = 124, f"timeout after {timeout}s"
    finally:
        kill_role(role)
    return code, out


_WRITER = ("import json,os,sys\n"
           "for p,c in json.load(sys.stdin).items():\n"
           " d=os.path.dirname(p)\n"
           " d and os.makedirs(d,exist_ok=True)\n"
           " fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)\n"
           " os.write(fd,c.encode()); os.close(fd)\n")


def write_files(ws: str, files: dict[str, str]):
    """Write the model's files into the builder's workspace AS the builder: a symlink the builder planted in an earlier round
    can then only lead where the builder itself may write. Never written by root."""
    code, out = run_as(BUILDER, [sys.executable, "-I", "-c", _WRITER], ws, 60, stdin=json.dumps(files))
    if code != 0:
        raise OSError(f"writing the model's files failed: {out[-300:]}")


_IMPORT_ALL = ("import importlib,pathlib,sys\n"
               "sys.path.insert(0,'.')\n"
               "for f in sorted(pathlib.Path('.').glob('*.py')):\n"
               " if not (f.stem.startswith('test_') or f.stem.endswith('_test') or f.stem=='conftest'): importlib.import_module(f.stem)\n")


def visible_tests(ws: str, timeout: float = 120) -> tuple[int, str]:
    """The builder's own tests, run as the builder, after every root module imports. A pass needs at least one test that ran and passed."""
    # a rewrite within the same second and size would otherwise run the agent's stale bytecode
    for d, subdirs, _ in os.walk(ws):
        if "__pycache__" in subdirs:
            shutil.rmtree(os.path.join(d, "__pycache__"), ignore_errors=True)
    chown_tree(ws, BUILDER)
    code, out = run_as(BUILDER, [sys.executable, "-B", "-P", "-c", _IMPORT_ALL], ws, timeout)
    if code != 0:
        return code, f"IMPORT CHECK FAILED: the code cannot be imported, so no test was run. Fix this first:\n{out}"
    code, out = run_as(BUILDER, [sys.executable, "-B", "-P", "-m", "pytest", "-q", "-p", "no:cacheprovider"], ws, timeout)
    if code == 0 and not re.search(r"\b\d+ passed\b", out):
        return 1, out + "\nFAILED no test ran and passed"
    return code, out


def store_checks(product: str, cases: list) -> str:
    """Store the product's check cases where neither the builder nor the subject can read them, and only root can write."""
    if not isinstance(cases, list) or not cases or not all(isinstance(c, dict) and ":" in str(c.get("call", "")) for c in cases):
        raise ValueError("checks must be a non-empty list of cases with a 'module:function' call")
    e = _user(EXAMINER) if enforced() else None
    d = _mk(os.path.join(root_dir(), "checks", product), 0o750, 0, e.pw_gid if e else 0)
    path = os.path.join(d, "checks.json")
    with open(path, "w") as fh:
        json.dump({"cases": cases}, fh)
    if e:
        os.chown(path, 0, e.pw_gid)
    os.chmod(path, 0o640)
    return d


def _copy_code(src: str, dst: str):
    """Copy the builder's code, not its tests or pytest configuration, never following a symlink."""
    for dirpath, dirs, files in os.walk(src, followlinks=False):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(dirpath, d)) and d not in CONFIG_FILES and not d.startswith(".")
                   and not d.startswith("test_") and not (dirpath == src and d in SHADOWED)]
        for f in files:
            s = os.path.join(dirpath, f)
            if os.path.islink(s) or not os.path.isfile(s) or f in CONFIG_FILES or f.startswith("test_") or f.endswith("_test.py") \
                    or (dirpath == src and f.endswith(".py") and f[:-3] in SHADOWED):
                continue
            t = os.path.join(dst, os.path.relpath(s, src))
            os.makedirs(os.path.dirname(t), exist_ok=True)
            fd = os.open(s, os.O_RDONLY | os.O_NOFOLLOW)     # a file swapped for a link after the walk is refused, not followed
            with os.fdopen(fd, "rb") as fin, open(t, "wb") as fout:
                shutil.copyfileobj(fin, fout)
