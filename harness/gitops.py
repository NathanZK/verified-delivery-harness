"""Git and GitHub plumbing for the product repository: commit, push-and-verify, and the REST calls that create the repo and issues.

The harness's GitHub identity comes from HARNESS_GITHUB_TOKEN only: no GITHUB_TOKEN / GH_TOKEN fallback, never `gh`, never a
git credential helper (so a developer's own login, e.g. in the macOS keychain, can never stand in). check_identity() refuses a
token that belongs to anyone but HARNESS_GITHUB_LOGIN, and every write with the token (repo, issue, push) runs that check
first. The expected login is read from the harness's own environment at the moment of the check; no argument can set it.

The token never goes into argv, a URL, a file or a log line:
- API calls send it in an Authorization header.
- git gets it as an http.<scheme>://<host>/.extraheader set through GIT_CONFIG_COUNT/KEY/VALUE environment variables, scoped to
  the remote's own host, so it is sent to no other host. The environment of a root process is unreadable to other users.
- the token is sent only to TOKEN_ORIGINS (https://github.com); a remote anywhere else is refused before any network call.
- git runs with no system or global config (GIT_CONFIG_NOSYSTEM, GIT_CONFIG_GLOBAL=/dev/null) and core.hooksPath=/dev/null,
  so neither the developer's ~/.gitconfig nor a hook or config in the repository can run code or redirect the push; the header
  configuration is given to that one git process only, never put in os.environ.
- git runs without the harness's other secrets and without GIT_TRACE* / GIT_CURL_VERBOSE (which would print headers), and every
  error message is scrubbed of URL userinfo, the token and its base64 form.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import time
from urllib.parse import urlsplit

import httpx

from harness.credentials import SECRET_ENVS, TOKEN_ENV, CredentialError, github_token, is_secret_name, SECRET_NAME

API = "https://api.github.com"
LOGIN_ENV = "HARNESS_GITHUB_LOGIN"
TOKEN_ORIGINS = {"https://github.com"}      # where git may send the token


class GitError(Exception):
    pass


def redact(url: str) -> str:
    """Drop user:password@ or token@ from every URL in the text."""
    return re.sub(r"(://)[^/@\s]*@", r"\1", url)


def token_from_env(env=None) -> str | None:
    """The harness's GitHub token (harness/credentials.py): HARNESS_GITHUB_TOKEN or a strict-permission HARNESS_GITHUB_TOKEN_FILE. No other source."""
    return github_token(env)


def _require(token: str | None) -> str:
    try:
        t = token or token_from_env()
    except CredentialError as e:
        raise GitError(str(e)) from None
    if not t:
        raise GitError(f"{TOKEN_ENV} is not set; the harness has no other GitHub credential")
    return t


def _scrub(text: str, secrets=()) -> str:
    text = redact(text)
    for sec in secrets:
        if sec:
            text = text.replace(sec, "[redacted]")
    return text


def _auth_env(remote_url: str, token: str) -> tuple[dict, tuple]:
    """git configuration, by environment, that sends the token as a header to the remote's own host only."""
    u = urlsplit(remote_url)
    if u.username or u.password:
        raise GitError("the remote URL carries credentials; give the token through the environment only")
    if f"{u.scheme}://{u.netloc}".lower() not in TOKEN_ORIGINS:
        raise GitError(f"the GitHub token is only sent to {sorted(TOKEN_ORIGINS)}, not to {redact(remote_url)}")
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return ({"GIT_CONFIG_COUNT": "3", "GIT_CONFIG_KEY_0": f"http.{u.scheme}://{u.netloc}/.extraheader",
             "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
             "GIT_CONFIG_KEY_1": "http.followRedirects", "GIT_CONFIG_VALUE_1": "false",     # a redirect never carries it elsewhere
             "GIT_CONFIG_KEY_2": "core.hooksPath", "GIT_CONFIG_VALUE_2": "/dev/null"},      # no hook runs with it in its environment
            (token, basic))


def _git(args: list[str], cwd: str | None = None, timeout: float = 120, extra_env: dict | None = None, secrets=()) -> str:
    env = {k: v for k, v in os.environ.items()
           if not is_secret_name(k) and not k.startswith(("GIT_TRACE", "GIT_CURL", "GIT_CONFIG", "GIT_ASKPASS", "SSH_ASKPASS"))}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",                         # fail instead of asking
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}, **(extra_env or {}))  # no ~/.gitconfig, no /etc/gitconfig
    try:
        p = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise GitError(redact_all(_scrub(f"git {' '.join(args)} timed out", secrets))) from None
    if p.returncode:
        # git echoes the remote URL in stderr, so scrub both the argv and the output
        raise GitError(redact_all(_scrub(f"git {' '.join(args)} failed: {p.stderr.strip()}", secrets)))
    return p.stdout.strip()


def _head(repo_dir: str) -> str | None:
    try:
        return _git(["rev-parse", "--verify", "HEAD"], repo_dir)
    except GitError:
        return None


def fixed_dates(epoch: int) -> dict:
    """Environment for commit_all that fixes author and committer dates: the same tree, message, identity and parent then give the same SHA."""
    d = time.strftime("%Y-%m-%dT%H:%M:%S+0000", time.gmtime(int(epoch)))
    return {"GIT_AUTHOR_DATE": d, "GIT_COMMITTER_DATE": d}


def commit_all(repo_dir: str, message: str, author_name: str, author_email: str, env: dict | None = None) -> str:
    """Commit everything. `env` (per command, never os.environ) may fix the dates; hooks never run."""
    if not os.path.isdir(os.path.join(repo_dir, ".git")):
        _git(["init", "-b", "main"], repo_dir)
    _git(["-c", "core.hooksPath=/dev/null", "add", "-A"], repo_dir)
    head = _head(repo_dir)
    if head and not _git(["status", "--porcelain"], repo_dir):
        return head
    ident = ["-c", f"user.name={author_name}", "-c", f"user.email={author_email}", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"]
    _git([*ident, "commit", "-m", message, *([] if head else ["--allow-empty"])], repo_dir, extra_env=env)   # per command, never global config
    return _head(repo_dir)


def push_and_verify(repo_dir: str, remote_url: str, branch: str = "main", timeout: float = 120, token: str | None = None,
                    get=None) -> dict:
    """Push HEAD and read the branch back. With `token`, the token's owner is checked first, then git authenticates by an
    environment-supplied header (see module doc)."""
    auth, secrets = ({}, ())
    if token:
        auth, secrets = _auth_env(remote_url, token)          # refuses a foreign host before any network call
        check_identity(token=token, get=get)
    sha = _git(["rev-parse", "HEAD"], repo_dir)
    ref = f"refs/heads/{branch}"
    # URL inline: no named remote, so no credentials in .git/config; no credential helper, so a developer's own login
    # (e.g. the macOS keychain) can never stand in for the harness's identity
    nohelper = ["-c", "credential.helper="]
    _git([*nohelper, "push", remote_url, f"HEAD:{ref}"], repo_dir, timeout, auth, secrets)
    out = _git([*nohelper, "ls-remote", remote_url, ref], repo_dir, timeout, auth, secrets)
    remote_sha = out.split()[0] if out else None
    return {"sha": sha, "remote_sha": remote_sha, "verified": sha == remote_sha, "remote": redact(remote_url), "branch": branch}


def _call(method, url: str, token: str, **kw):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    try:
        return method(url, headers=headers, timeout=30, **kw)       # httpx never follows a redirect unless asked
    except httpx.HTTPError as e:
        raise GitError(_scrub(f"GitHub request failed: {type(e).__name__}: {e}", (token,))) from None


def _ok(r, token: str = "") -> dict:
    if not 200 <= r.status_code < 300:
        try:
            msg = str(r.json().get("message", ""))
        except Exception:
            msg = ""
        raise GitError(_scrub(f"GitHub HTTP {r.status_code}: {msg}", (token,)))
    return r.json()


def github_whoami(token: str | None = None, get=None) -> dict:
    token, get = _require(token), get or httpx.get
    r = _call(get, f"{API}/user", token)
    if r.status_code == 403:      # App installation tokens cannot call /user; /installation/repositories proves the token works
        _ok(_call(get, f"{API}/installation/repositories?per_page=1", token), token)
        return {"kind": "app_installation"}
    d = _ok(r, token)
    return {"kind": "user", "login": d["login"], "type": d["type"]}


def check_identity(token: str | None = None, get=None) -> dict:
    """The token must belong to the harness's own account (HARNESS_GITHUB_LOGIN), never to a person's."""
    expected = (os.environ.get(LOGIN_ENV) or "").strip()
    if not expected:
        raise GitError(f"{LOGIN_ENV} is not set; refusing to act under an unverified GitHub identity")
    who = github_whoami(token, get=get)
    if who.get("kind") != "user" or who.get("login", "").lower() != expected.lower():
        raise GitError(f"the GitHub token belongs to {who.get('login') or who.get('kind')}, not {expected}; refusing")
    return who


def github_create_repo(token: str | None, name: str, org: str | None = None, private: bool = True, post=None, get=None,
                       description: str = "") -> dict:
    token = _require(token)
    check_identity(token, get=get)
    d = _ok(_call(post or httpx.post, f"{API}/orgs/{org}/repos" if org else f"{API}/user/repos", token,
                  json={"name": name, "private": private, "auto_init": False, "description": description}), token)
    return {"full_name": d["full_name"], "html_url": d["html_url"], "clone_url": d["clone_url"], "owner": d["owner"]["login"]}


def github_get_repo(token: str | None, full_name: str, get=None) -> dict | None:
    """The repository, or None only when GitHub says 404. A token without access also answers 404 for a private repo, so the
    caller adopts a repo only after checking owner, privacy and its marker; any other error raises (never read as "absent")."""
    token = _require(token)
    r = _call(get or httpx.get, f"{API}/repos/{full_name}", token)
    if r.status_code == 404:
        return None
    d = _ok(r, token)
    return {"full_name": d["full_name"], "owner": d["owner"]["login"], "private": bool(d.get("private")), "description": d.get("description") or "",
            "html_url": d["html_url"], "clone_url": d["clone_url"]}


def github_list_issues(token: str | None, full_name: str, get=None, max_pages: int = 20) -> list:
    """Every issue (state=all), pages of 100, pull requests dropped. A failing page raises; running past max_pages raises too."""
    token = _require(token)
    out = []
    for page in range(1, max_pages + 1):
        d = _ok(_call(get or httpx.get, f"{API}/repos/{full_name}/issues?state=all&per_page=100&page={page}", token), token)
        out += [{"number": i["number"], "title": i.get("title", ""), "body": i.get("body") or "", "html_url": i["html_url"]}
                for i in d if "pull_request" not in i]
        if len(d) < 100:
            return out
    raise GitError(f"more than {max_pages * 100} issues in {full_name}; refusing to guess")


def redact_all(text: str, env=None) -> str:
    """URL userinfo, the harness token and its base64 form, and every value of SECRET_ENVS, removed."""
    env = os.environ if env is None else env
    secrets = []
    for k in {*SECRET_ENVS, *(n for n in env if SECRET_NAME.search(n))}:        # a second key under its own name counts too
        v = (env.get(k) or "").strip()
        if len(v) >= 4:
            secrets += [v, base64.b64encode(f"x-access-token:{v}".encode()).decode(), base64.b64encode(v.encode()).decode()]
    return _scrub(text, secrets)


def github_create_issue(token: str | None, full_name: str, title: str, body: str, post=None, get=None) -> dict:
    token = _require(token)
    check_identity(token, get=get)
    d = _ok(_call(post or httpx.post, f"{API}/repos/{full_name}/issues", token, json={"title": title, "body": body}), token)
    return {"number": d["number"], "html_url": d["html_url"], "created_by": d["user"]["login"]}


# ---- the checks store: a private repository of the bot account; the builder holds no credential for it ------------

def github_repo_exists(token: str | None, full_name: str, get=None) -> bool:
    token = _require(token)
    r = _call(get or httpx.get, f"{API}/repos/{full_name}", token)
    if r.status_code == 404:
        return False
    _ok(r, token)
    return True


def checks_put(full_name: str, path: str, data: dict, message: str, token: str | None = None, get=None, put=None, skip_equal: bool = False) -> dict:
    """Write one JSON file to the checks repository (create or replace). Identity first, like every write. With skip_equal, a file that
    already holds exactly `data` is left alone (no second commit) and the result says `unchanged`."""
    token = _require(token)
    check_identity(token, get=get)
    url = f"{API}/repos/{full_name}/contents/{path}"
    r = _call(get or httpx.get, url, token)
    cur = _ok(r, token) if r.status_code != 404 else {}
    sha = cur.get("sha")
    if skip_equal and sha:
        try:
            if json.loads(base64.b64decode(cur.get("content", ""))) == data:
                return {"path": path, "commit": None, "blob_sha": sha, "unchanged": True}
        except ValueError:
            pass
    body = {"message": message, "content": base64.b64encode(json.dumps(data, indent=1).encode()).decode()}
    if sha:
        body["sha"] = sha
    d = _ok(_call(put or httpx.put, url, token, json=body), token)
    out = {"path": path, "commit": d["commit"]["sha"]}
    if (d.get("content") or {}).get("sha"):
        out["blob_sha"] = d["content"]["sha"]
    return out


def checks_stat(full_name: str, path: str, token: str | None = None, get=None) -> dict | None:
    """{"blob_sha", "data"} of the stored file, or None when it does not exist (404). Straight into memory."""
    token = _require(token)
    check_identity(token, get=get)
    r = _call(get or httpx.get, f"{API}/repos/{full_name}/contents/{path}", token)
    if r.status_code == 404:
        return None
    d = _ok(r, token)
    return {"blob_sha": d.get("sha"), "data": json.loads(base64.b64decode(d["content"]))}


def checks_get(full_name: str, path: str, token: str | None = None, get=None) -> dict:
    """Read one JSON file from the checks repository straight into memory; nothing is written to disk."""
    token = _require(token)
    check_identity(token, get=get)
    d = _ok(_call(get or httpx.get, f"{API}/repos/{full_name}/contents/{path}", token), token)
    return json.loads(base64.b64decode(d["content"]))
