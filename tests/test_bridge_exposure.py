import json
import subprocess

import pytest

from harness import bridge_exposure as bx

OK_INV = {"builders_ended_before_checks_created": True, "orchestrator_A_idle_before_checks_created": True, "no_checks_content_before_freeze": True}
SECRET = "ghp_SUPERSECRETVALUE123456"


def fake_runner(gh_text="", helper="", gh_fail=False):
    def run(argv, **kw):
        if argv[0] == "gh":
            if gh_fail:
                raise OSError("boom")
            return subprocess.CompletedProcess(argv, 0, gh_text, "")
        return subprocess.CompletedProcess(argv, 0, helper, "")
    return run


GH = "github.com\n  ✓ Logged in to github.com account NathanZK (keyring)\n  - Token: gho_****\n  - Token scopes: 'gist', 'read:org', 'repo', 'workflow'\n"


def test_scan_records_names_modes_and_accounts_but_never_a_secret_value(tmp_path, capsys):
    env_file = tmp_path / ".env"
    env_file.write_text(f"SIMHOURS_RELAY_KEY=x\nHARNESS_GITHUB_TOKEN={SECRET}\n")
    rc = tmp_path / ".zshrc"
    rc.write_text("export PATH=/bin\n")
    res = bx.exposure_scan(env={"HARNESS_GITHUB_TOKEN": SECRET, "OTHER": "y"}, files=[str(env_file), str(rc), str(tmp_path / "missing")], runner=fake_runner(GH, "osxkeychain\n"))
    blob = json.dumps(res)
    assert SECRET not in blob and "SUPERSECRET" not in blob and "gho_" not in blob
    assert res["env_token_names"] == ["HARNESS_GITHUB_TOKEN"]
    f = {x["path"].rsplit("/", 1)[-1]: x for x in res["files"]}
    assert f[".env"]["token_name_lines"] == 1 and f[".zshrc"]["token_name_lines"] == 0 and f["missing"]["exists"] is False
    assert res["gh_accounts"] == [{"account": "NathanZK", "scopes": ["gist", "read:org", "repo", "workflow"]}] and res["git_credential_helpers"] == ["osxkeychain"]
    assert res["scanner_ok"] is True and capsys.readouterr().out == ""


def test_unreadable_inputs_and_a_failing_gh_fail_closed(tmp_path):
    p = tmp_path / ".env"
    p.write_text("x")
    p.chmod(0)
    try:
        res = bx.exposure_scan(env={}, files=[str(p)], runner=fake_runner(gh_fail=False))
        assert res["scanner_ok"] is False and res["unreadable"] == [str(p)]
    finally:
        p.chmod(0o600)
    assert bx.exposure_scan(env={}, files=[], runner=fake_runner(gh_fail=True))["scanner_ok"] is False


def test_gh_not_installed_is_not_an_exposure():
    def missing(argv, **kw):
        if argv[0] == "gh":
            raise FileNotFoundError
        return subprocess.CompletedProcess(argv, 0, "", "")
    res = bx.exposure_scan(env={}, files=[], runner=missing)
    assert res["gh_accounts"] == [] and res["scanner_ok"] is True


def clean(**over):
    c = {"env_token_names": [], "files": [{"path": "/x/.env", "exists": True, "token_name_lines": 0}], "gh_accounts": [{"account": "NathanZK", "scopes": ["repo"]}],
         "git_credential_helpers": [], "attested": False, "scanner_ok": True}
    c.update(over)
    return c


def test_verdict_is_bounded_without_the_attestation_and_lists_the_open_channels():
    v = bx.verdict(OK_INV, True, clean())
    assert v["confidentiality"] == "bounded"
    assert any("personal GitHub login" in c for c in v["open_channels"]) and any("same-user processes" in c for c in v["open_channels"])
    assert "NOT closed" in v["claim"] and "time ordering, not operating-system isolation" in v["claim"]


def test_established_needs_every_condition_and_still_lists_what_no_software_closes():
    v = bx.verdict(OK_INV, True, clean(attested=True))
    assert v["confidentiality"] == "established"
    assert any("same-user processes" in c for c in v["open_channels"]) and any("examiner-phase orchestrator" in c for c in v["open_channels"])
    assert "NOT closed" not in v["claim"]
    assert bx.verdict(OK_INV, True, clean(), encryption=True)["confidentiality"] == "established"


@pytest.mark.parametrize("mut", [dict(env_token_names=["HARNESS_GITHUB_TOKEN"]), dict(files=[{"path": "/x/.zshrc", "token_name_lines": 2}]), dict(scanner_ok=False)])
def test_any_exposure_or_scan_failure_keeps_it_bounded_even_when_attested(mut):
    assert bx.verdict(OK_INV, True, clean(attested=True, **mut))["confidentiality"] == "bounded"


def test_a_broken_invariant_or_dirty_scrub_is_never_established():
    assert bx.verdict({**OK_INV, "builders_ended_before_checks_created": False}, True, clean(attested=True))["confidentiality"] == "bounded"
    assert bx.verdict(OK_INV, False, clean(attested=True))["confidentiality"] == "bounded"


def test_claim_text_never_says_isolated_or_prevented_about_the_credentials_channel():
    for v in (bx.verdict(OK_INV, True, clean()), bx.verdict(OK_INV, True, clean(attested=True))):
        text = (v["claim"] + " ".join(v["open_channels"])).lower()
        assert "isolated" not in text.replace("not operating-system isolation", "") and "prevented" not in text


def test_a_token_file_variable_counts_as_a_token_in_reach():
    from harness.bridge_exposure import exposure_scan, verdict
    creds = exposure_scan(env={"HARNESS_GITHUB_TOKEN_FILE": "/x", "HARNESS_ATTEST_CHECKS_REPO_PRIVATE_TO_BOT": "1"}, files=[], runner=lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    assert verdict({}, True, creds)["confidentiality"] == "bounded"
