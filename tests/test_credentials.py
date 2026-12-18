"""The credential boundary: coding agents and the examiner never receive the harness's credentials through any supported interface.
Values here are synthetic sentinels; no real secret is read."""
import json
import os

import pytest

from harness import agent as agentmod
from harness import gitops
from harness.credentials import CredentialError, agent_env, check_env_file, github_token, is_secret_name, read_secret_file
from tests.pipeline_support import Rig
from tests.test_agent_check import cc
from tests.test_bridge_agent import Rig as BridgeRig

SENTINELS = {"HARNESS_GITHUB_TOKEN": "ghp_SENTINEL_harness_token", "GITHUB_TOKEN": "ghp_SENTINEL_github", "GH_TOKEN": "ghp_SENTINEL_gh",
             "SIMHOURS_RELAY_KEY": "swrelay.v1.SENTINEL", "HARNESS_SIGNING_SECRET": "whsec_SENTINEL", "GEMINI_API_KEY": "SENTINEL_gemini",
             "SIMHOURS_MODEL_API_KEY": "SENTINEL_model", "MY_SERVICE_TOKEN": "SENTINEL_other", "AWS_SECRET_ACCESS_KEY": "SENTINEL_aws",
             "HARNESS_GITHUB_TOKEN_FILE": "/SENTINEL/path"}


@pytest.fixture
def secrets_in_env(monkeypatch):
    for k, v in SENTINELS.items():
        monkeypatch.setenv(k, v)
    return list(SENTINELS.values())


def leaks(blob, values):
    return [v for v in values if v in blob]


def test_agent_env_drops_secrets_and_harness_configuration_and_keeps_the_ordinary_environment(secrets_in_env):
    env = agent_env()
    assert not leaks(json.dumps(env), secrets_in_env) and not [k for k in env if k in SENTINELS]
    assert "PATH" in env and "HOME" in env
    assert agent_env({"A_TOKEN": "x", "PLAIN": "y", "ANTHROPIC_API_KEY": "own"}, keep=("ANTHROPIC_API_KEY",)) == {"PLAIN": "y", "ANTHROPIC_API_KEY": "own"}
    assert all(is_secret_name(n) for n in ("HARNESS_ROUTES", "SIMHOURS_WORKDIR", "x_password", "STRIPE_SECRET_KEY"))


def test_the_claude_code_child_gets_no_harness_credential(tmp_path, secrets_in_env):
    a, s = cc()
    a.run("hi", str(tmp_path))
    call = s.calls[0]
    assert not leaks(json.dumps(call["env"]) + " ".join(call["argv"]), secrets_in_env)


def test_the_antigravity_child_gets_no_harness_credential(tmp_path, secrets_in_env):
    home = tmp_path / "agy"; (home / "daemon").mkdir(parents=True)
    (home / "daemon" / "hub_1.json").write_text(json.dumps({"httpPort": 1, "csrfToken": "daemon-csrf"}))
    e = agentmod.env(str(home))
    assert not leaks(json.dumps(e), secrets_in_env) and e["ANTIGRAVITY_CSRF_TOKEN"] == "daemon-csrf"      # the agent's own daemon token is its own access


def test_the_desktop_bridge_writes_no_harness_credential_into_anything_a_session_can_read(tmp_path, secrets_in_env):
    def behaviour(order, sid):
        r.app.finish(sid, text="done", marker_dir=order["cwd"])
    r = BridgeRig(tmp_path, behaviour=behaviour)
    r.run(prompt="build it")
    seen = ""
    for root in (str(tmp_path / "spool"), r.app.projects, r.app.sessions):
        for dp, _, fs in os.walk(root):
            seen += "".join(open(os.path.join(dp, f), errors="ignore").read() for f in fs)
    assert not leaks(seen, secrets_in_env)


def test_a_full_pipeline_run_puts_no_harness_credential_in_any_prompt_workspace_ledger_issue_or_evidence(tmp_path, monkeypatch, secrets_in_env):
    rig = Rig(tmp_path, monkeypatch)
    monkeypatch.setenv("HARNESS_GITHUB_LOGIN", "vdh-bot")
    out = rig.run()
    assert out["state"] == "released", out
    hay = [p for a in (rig.analyst, rig.planner, rig.builder, rig.checker) for p in a.prompts]
    hay += [json.dumps(i) for v in rig.gh.issues.values() for i in v] + [json.dumps(out)]
    for base in (rig.cfg.ledger_dir, rig.cfg.evidence_dir, str(tmp_path / "work")):
        for dp, _, fs in os.walk(base):
            hay += [open(os.path.join(dp, f), errors="ignore").read() for f in fs if ".git" not in dp.split(os.sep)]
    assert not leaks("\n".join(hay), secrets_in_env)


def test_a_token_file_must_be_private_regular_and_unlinked(tmp_path):
    f = tmp_path / "tok"
    f.write_text("ghp_SENTINEL_file\n")
    os.chmod(f, 0o644)
    with pytest.raises(CredentialError, match="chmod 600"):
        read_secret_file(str(f))
    os.chmod(f, 0o640)
    with pytest.raises(CredentialError):
        read_secret_file(str(f))
    os.chmod(f, 0o600)
    assert read_secret_file(str(f)) == "ghp_SENTINEL_file"
    link = tmp_path / "link"; link.symlink_to(f)
    with pytest.raises(CredentialError, match="regular"):
        read_secret_file(str(link))
    with pytest.raises(CredentialError):
        read_secret_file(str(tmp_path / "missing"))


def test_the_token_comes_from_the_env_or_a_strict_file_and_nowhere_else(tmp_path, monkeypatch):
    f = tmp_path / "tok"; f.write_text("ghp_SENTINEL_file"); os.chmod(f, 0o600)
    assert github_token({"HARNESS_GITHUB_TOKEN": " t1 ", "HARNESS_GITHUB_TOKEN_FILE": str(f)}) == "t1"
    assert github_token({"HARNESS_GITHUB_TOKEN_FILE": str(f)}) == "ghp_SENTINEL_file"
    assert github_token({"GITHUB_TOKEN": "x", "GH_TOKEN": "y"}) is None                 # no fallback to another variable
    os.chmod(f, 0o644)
    monkeypatch.delenv("HARNESS_GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("HARNESS_GITHUB_TOKEN_FILE", str(f))
    with pytest.raises(gitops.GitError, match="chmod 600"):                              # a loose file is a refusal, not a silent read
        gitops.github_whoami()


def test_a_loose_env_file_that_names_a_secret_is_a_startup_problem(tmp_path):
    f = tmp_path / ".env"
    f.write_text("TRANSPORT=relay\nexport HARNESS_GITHUB_TOKEN=ghp_SENTINEL_env\n")
    os.chmod(f, 0o644)
    problem = check_env_file(str(f))
    assert problem and "chmod 600" in problem and "SENTINEL" not in problem          # names the file and mode, never a value
    os.chmod(f, 0o600)
    assert check_env_file(str(f)) is None
    g = tmp_path / "other.env"; g.write_text("TRANSPORT=relay\n# HARNESS_GITHUB_TOKEN=commented\n"); os.chmod(g, 0o644)
    assert check_env_file(str(g)) is None and check_env_file(str(tmp_path / "none")) is None


def test_an_openrouter_key_is_a_harness_secret_everywhere_secret_envs_is_used(tmp_path, monkeypatch):
    from harness import gitops
    f = tmp_path / ".env"; f.write_text("OPENROUTER_API_KEY=sk-or-SENTINEL\n"); os.chmod(f, 0o644)
    assert "chmod 600" in check_env_file(str(f))                                         # a loose file holding only this key still refuses to start
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-SENTINEL-value")
    assert "sk-or-SENTINEL-value" not in gitops.redact_all("push failed: sk-or-SENTINEL-value")   # never echoed from a git error


def test_any_secret_named_variable_is_kept_from_git_and_out_of_git_errors(monkeypatch, tmp_path):
    from harness import gitops
    monkeypatch.setenv("OPENROUTER_API_KEY_2", "sk-or-SECOND-sentinel")              # a second key under a name not in SECRET_ENVS
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-FIRST-sentinel")
    seen = gitops._git(["-c", "alias.e=!env", "e"], cwd=str(tmp_path))               # what an actual git child process gets
    assert "SENTINEL" not in seen.upper()
    with pytest.raises(gitops.GitError) as e:
        gitops._git(["rev-parse", "--verify", "sk-or-SECOND-sentinel"], cwd=str(tmp_path))
    assert "sentinel" not in str(e.value)                                              # redacted where it is raised, not only by careful callers
    assert "sentinel" not in gitops.redact_all("x sk-or-SECOND-sentinel sk-or-FIRST-sentinel")
