"""Credential exposure scan and the confidentiality verdict.

The scan is READ-ONLY and prints or stores NO secret value: it records token variable NAMES found in the environment and in files a session could read,
the accounts and scopes `gh` itself reports (masked by `gh`), the git credential helper names, and file modes. Anything it cannot read is recorded as
unreadable and makes the verdict `bounded` (fail closed).

The verdict never overstates. `established` needs: the ordering invariants true, a clean scrub, a clean scan (no token name in any readable file or the
environment), AND the owner's attestation that the personal GitHub account has no access to the checks repository (or encryption at rest). Even then
the open channels that no software control closes (same-user processes and the host user, the examiner-phase orchestrator by design) are listed, and
the claim text says "no builder-side actor ... while examiner content existed", never "isolated". The harness does not write `established` on its own authority.
"""
from __future__ import annotations

import os
import re
import subprocess

TOKEN_NAMES = ("HARNESS_GITHUB_TOKEN", "HARNESS_GITHUB_TOKEN_FILE", "GITHUB_TOKEN", "GH_TOKEN")      # the FILE variable puts the token where any same-user session can read it
ATTEST_ENV = "HARNESS_ATTEST_CHECKS_REPO_PRIVATE_TO_BOT"


def _scan_file(path: str) -> dict:
    out = {"path": path, "exists": os.path.exists(path)}
    if not out["exists"]:
        return out
    try:
        out["mode"] = oct(os.stat(path).st_mode & 0o777)
        n = 0
        with open(path, errors="replace") as fh:
            for line in fh:
                n += 1 if any(t in line for t in TOKEN_NAMES) else 0
        out["token_name_lines"] = n
    except OSError:
        out["unreadable"] = True
    return out


def exposure_scan(env=None, files=None, runner=subprocess.run, repo_root: str | None = None) -> dict:
    env = os.environ if env is None else env
    home = os.path.expanduser("~")
    if files is None:
        files = [os.path.join(repo_root, ".env")] if repo_root else []
        files += [os.path.join(os.getcwd(), ".env")] + [os.path.join(home, f) for f in (".zshrc", ".zprofile", ".bash_profile", ".bashrc", ".profile", ".netrc", ".git-credentials", ".config/gh/hosts.yml")]
    scanned = [_scan_file(p) for p in files]
    res = {"env_token_names": sorted(t for t in TOKEN_NAMES if env.get(t)), "files": scanned, "gh_accounts": [], "git_credential_helpers": [],
           "attested": env.get(ATTEST_ENV) == "1", "scanner_ok": True, "unreadable": [f["path"] for f in scanned if f.get("unreadable")]}
    try:
        r = runner(["gh", "auth", "status"], capture_output=True, text=True, timeout=30)
        text = (r.stdout or "") + (r.stderr or "")
        accounts = re.findall(r"Logged in to \S+ account (\S+)", text)
        scopes = re.findall(r"Token scopes: (.+)", text)
        res["gh_accounts"] = [{"account": a, "scopes": sorted(set(re.findall(r"[A-Za-z:_-]+", scopes[i])) ) if i < len(scopes) else []} for i, a in enumerate(accounts)]
    except FileNotFoundError:
        res["gh_accounts"] = []                                   # gh is not installed: nothing to expose through it
    except Exception:
        res["scanner_ok"] = False
    try:
        r = runner(["git", "config", "--global", "--get-all", "credential.helper"], capture_output=True, text=True, timeout=30)
        res["git_credential_helpers"] = [x for x in (r.stdout or "").split() if x]
    except Exception:
        res["scanner_ok"] = False
    if res["unreadable"]:
        res["scanner_ok"] = False
    return res


def verdict(invariants: dict, scrub_ok: bool, creds: dict, encryption: bool = False, extra_open=()) -> dict:
    open_channels = list(extra_open)
    broken = [k for k, v in invariants.items() if not v]
    if broken or not scrub_ok:
        open_channels.append("ordering or scrub evidence incomplete: " + ", ".join(broken or ["scrub"]))
    token_in_reach = bool(creds.get("env_token_names")) or any((f.get("token_name_lines") or 0) > 0 for f in creds.get("files", []))
    if token_in_reach:
        open_channels.append("a GitHub token variable is named in the environment or a file any session can read")
    if any("repo" in a.get("scopes", []) for a in creds.get("gh_accounts", [])) and not (creds.get("attested") or encryption):
        open_channels.append("a personal GitHub login with repo scope is usable by any session; its access to the checks repository is unattested")
    helpers = [h for h in creds.get("git_credential_helpers", []) if h in ("store", "cache") or "store" in h]
    if helpers:
        open_channels.append("a git credential helper that stores credentials in plain files is configured")
    if not creds.get("scanner_ok", False):
        open_channels.append("the exposure scan could not read everything; failing closed")
    established = not open_channels and (creds.get("attested") or encryption)
    always = ["same-user processes and the host user (no operating-system boundary exists)", "the examiner-phase orchestrator can read examiner content by design",
              "the examiner's app record (model-written summaries of its session) and the examiner-phase orchestrator's transcript persist after the run and can be searched by any later session",
              "the app invites every session to leave notes in a shared notes folder (side-session-notes) that outlives the run; the scrub sweeps and cleans it, but it is outside the harness's control",
              "a process that outlived a builder could alter the examiner's file before it is read (detected only by tying checks.json to the examiner's own Write)"]
    claim = ("No builder agent, builder-side session or builder-side orchestrator was running while examiner content existed, as verified and recorded by the harness "
             "(frozen tree, quiescence, orchestrator handover, scrub). This is a time ordering, not operating-system isolation.")
    if not established:
        claim += " The credentials channel to the stored checks is NOT closed: " + "; ".join(open_channels or ["owner attestation or encryption at rest is missing"]) + "."
    return {"confidentiality": "established" if established else "bounded", "open_channels": open_channels + always, "claim": claim}
