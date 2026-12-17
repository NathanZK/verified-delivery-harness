"""One owner-approved live probe: can the bot token create a private repo? Not harness code.

Token: read from the macOS keychain inside this process (account/service names only on the command line), never printed.
Remote calls: GET /user, POST /user/repos (one private repo), GET /repos/{owner}/{name}. Nothing else.
"""
import base64
import datetime
import json
import subprocess
import sys

import httpx

EXPECTED = "verified-delivery-bot-dev"
API = "https://api.github.com"
OUT = sys.argv[1]


def main():
    p = subprocess.run(["security", "find-generic-password", "-a", EXPECTED, "-s", "vdh-github-bot", "-w"],
                       capture_output=True, text=True)
    token = p.stdout.strip()
    if p.returncode or not token:
        print(json.dumps({"stopped": "could not read the keychain entry", "security_exit": p.returncode}))
        return 2
    secrets = (token, base64.b64encode(f"x-access-token:{token}".encode()).decode())

    def scrub(o):
        s = json.dumps(o, default=str)
        for x in secrets:
            s = s.replace(x, "[redacted]")
        return json.loads(s)

    h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    keep = ("x-accepted-github-permissions", "github-authentication-token-expiration", "x-github-request-id")

    def rec(method, path, r, fields=()):
        try:
            body = r.json()
        except Exception:
            body = None
        d = {"request": f"{method} {path}", "status": r.status_code,
             "headers": {k: r.headers[k] for k in keep if k in r.headers}}
        if isinstance(body, dict):
            if 200 <= r.status_code < 300:
                d["fields"] = {k: body.get(k) for k in fields}
            else:
                d["error"] = {k: body.get(k) for k in ("message", "errors", "documentation_url", "status") if k in body}
        return d

    ev = {"at": datetime.datetime.now(datetime.timezone.utc).isoformat(), "expected_login": EXPECTED, "steps": []}
    try:
        with httpx.Client(headers=h, timeout=30, follow_redirects=False) as c:
            r = c.get(f"{API}/user")
            ev["steps"].append(rec("GET", "/user", r, ("login", "type", "id")))
            login = r.json().get("login") if r.status_code == 200 else None
            ev["identity_ok"] = login == EXPECTED                       # exact match, as instructed
            if not ev["identity_ok"]:
                ev["stopped"] = f"identity check failed (login={login!r}); nothing created"
                return 1
            name = "vdh-permission-probe-" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d-%H%M%S")
            r = c.post(f"{API}/user/repos", json={"name": name, "private": True, "auto_init": False,
                                                  "description": "Disposable permission probe for the verified-delivery harness"})
            ev["steps"].append(rec("POST", "/user/repos", r, ("full_name", "private", "html_url", "created_at")))
            ev["created"] = r.status_code == 201
            if not ev["created"]:
                return 1
            d = r.json()
            ev["repo"] = {"owner": d["owner"]["login"], "name": d["name"], "full_name": d["full_name"], "private": d["private"]}
            r = c.get(f"{API}/repos/{d['full_name']}")
            ev["steps"].append(rec("GET", f"/repos/{d['full_name']}", r, ("full_name", "private", "permissions", "visibility")))
            ev["owned_by_bot"] = ev["repo"]["owner"] == EXPECTED and r.status_code == 200 and r.json()["owner"]["login"] == EXPECTED
            ev["token_can_access"] = r.status_code == 200
            return 0
    except httpx.HTTPError as e:
        ev["error"] = f"{type(e).__name__}: {e}"
        return 1
    finally:
        ev = scrub(ev)
        with open(OUT, "w") as fh:
            json.dump(ev, fh, indent=2)
        print(json.dumps(ev, indent=2))


if __name__ == "__main__":
    sys.exit(main())
