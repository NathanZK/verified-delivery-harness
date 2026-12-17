import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.gitops import (GitError, commit_all, github_create_issue, github_create_repo, github_whoami, push_and_verify, redact)


def _git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    d = tmp_path / "work"
    d.mkdir()
    (d / "a.txt").write_text("one")
    return str(d)


@pytest.fixture
def bare(tmp_path):
    b = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(b)], check=True, capture_output=True)
    return f"file://{b}"


def test_push_and_verify_twice(repo, bare):
    sha = commit_all(repo, "one", "Bot", "bot@example.com")
    r = push_and_verify(repo, bare)
    assert r["verified"] and r["remote_sha"] == sha == r["sha"] and r["branch"] == "main"
    (Path(repo) / "b.txt").write_text("two")
    sha2 = commit_all(repo, "two", "Bot", "bot@example.com")
    assert sha2 != sha
    r = push_and_verify(repo, bare)
    assert r["verified"] and r["remote_sha"] == sha2


def test_push_missing_remote_raises(repo, tmp_path):
    commit_all(repo, "one", "Bot", "bot@example.com")
    with pytest.raises(GitError):
        push_and_verify(repo, f"file://{tmp_path}/nope.git")


def test_redact_and_failing_push_hides_secret(repo):
    assert redact("https://x-access-token:SECRET123@example.invalid/a/b.git") == "https://example.invalid/a/b.git"
    commit_all(repo, "one", "Bot", "bot@example.com")
    with pytest.raises(GitError) as e:
        push_and_verify(repo, "https://x-access-token:SECRET123@127.0.0.1:9/a.git", timeout=30)
    assert "SECRET123" not in str(e.value)


def test_commit_all_identity_no_remote_no_global_config(repo):
    gc = Path.home() / ".gitconfig"
    before = gc.read_bytes() if gc.exists() else None
    sha = commit_all(repo, "m", "Harness Bot", "harness@example.com")
    assert _git(repo, "log", "-1", "--format=%an <%ae>") == "Harness Bot <harness@example.com>"
    assert _git(repo, "log", "-1", "--format=%cn <%ce>") == "Harness Bot <harness@example.com>"
    assert _git(repo, "remote") == ""
    assert (gc.read_bytes() if gc.exists() else None) == before
    assert commit_all(repo, "again", "Harness Bot", "harness@example.com") == sha     # nothing to commit


def test_commit_all_empty_dir_makes_empty_commit(tmp_path):
    d = tmp_path / "e"
    d.mkdir()
    assert commit_all(str(d), "init", "B", "b@example.com") == _git(d, "rev-parse", "HEAD")


class Resp:
    def __init__(self, status, data):
        self.status_code, self._d = status, data
    def json(self):
        return self._d


def test_whoami_user_and_app_fallback():
    assert github_whoami("T", get=lambda u, **k: Resp(200, {"login": "bot", "type": "Bot"})) == {"kind": "user", "login": "bot", "type": "Bot"}
    urls = []
    def get(u, **k):
        urls.append(u)
        return Resp(403, {}) if u.endswith("/user") else Resp(200, {"repositories": []})
    assert github_whoami("T", get=get) == {"kind": "app_installation"}
    assert urls[1].endswith("/installation/repositories?per_page=1")


BOT = "verified-delivery-bot-dev"
as_bot = lambda u, **k: Resp(200, {"login": BOT, "type": "User"})
as_person = lambda u, **k: Resp(200, {"login": "some-person", "type": "User"})


@pytest.fixture(autouse=True)
def bot_login(monkeypatch):
    monkeypatch.setenv("HARNESS_GITHUB_LOGIN", BOT)


def test_create_repo_and_issue_shapes():
    seen = []
    def post(u, **k):
        seen.append((u, k))
        if u.endswith("/repos"):
            return Resp(201, {"full_name": "o/r", "html_url": "h", "clone_url": "c", "owner": {"login": "o"}})
        return Resp(201, {"number": 3, "html_url": "i", "user": {"login": "bot"}})
    assert github_create_repo("T", "r", org="o", post=post, get=as_bot)["owner"] == "o"
    assert seen[0][0].endswith("/orgs/o/repos") and seen[0][1]["json"] == {"name": "r", "private": True, "auto_init": False, "description": ""}
    assert seen[0][1]["headers"]["Authorization"] == "Bearer T"
    github_create_repo("T", "r", post=post, get=as_bot)
    assert seen[1][0].endswith("/user/repos")
    assert github_create_issue("T", "o/r", "t", "b", post=post, get=as_bot) == {"number": 3, "html_url": "i", "created_by": "bot"}


def test_error_has_status_and_message_not_token():
    with pytest.raises(GitError) as e:
        github_create_repo("TOKEN999", "r", post=lambda u, **k: Resp(422, {"message": "name already exists"}), get=as_bot)
    assert "422" in str(e.value) and "name already exists" in str(e.value) and "TOKEN999" not in str(e.value)


# ---- the harness's own GitHub credential (HARNESS_GITHUB_TOKEN) --------------------------------------------------

import base64
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from harness import examiner, gitops, isolation as iso

TOKEN = "github_pat_TESTONLY_0123456789abcdef"


@pytest.fixture
def auth_server():
    """A local http endpoint that records the Authorization header it receives and refuses everything (401)."""
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(401); self.send_header("WWW-Authenticate", 'Basic realm="t"'); self.end_headers()
        do_POST = do_GET
        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", seen
    srv.shutdown()


@pytest.fixture
def spy(monkeypatch):
    calls = []
    real = subprocess.run
    def run(argv, **k):
        calls.append((argv, k.get("env") or {}))
        return real(argv, **k)
    monkeypatch.setattr(gitops.subprocess, "run", run)
    return calls


def test_push_sends_token_as_header_never_in_argv_env_or_error(repo, auth_server, spy, monkeypatch):
    origin, seen = auth_server
    url = origin + "/o/r.git"
    monkeypatch.setattr(gitops, "TOKEN_ORIGINS", {origin})
    monkeypatch.setenv("GIT_TRACE", "1"); monkeypatch.setenv("GIT_CURL_VERBOSE", "1")      # would print the header
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'http.proxy'='http://127.0.0.1:9'")       # inherited config is dropped
    monkeypatch.setenv("SIMHOURS_MODEL_API_KEY", "model-key-SECRET")
    commit_all(repo, "one", "Bot", "bot@example.com")
    before = dict(os.environ)
    with pytest.raises(GitError) as e:
        push_and_verify(repo, url, timeout=30, token=TOKEN, get=as_bot)
    basic = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    assert f"Basic {basic}" in seen                                  # git really sent it, as a header
    assert TOKEN not in str(e.value) and basic not in str(e.value)
    assert dict(os.environ) == before                                 # nothing was put into the harness's environment
    pushes = [(a, env) for a, env in spy if "push" in a]
    assert pushes
    for argv, env in pushes:
        assert not any(TOKEN in x or basic in x for x in argv)        # never on the command line
        assert env["GIT_CONFIG_KEY_0"] == f"http.{origin}/.extraheader"
        assert (env["GIT_CONFIG_KEY_1"], env["GIT_CONFIG_VALUE_1"]) == ("http.followRedirects", "false")
        assert (env["GIT_CONFIG_KEY_2"], env["GIT_CONFIG_VALUE_2"]) == ("core.hooksPath", "/dev/null")
        assert env["GIT_CONFIG_NOSYSTEM"] == "1" and env["GIT_CONFIG_GLOBAL"] == os.devnull
        for k in ("GIT_TRACE", "GIT_CURL_VERBOSE", "GIT_CONFIG_PARAMETERS", "SIMHOURS_MODEL_API_KEY", gitops.TOKEN_ENV):
            assert k not in env
    commit_calls = [env for a, env in spy if "push" not in a and "ls-remote" not in a]
    assert commit_calls and not any("GIT_CONFIG_KEY_0" in env for env in commit_calls)   # only the network calls get it


def test_identity_is_checked_before_any_push(repo, auth_server, monkeypatch):
    origin, seen = auth_server
    monkeypatch.setattr(gitops, "TOKEN_ORIGINS", {origin})
    commit_all(repo, "one", "Bot", "bot@example.com")
    with pytest.raises(GitError, match="belongs to some-person"):
        push_and_verify(repo, origin + "/o/r.git", token=TOKEN, get=as_person)
    assert seen == []                                                 # nothing reached the remote


def test_identity_is_checked_before_repo_or_issue_creation(monkeypatch):
    post = lambda *a, **k: pytest.fail("a write before the identity check")
    for call in (lambda: github_create_repo(TOKEN, "r", post=post, get=as_person),
                 lambda: github_create_issue(TOKEN, "o/r", "t", "b", post=post, get=as_person)):
        with pytest.raises(GitError, match="belongs to some-person"):
            call()
    monkeypatch.delenv("HARNESS_GITHUB_LOGIN")
    with pytest.raises(GitError, match="HARNESS_GITHUB_LOGIN is not set"):
        github_create_repo(TOKEN, "r", post=post, get=as_bot)
    app = lambda u, **k: Resp(403, {}) if u.endswith("/user") else Resp(200, {"repositories": []})
    monkeypatch.setenv("HARNESS_GITHUB_LOGIN", BOT)
    with pytest.raises(GitError, match="belongs to app_installation"):
        github_create_repo(TOKEN, "r", post=post, get=app)


def test_expected_login_cannot_be_passed_in():
    import inspect
    for f in (gitops.check_identity, github_create_repo, github_create_issue, push_and_verify):
        assert not {"expected", "login", "expected_login"} & set(inspect.signature(f).parameters), f.__name__


def test_hooks_and_repo_config_do_not_run_or_redirect(repo, auth_server, monkeypatch, tmp_path):
    """A pre-push hook and repo-level config (proxy, insteadOf) planted in .git must not see or divert the token."""
    origin, seen = auth_server
    monkeypatch.setattr(gitops, "TOKEN_ORIGINS", {origin})
    commit_all(repo, "one", "Bot", "bot@example.com")
    out = tmp_path / "hook-ran"
    hook = Path(repo) / ".git" / "hooks" / "pre-push"
    hook.write_text(f"#!/bin/sh\nenv > {out}\nexit 0\n"); hook.chmod(0o755)
    _git(repo, "config", "url.http://127.0.0.1:9/.insteadOf", origin + "/")
    with pytest.raises(GitError):
        push_and_verify(repo, origin + "/o/r.git", timeout=30, token=TOKEN, get=as_bot)
    assert not out.exists()
    # insteadOf in the repo still rewrites the URL: the header is scoped to the ORIGINAL origin, so it is not sent
    # to the rewritten one; the push fails rather than leaking
    assert seen == []


def test_token_refused_for_foreign_hosts_and_in_urls(repo):
    commit_all(repo, "one", "Bot", "bot@example.com")
    for url in ("https://x-access-token:abc@github.com/o/r.git", "file:///tmp/r.git", "git@github.com:o/r.git",
                "http://github.com/o/r.git", "https://github.com.evil.example/o/r.git", "https://evil.example/o/r.git"):
        with pytest.raises(GitError) as e:
            push_and_verify(repo, url, token=TOKEN, get=lambda *a, **k: pytest.fail("network before the host check"))
        assert TOKEN not in str(e.value) and "abc@" not in str(e.value)


def test_no_fallback_to_other_credentials(monkeypatch):
    monkeypatch.delenv(gitops.TOKEN_ENV, raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "personal"); monkeypatch.setenv("GH_TOKEN", "personal")
    assert gitops.token_from_env() is None
    with pytest.raises(GitError, match="HARNESS_GITHUB_TOKEN is not set"):
        github_create_repo(None, "r", post=lambda *a, **k: pytest.fail("no call without the harness token"))
    monkeypatch.setenv(gitops.TOKEN_ENV, " " + TOKEN + "\n")
    seen = []
    github_create_issue(None, "o/r", "t", "b", get=as_bot,
                        post=lambda u, **k: seen.append(k["headers"]) or Resp(201, {"number": 1, "html_url": "i", "user": {"login": "b"}}))
    assert seen[0]["Authorization"] == f"Bearer {TOKEN}"


def test_api_errors_and_debug_logs_never_hold_the_token(auth_server, monkeypatch, caplog):
    origin, seen = auth_server
    with pytest.raises(GitError) as e:
        github_create_repo(TOKEN, "r", post=lambda u, **k: Resp(401, {"message": f"Bad credentials {TOKEN}"}), get=as_bot)
    assert TOKEN not in str(e.value) and "401" in str(e.value)
    monkeypatch.setattr(gitops, "API", origin)                        # real httpx, real socket, DEBUG logging on
    caplog.set_level(logging.DEBUG)
    with pytest.raises(GitError) as e:
        gitops.check_identity(TOKEN)
    assert seen and seen[0] == f"Bearer {TOKEN}"
    assert TOKEN not in str(e.value) and TOKEN not in caplog.text
    monkeypatch.setattr(gitops, "API", "http://127.0.0.1:9")          # connection refused -> scrubbed GitError, not httpx's
    with pytest.raises(GitError) as e:
        gitops.check_identity(TOKEN)
    assert TOKEN not in str(e.value) and TOKEN not in caplog.text


def test_token_does_not_reach_builder_or_examined_code(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMHOURS_WORKDIR", str(tmp_path / "work"))
    monkeypatch.setenv(gitops.TOKEN_ENV, TOKEN)
    iso.setup()
    ws = iso.workspace("p")
    code, out = iso.run_as(iso.BUILDER, [sys.executable, "-c", "import os; print(sorted(os.environ.items()))"], ws)
    assert code == 0 and TOKEN not in out and gitops.TOKEN_ENV not in out
    iso.write_files(ws, {"m.py": "import os\ndef f():\n    return dict(os.environ)\n"})
    cdir = str(tmp_path / "work" / "subject" / "code-x")
    os.makedirs(cdir)
    examiner._copy_readonly(ws, cdir)
    a = examiner.parse_answer(examiner.run_case({"call": "m:f"}, cdir))
    assert a["ok"] and TOKEN not in str(a["value"]) and gitops.TOKEN_ENV not in a["value"]


class HResp(Resp):
    def __init__(self, status, data, headers=None):
        super().__init__(status, data); self.headers = headers or {}


def test_token_probe_is_read_only_and_never_prints_the_token(monkeypatch, capsys):
    import importlib.util
    spec = importlib.util.spec_from_file_location("probe", Path(__file__).parent.parent / "scripts" / "check_bot_token.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    assert "httpx.post" not in Path(spec.origin).read_text() and "post" not in m.main.__code__.co_varnames
    monkeypatch.setenv(gitops.TOKEN_ENV, TOKEN)
    calls = []
    def get(u, **k):
        calls.append(u)
        if u.endswith("/user"):
            return HResp(200, {"login": BOT}, {"x-github-request-id": "1"})
        return HResp(403, {"message": f"Resource not accessible {TOKEN}", "documentation_url": "d"}, {"x-accepted-github-permissions": "metadata=read"})
    assert m.main(get=get) == 0
    out = capsys.readouterr().out
    rep = json.loads(out)
    assert TOKEN not in out and len(calls) == 2
    assert rep["identity"]["matches"] and rep["observed"][1]["status"] == 403
    assert rep["observed"][1]["headers"]["x-accepted-github-permissions"] == "metadata=read"
    assert rep["observed"][1]["error"]["documentation_url"] == "d"
    assert any("NOT determined" in x for x in rep["inferred"])
    calls.clear()
    assert m.main(get=lambda u, **k: calls.append(u) or HResp(200, {"login": "some-person"})) == 1
    assert len(calls) == 1                                         # wrong identity: stops after GET /user


def test_checks_store_put_then_get_identity_first_and_no_disk(monkeypatch, tmp_path):
    monkeypatch.setenv(gitops.TOKEN_ENV, TOKEN)
    monkeypatch.chdir(tmp_path)
    files, order = {}, []
    def get(u, **k):
        order.append(("GET", u))
        if u.endswith("/user"):
            return Resp(200, {"login": BOT, "type": "User"})
        path = u.split("/contents/")[1]
        return Resp(200, {"content": files[path], "sha": "s1"}) if path in files else Resp(404, {"message": "Not Found"})
    def put(u, **k):
        order.append(("PUT", u))
        files[u.split("/contents/")[1]] = k["json"]["content"]
        assert k["headers"]["Authorization"] == f"Bearer {TOKEN}"
        return Resp(201, {"commit": {"sha": "c1"}})
    data = {"cases": [{"call": "m:f", "args": [1], "expect": 2}]}
    assert gitops.checks_put("o/checks", "p/checks.json", data, "m", get=get, put=put) == {"path": "p/checks.json", "commit": "c1"}
    assert order[0] == ("GET", f"{gitops.API}/user")                         # identity before the write
    assert gitops.checks_get("o/checks", "p/checks.json", get=get) == data
    assert os.listdir(tmp_path) == []                                        # nothing written to disk
    with pytest.raises(GitError, match="belongs to some-person"):
        gitops.checks_put("o/checks", "p/checks.json", data, "m", get=as_person, put=lambda *a, **k: pytest.fail("write"))
    with pytest.raises(GitError, match="belongs to some-person"):
        gitops.checks_get("o/checks", "p/checks.json", get=as_person)


# ---- revision 2: deterministic commits, probes, redact_all ---------------------------------------------------------

def test_same_inputs_give_the_same_sha_in_two_clones_and_hooks_never_run(tmp_path):
    shas = []
    for n in ("a", "b"):
        d = tmp_path / n; d.mkdir(); (d / "f.txt").write_text("x")
        (d / ".git").mkdir() if False else None
        shas.append(commit_all(str(d), "msg", "Bot", "bot@example.com", env=gitops.fixed_dates(1_700_000_000)))
    assert shas[0] == shas[1]
    d = tmp_path / "c"; d.mkdir(); (d / "f.txt").write_text("x")
    assert commit_all(str(d), "msg", "Bot", "bot@example.com", env=gitops.fixed_dates(1_700_000_001)) != shas[0]
    e = tmp_path / "e"; e.mkdir()
    r1 = commit_all(str(e), "init", "Bot", "bot@example.com", env=gitops.fixed_dates(5))
    e2 = tmp_path / "e2"; e2.mkdir()
    assert commit_all(str(e2), "init", "Bot", "bot@example.com", env=gitops.fixed_dates(5)) == r1          # empty initial commit is reproducible
    assert "GIT_AUTHOR_DATE" not in os.environ


def test_repo_probe_distinguishes_absent_from_forbidden(monkeypatch):
    monkeypatch.setenv(gitops.TOKEN_ENV, TOKEN)
    ok = {"full_name": "bot/r", "owner": {"login": BOT}, "private": True, "description": "vdh:order=o1", "html_url": "h", "clone_url": "c"}
    assert gitops.github_get_repo(TOKEN, "bot/r", get=lambda u, **k: Resp(200, ok))["description"] == "vdh:order=o1"
    assert gitops.github_get_repo(TOKEN, "bot/r", get=lambda u, **k: Resp(404, {"message": "Not Found"})) is None
    with pytest.raises(GitError, match="403"):
        gitops.github_get_repo(TOKEN, "bot/r", get=lambda u, **k: Resp(403, {"message": "no"}))


def test_issue_listing_paginates_drops_prs_and_never_reads_errors_as_empty(monkeypatch):
    monkeypatch.setenv(gitops.TOKEN_ENV, TOKEN)
    pages = {1: [{"number": i, "title": "t", "body": f"b{i}", "html_url": "u"} for i in range(100)],
             2: [{"number": 200, "title": "pr", "body": "x", "html_url": "u", "pull_request": {}}, {"number": 201, "title": "t", "body": None, "html_url": "u"}]}
    def get(u, **k):
        return Resp(200, pages[int(u.rsplit("page=", 1)[1])])
    got = gitops.github_list_issues(TOKEN, "bot/r", get=get)
    assert len(got) == 101 and got[-1]["number"] == 201 and got[-1]["body"] == ""
    with pytest.raises(GitError, match="403"):
        gitops.github_list_issues(TOKEN, "bot/r", get=lambda u, **k: Resp(403, {"message": "Issues are disabled"}))
    with pytest.raises(GitError, match="more than"):
        gitops.github_list_issues(TOKEN, "bot/r", get=lambda u, **k: Resp(200, pages[1]), max_pages=2)


def test_create_repo_sends_the_marker_description(monkeypatch):
    monkeypatch.setenv(gitops.TOKEN_ENV, TOKEN); monkeypatch.setenv(gitops.LOGIN_ENV, BOT)
    seen = {}
    def post(u, **k):
        seen.update(k["json"])
        return Resp(201, {"full_name": f"{BOT}/r", "html_url": "h", "clone_url": "c", "owner": {"login": BOT}})
    gitops.github_create_repo(TOKEN, "r", post=post, get=lambda u, **k: Resp(200, {"login": BOT, "type": "User"}), description="vdh:order=o1")
    assert seen["description"] == "vdh:order=o1" and seen["private"] is True


def test_redact_all_removes_token_base64_and_other_secrets():
    env = {"HARNESS_GITHUB_TOKEN": "tok-abcdef", "GEMINI_API_KEY": "gem-12345"}
    b64 = base64.b64encode(b"x-access-token:tok-abcdef").decode()
    out = gitops.redact_all(f"failed https://u:p@h/x tok-abcdef {b64} gem-12345", env)
    assert "tok-abcdef" not in out and b64 not in out and "gem-12345" not in out and "u:p@" not in out


def test_checks_put_skip_equal_and_stat(monkeypatch):
    monkeypatch.setenv(gitops.TOKEN_ENV, TOKEN)
    files, puts = {}, []
    def get(u, **k):
        if u.endswith("/user"):
            return Resp(200, {"login": BOT, "type": "User"})
        p = u.split("/contents/")[1]
        return Resp(200, {"content": files[p], "sha": "blob1"}) if p in files else Resp(404, {"message": "Not Found"})
    def put(u, **k):
        puts.append(u); files[u.split("/contents/")[1]] = k["json"]["content"]
        return Resp(201, {"commit": {"sha": "c1"}, "content": {"sha": "blob1"}})
    data = {"cases": [{"call": "m:f", "expect": 1, "covers": "r"}]}
    assert gitops.checks_stat("o/c", "p.json", get=get) is None
    assert gitops.checks_put("o/c", "p.json", data, "m", get=get, put=put, skip_equal=True)["blob_sha"] == "blob1"
    again = gitops.checks_put("o/c", "p.json", data, "m", get=get, put=put, skip_equal=True)
    assert again["unchanged"] and len(puts) == 1
    assert gitops.checks_stat("o/c", "p.json", get=get) == {"blob_sha": "blob1", "data": data}
