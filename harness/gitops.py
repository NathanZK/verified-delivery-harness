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
from urllib.parse import urlsplit

import httpx

API = "https://api.github.com"
TOKEN_ENV, LOGIN_ENV = "HARNESS_GITHUB_TOKEN", "HARNESS_GITHUB_LOGIN"
TOKEN_ORIGINS = {"https://github.com"}      # where git may send the token
SECRET_ENVS = {TOKEN_ENV, "SIMHOURS_MODEL_API_KEY", "BUILD_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "SIMHOURS_RELAY_KEY",
               "HARNESS_SIGNING_SECRET", "GITHUB_TOKEN", "GH_TOKEN"}


class GitError(Exception):
    pass


def redact(url: str) -> str:
    """Drop user:password@ or token@ from every URL in the text."""
    return re.sub(r"(://)[^/@\s]*@", r"\1", url)


def token_from_env(env=None) -> str | None:
    """The harness's GitHub token, from HARNESS_GITHUB_TOKEN only. Deliberately no other source."""
    t = ((os.environ if env is None else env).get(TOKEN_ENV) or "").strip()
    return t or None


def _require(token: str | None) -> str:
    t = token or token_from_env()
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
           if k not in SECRET_ENVS and not k.startswith(("GIT_TRACE", "GIT_CURL", "GIT_CONFIG", "GIT_ASKPASS", "SSH_ASKPASS"))}
    env.update({"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",                         # fail instead of asking
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}, **(extra_env or {}))  # no ~/.gitconfig, no /etc/gitconfig
    try:
        p = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise GitError(_scrub(f"git {' '.join(args)} timed out", secrets)) from None
    if p.returncode:
        # git echoes the remote URL in stderr, so scrub both the argv and the output
        raise GitError(_scrub(f"git {' '.join(args)} failed: {p.stderr.strip()}", secrets))
    return p.stdout.strip()


def _head(repo_dir: str) -> str | None:
    try:
        return _git(["rev-parse", "--verify", "HEAD"], repo_dir)
    except GitError:
        return None


def commit_all(repo_dir: str, message: str, author_name: str, author_email: str) -> str:
    if not os.path.isdir(os.path.join(repo_dir, ".git")):
        _git(["init", "-b", "main"], repo_dir)
    _git(["add", "-A"], repo_dir)
    head = _head(repo_dir)
    if head and not _git(["status", "--porcelain"], repo_dir):
        return head
    ident = ["-c", f"user.name={author_name}", "-c", f"user.email={author_email}"]     # per command, never global config
    _git([*ident, "commit", "-m", message, *([] if head else ["--allow-empty"])], repo_dir)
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


def github_create_repo(token: str | None, name: str, org: str | None = None, private: bool = True, post=None, get=None) -> dict:
    token = _require(token)
    check_identity(token, get=get)
    d = _ok(_call(post or httpx.post, f"{API}/orgs/{org}/repos" if org else f"{API}/user/repos", token,
                  json={"name": name, "private": private, "auto_init": False}), token)
    return {"full_name": d["full_name"], "html_url": d["html_url"], "clone_url": d["clone_url"], "owner": d["owner"]["login"]}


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


def checks_put(full_name: str, path: str, data: dict, message: str, token: str | None = None, get=None, put=None) -> dict:
    """Write one JSON file to the checks repository (create or replace). Identity first, like every write."""
    token = _require(token)
    check_identity(token, get=get)
    url = f"{API}/repos/{full_name}/contents/{path}"
    r = _call(get or httpx.get, url, token)
    sha = _ok(r, token).get("sha") if r.status_code != 404 else None
    body = {"message": message, "content": base64.b64encode(json.dumps(data, indent=1).encode()).decode()}
    if sha:
        body["sha"] = sha
    d = _ok(_call(put or httpx.put, url, token, json=body), token)
    return {"path": path, "commit": d["commit"]["sha"]}


def checks_get(full_name: str, path: str, token: str | None = None, get=None) -> dict:
    """Read one JSON file from the checks repository straight into memory; nothing is written to disk."""
    token = _require(token)
    check_identity(token, get=get)
    d = _ok(_call(get or httpx.get, f"{API}/repos/{full_name}/contents/{path}", token), token)
    return json.loads(base64.b64decode(d["content"]))
