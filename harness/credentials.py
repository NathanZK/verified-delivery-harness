"""The harness's credential boundary, in one place.

What the harness holds: a GitHub token for its own account (HARNESS_GITHUB_TOKEN, or a file named by HARNESS_GITHUB_TOKEN_FILE), the Sim Hours relay
key and signing secret, and (only with DISCOVERY_MODEL_SOURCE=api set explicitly) a model key for discovery's own calls. The default source is `agent`: discovery
holds no model key and runs through the coding agent's own login with no tools (harness/agent_model.py). GEMINI_API_KEY alone does not select the API source,
and there is no automatic fallback between sources. Coding agents and the examiner are NOT given any of them:

- an agent is started with `agent_env()`: the harness's environment minus every name in SECRET_ENVS, anything named like a secret, and the
  harness's own configuration (HARNESS_*, SIMHOURS_*). The ClaudeCode adapter goes further and passes an allowlist.
- every GitHub operation (create repository, issue, push, checks store) runs in the harness process (harness/gitops.py), never in an agent. The
  token reaches `git` only through that one process's environment, scoped to github.com (see gitops.py).
- a token file must be a regular file owned by the current user with no group or other permission bits; anything looser is refused, so a
  `0644` secret file cannot be used by mistake. `check_env_file` refuses to start with a world/group-readable `.env` that names a harness secret.

Limit, stated plainly: all of this is same-user hygiene, not isolation. A coding agent runs as the harness's own user (README, "Isolation"), so it can
read any file that user can read, including a `0600` token file, `~/.config/gh`, `.git-credentials` or the harness's process memory. The only boundary
that stops that is an operating-system one (the Linux image runs builders as a separate user); on a Mac development machine there is none.
"""
from __future__ import annotations

import os
import re
import stat

TOKEN_ENV, TOKEN_FILE_ENV = "HARNESS_GITHUB_TOKEN", "HARNESS_GITHUB_TOKEN_FILE"
SECRET_ENVS = {TOKEN_ENV, TOKEN_FILE_ENV, "SIMHOURS_MODEL_API_KEY", "BUILD_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "SIMHOURS_RELAY_KEY",
               "HARNESS_SIGNING_SECRET", "GITHUB_TOKEN", "GH_TOKEN"}
SECRET_NAME = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE_KEY|API_KEY|ACCESS_KEY|SESSION_KEY)", re.I)
HARNESS_PREFIXES = ("HARNESS_", "SIMHOURS_", "GITHUB_", "GH_", "AWS_", "BRIDGE_")


class CredentialError(Exception):
    pass


def is_secret_name(name: str) -> bool:
    return name in SECRET_ENVS or bool(SECRET_NAME.search(name)) or name.startswith(HARNESS_PREFIXES)


def agent_env(base=None, keep=()) -> dict:
    """`base` (default: this process's environment) without any harness secret or harness configuration. `keep` names variables the adapter
    must pass for the agent's OWN access (for example its login), and only those survive even when they look like secrets."""
    base = os.environ if base is None else base
    return {k: v for k, v in base.items() if k in keep or not is_secret_name(k)}


def read_secret_file(path: str) -> str:
    """The text of a secret file, only if it is a regular, non-linked file of the current user with no group/other permission."""
    try:
        st = os.lstat(path)
    except OSError:
        raise CredentialError(f"secret file {path!r} cannot be read") from None
    if not stat.S_ISREG(st.st_mode):
        raise CredentialError(f"secret file {path!r} is not a regular file")
    if st.st_uid != os.getuid():
        raise CredentialError(f"secret file {path!r} is not owned by the current user")
    if st.st_mode & 0o077:
        raise CredentialError(f"secret file {path!r} has mode {oct(st.st_mode & 0o777)}; chmod 600 it (it is readable by other users)")
    with open(path, encoding="utf-8") as fh:
        return fh.read().strip()


def github_token(env=None) -> str | None:
    """HARNESS_GITHUB_TOKEN, else the strict file named by HARNESS_GITHUB_TOKEN_FILE. No other source (no GITHUB_TOKEN, GH_TOKEN, gh, helper)."""
    env = os.environ if env is None else env
    t = (env.get(TOKEN_ENV) or "").strip()
    if t:
        return t
    path = (env.get(TOKEN_FILE_ENV) or "").strip()
    return (read_secret_file(path) or None) if path else None


def check_env_file(path: str) -> str | None:
    """A problem description when `path` exists, names a harness secret and is readable beyond its owner; else None. Reads names, never prints values."""
    try:
        st = os.stat(path)
        with open(path, errors="replace") as fh:
            names = {ln.split("=", 1)[0].strip().removeprefix("export ").strip() for ln in fh if "=" in ln and not ln.lstrip().startswith("#")}
    except OSError:
        return None
    if names & SECRET_ENVS and st.st_mode & 0o077:
        return f"{path} names a harness secret and has mode {oct(st.st_mode & 0o777)}; run: chmod 600 {path}"
    return None
