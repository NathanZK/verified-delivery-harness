"""Read-only check of the harness's GitHub token. Sends only GET requests: it cannot create, modify or delete anything.

Run by the owner, with the token from the keychain (it goes into this process's environment only):
  HARNESS_GITHUB_LOGIN=verified-delivery-bot-dev \
  HARNESS_GITHUB_TOKEN="$(security find-generic-password -a verified-delivery-bot-dev -s vdh-github-bot -w)" \
  .venv/bin/python scripts/check_bot_token.py

1. GET /user: whose token is it. Stops unless the login equals HARNESS_GITHUB_LOGIN.
2. GET /user/repos?per_page=1: the token can read the account's repositories.
For each request it records status, GitHub's structured error (message, errors, documentation_url) and the
X-Accepted-GitHub-Permissions / token-expiration headers. The token is never printed.

What it cannot do: no read-only request proves that the token may CREATE a repository. That stays unverified until
the owner approves a real creation. The output keeps what GitHub's docs state apart from what this run observed.
"""
import json
import sys

import httpx

from harness import gitops

DOCUMENTED = {
    "POST /user/repos": "Listed under repository permission 'Administration' (write), with the 'additional permissions' "
                        "mark, meaning other permission sets may also be accepted; those sets are not shown in the text read. "
                        "https://docs.github.com/en/rest/authentication/permissions-required-for-fine-grained-personal-access-tokens",
    "POST /repos/{owner}/{repo}/issues": "'Issues' (write). Same page.",
    "git push over HTTPS": "Not in GitHub's endpoint table; 'Contents' (write) by convention, not verified here.",
    "X-Accepted-GitHub-Permissions": "'a comma separated list of the permissions that are required to use the endpoint'. "
                                     "https://docs.github.com/en/rest/overview/troubleshooting",
}
HEADERS = ("x-accepted-github-permissions", "github-authentication-token-expiration", "x-github-request-id")


def record(method: str, path: str, r, token: str) -> dict:
    try:
        body = r.json()
    except Exception:
        body = None
    err = {}
    if not 200 <= r.status_code < 300 and isinstance(body, dict):
        err = {k: body.get(k) for k in ("message", "errors", "documentation_url", "status") if k in body}
    return json.loads(gitops._scrub(json.dumps({
        "request": f"{method} {path}", "status": r.status_code, "error": err or None,
        "headers": {h: r.headers.get(h) for h in HEADERS if r.headers.get(h) is not None}}), (token,)))


def main(get=httpx.get) -> int:
    token = gitops.token_from_env()
    if not token:
        print("HARNESS_GITHUB_TOKEN is not set", file=sys.stderr)
        return 2
    out = {"documented": DOCUMENTED, "observed": [], "inferred": []}
    r = gitops._call(get, f"{gitops.API}/user", token)
    out["observed"].append(record("GET", "/user", r, token))
    login = expected = None
    if r.status_code == 200:
        login = r.json().get("login")
        expected = (gitops.os.environ.get(gitops.LOGIN_ENV) or "").strip()
    out["identity"] = {"login": login, "expected": expected or None, "matches": bool(login and expected and login.lower() == expected.lower())}
    if out["identity"]["matches"]:
        r2 = gitops._call(get, f"{gitops.API}/user/repos?per_page=1", token)
        out["observed"].append(record("GET", "/user/repos?per_page=1", r2, token))
        out["inferred"].append("The token authenticates as the expected bot account." +
                               (" It can list the account's repositories." if r2.status_code == 200 else ""))
    out["inferred"].append("Repository creation permission: NOT determined. A read-only request cannot show it; it is "
                           "settled only by the first owner-approved creation.")
    print(json.dumps(out, indent=2))
    return 0 if out["identity"]["matches"] else 1


if __name__ == "__main__":
    sys.exit(main())
