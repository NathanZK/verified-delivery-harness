"""Claude Code (the `claude` CLI) as a coding agent, driven non-interactively: `claude -p --output-format json`.

The agent brings its own access: the harness adds no model key and no credential; the child's environment is this process's environment
minus the harness's own secrets (gitops.SECRET_ENVS). Whether a key (ANTHROPIC_API_KEY) is present in that environment is recorded, because
it decides whether use is billed to a key or to the logged-in plan.

The model that actually ran is read from the CLI's own result (`modelUsage`, keyed by model id), never from the request. When the result carries
no such field, `identity_source` is "none" and the router refuses the route for any enforced role. `--fallback-model` is never passed: an
unavailable model must fail, not run on another.

The agent works with `workdir` as its working directory. `tools` is the set of built-in tools that are AVAILABLE (`--tools`) and pre-approved
(`--allowed-tools`); by default file-editing tools only, so no Bash tool exists for the agent. What this enforces is tool availability in the CLI.
Before each spawn, `<workdir>/.claude` and `<workdir>/.mcp.json` are removed (project settings and hooks would otherwise run commands outside `--tools`).
It does not isolate: the agent runs as the harness's user and its file tools can read any file that user can read (see README, "Isolation").
Model-selection effort is passed through as `--effort` (low, medium, high, xhigh, max).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time

from harness.agentbase import AgentError, refuse_costly, spawn
from harness.credentials import agent_env

NAME = "claude-code"
DEFAULT_TOOLS = "Read Edit Write Glob Grep"
BINARY_GLOB = os.path.expanduser("~/Library/Application Support/Claude/claude-code")
# The child gets an ALLOWLIST environment: what a command-line tool needs to run, and the agent's own access (its login lives in the user's home and
# keychain; an ANTHROPIC_* variable the owner exported for it passes through). Nothing else reaches it: not the harness's secrets, not another service's key,
# not the orchestrating session's identity (CLAUDE_CODE_*), not cloud credentials.
ENV_ALLOW = ("PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TERM", "TMPDIR", "TZ", "CLAUDE_BIN", "CLAUDE_CONFIG_DIR", "XDG_CONFIG_HOME", "XDG_CACHE_HOME")
ENV_ALLOW_PREFIXES = ("LC_", "ANTHROPIC_")


def find_binary() -> str:
    """CLAUDE_BIN, `claude` on PATH, or the newest binary the desktop app downloaded."""
    if os.environ.get("CLAUDE_BIN"):
        return os.environ["CLAUDE_BIN"]
    found = shutil.which("claude")
    if found:
        return found
    cands = []
    if os.path.isdir(BINARY_GLOB):
        for v in sorted(os.listdir(BINARY_GLOB), reverse=True):
            for root, _dirs, files in os.walk(os.path.join(BINARY_GLOB, v)):
                if "claude" in files and root.endswith("MacOS"):
                    cands.append(os.path.join(root, "claude"))
    if cands:
        return cands[0]
    raise AgentError("the `claude` CLI was not found (set CLAUDE_BIN or put it on PATH)")


def parse_result(out: str) -> dict:
    """The one JSON object `--output-format json` prints (a list of events is also accepted: the last `result` event)."""
    try:
        d = json.loads(out)
    except ValueError:
        raise AgentError("claude printed no JSON result") from None
    if isinstance(d, list):
        d = next((e for e in reversed(d) if isinstance(e, dict) and e.get("type") == "result"), None)
    if not isinstance(d, dict):
        raise AgentError("claude printed no result object")
    return d


def _tokens(d: dict):
    """{input, output} from the result's own usage figures (top-level `usage`, else the sum over `modelUsage`); None when it reports none (never estimated)."""
    u = d.get("usage") if isinstance(d.get("usage"), dict) else {}
    i, o = u.get("input_tokens"), u.get("output_tokens")
    if isinstance(i, int) and isinstance(o, int) and (i or o):
        return {"input": i, "output": o}
    mu = d.get("modelUsage") if isinstance(d.get("modelUsage"), dict) else {}
    ti = sum(int(v.get("inputTokens") or 0) for v in mu.values() if isinstance(v, dict))
    to = sum(int(v.get("outputTokens") or 0) for v in mu.values() if isinstance(v, dict))
    return {"input": ti, "output": to} if (ti or to) else None


def clean_project_config(workdir: str) -> list[str]:
    """Remove the project config the CLI would load from `workdir` (hooks, MCP servers): a builder could have written it on an earlier run. Refuses a symlinked `.claude`."""
    removed = []
    for name in (".claude", ".mcp.json"):
        path = os.path.join(workdir, name)
        try:
            if os.path.islink(path) and name == ".claude":
                raise AgentError(f"{path} is a symlink; refusing to follow it")
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            elif os.path.lexists(path):
                os.remove(path)
            else:
                continue
        except OSError as e:
            raise AgentError(f"could not remove {path}: {type(e).__name__}") from None
        removed.append(name)
    return removed


class ClaudeCode:
    name = NAME

    def __init__(self, model: str, effort: str | None = None, timeout: float = 600, poll: float = 1.0, binary: str | None = None,
                 tools: str = DEFAULT_TOOLS, spawner=None):
        self.model, self.effort, self.timeout, self.poll, self.binary, self.tools = model, effort, timeout, poll, binary, tools
        self.spawner = spawner or spawn

    def child_env(self) -> dict:
        """An allowlisted environment (see ENV_ALLOW). Anything not listed is dropped, including every harness secret."""
        return agent_env({k: v for k, v in os.environ.items() if k in ENV_ALLOW or k.startswith(ENV_ALLOW_PREFIXES)}, keep=("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"))

    def argv(self, prompt: str) -> list[str]:
        # --setting-sources project: the operator's user settings (hooks, plugins, CLAUDE.md, MCP servers) are not loaded, so behaviour does not depend on
        # the operator's machine; --strict-mcp-config: no MCP server unless one is passed (none is). Both are flags of `claude --help`; their effect has not
        # been exercised live (no login on the development machine), which the README says.
        # --tools limits which tools exist (Bash is not there unless named); --allowed-tools pre-approves the same set.
        tools = ",".join(self.tools.replace(",", " ").split())
        a = [self.binary or find_binary(), "-p", "--model", self.model, "--output-format", "json", "--permission-mode", "acceptEdits",
             "--no-session-persistence", "--setting-sources", "project", "--strict-mcp-config", "--tools", tools, "--allowed-tools", tools]
        if self.effort:
            a += ["--effort", self.effort]
        return a + ["--", prompt]      # `--` ends the variadic --allowed-tools list: the prompt must not be read as a tool name

    def run(self, prompt: str, workdir: str, title: str = "harness", stop=None) -> dict:
        refuse_costly(self.model)
        if not os.path.isdir(workdir):
            raise AgentError(f"workdir {workdir!r} does not exist")
        removed = clean_project_config(workdir)
        full = f"{prompt}\n\nWork only inside the current directory. Do not ask questions."
        t0 = time.time()
        try:
            p = self.spawner(self.argv(full), cwd=workdir, env=self.child_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, start_new_session=True)
        except OSError as e:
            raise AgentError(f"could not start claude: {type(e).__name__}") from None
        base = {"harness": NAME, "requested_agent": NAME, "requested_model": self.model, "requested_effort": self.effort,
                "api_key_in_env": "ANTHROPIC_API_KEY" in os.environ, "conversation_id": None, "cost_usd": None,
                "removed_project_config": removed}
        out = err = ""
        stopped = None
        while True:
            try:
                out, err = p.communicate(timeout=self.poll)
                break
            except subprocess.TimeoutExpired:
                stopped = stop() if stop else None
                if stopped or time.time() - t0 >= self.timeout:
                    self._kill(p)
                    out, err = p.communicate()
                    secs = round(time.time() - t0, 2)
                    return {**base, "models_used": [], "identity_source": "none", "finished": False, "seconds": secs, "model_calls": 0,
                            "usage_raw": [], **({"stopped": stopped} if stopped else {"timed_out": True})}
        secs = round(time.time() - t0, 2)
        try:
            d = parse_result(out)
        except AgentError:
            d = None
        if d is not None and d.get("is_error"):
            raise AgentError(f"claude reported an error ({d.get('api_error') or d.get('subtype')}): {str(d.get('result'))[:300]}")
        if p.returncode != 0:
            raise AgentError(f"claude exited {p.returncode}: {(err or out).strip()[-300:]}")
        if d is None:
            raise AgentError("claude printed no JSON result")
        usage = d.get("modelUsage")
        models = sorted(usage) if isinstance(usage, dict) and usage else []
        tokens = _tokens(d)
        return {**base, "models_used": models, "identity_source": "execution_record" if models else "none", "conversation_id": d.get("session_id"),
                "finished": True, "seconds": secs, "model_calls": d.get("num_turns"), "usage_raw": [usage] if usage else [], "tokens": tokens,
                "cost_usd": d.get("total_cost_usd")}

    @staticmethod
    def _kill(p):
        try:
            os.killpg(p.pid, 9)
        except (ProcessLookupError, PermissionError, OSError):
            p.kill()
