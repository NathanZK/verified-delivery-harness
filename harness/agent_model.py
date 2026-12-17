"""Discovery's text model through the coding agent (the `claude` CLI) instead of a direct model API: `generate(system, prompt) -> str`, the same
protocol as harness/model.py, so discovery cannot tell them apart.

The harness adds no model key and no credential: the child gets the ClaudeCode adapter's allowlisted environment, so it works from the agent's own
login. It runs with NO tools (`--tools ""`) in an empty scratch directory, so it can read nothing and write nothing; the only effect of discovery
stays `ask_person`, executed by the harness. The model that actually answered is read from the CLI's own result (`modelUsage`); when the result
names none, the identity is recorded as unverified, never assumed. Costly models are refused unless VDH_ALLOW_COSTLY=1, as for every coding agent.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import time

from harness import agentbase
from harness.agentbase import AgentError, refuse_costly
from harness.claude_code import ClaudeCode, find_binary, parse_result
from harness.model import ModelError

AUTH = re.compile(r"log ?in|logged in|auth|credential|api key|unauthori[sz]ed|permission", re.I)
QUOTA = re.compile(r"quota|usage limit|limit reached|rate limit", re.I)


class AgentModel:
    source = "agent"

    def __init__(self, model: str, timeout: float = 120, poll: float = 0.5, binary: str | None = None, spawner=None):
        self.model, self.timeout, self.poll, self.binary, self.spawner = model, timeout, poll, binary, spawner
        self.last: dict | None = None

    def argv(self, text: str) -> list[str]:
        # --tools "": no built-in tool at all; --setting-sources project + --strict-mcp-config: nothing from the operator's machine is loaded (as in ClaudeCode)
        return [self.binary or find_binary(), "-p", "--model", self.model, "--output-format", "json", "--no-session-persistence", "--setting-sources", "project",
                "--strict-mcp-config", "--tools", "", "--", text]      # `--` ends the variadic --tools list: the prompt must not be read as a tool name

    def generate(self, system: str, prompt: str) -> str:
        try:
            refuse_costly(self.model)
        except AgentError as e:
            raise ModelError("invalid", str(e)[:300]) from None
        text = f"{system}\n\nInput (JSON):\n{prompt}\n\nReply with the JSON object only, no other text."
        scratch = tempfile.mkdtemp(prefix="discovery-")
        try:
            return self._run(text, scratch)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def _run(self, text: str, cwd: str) -> str:
        try:
            p = (self.spawner or agentbase.spawn)(self.argv(text), cwd=cwd, env=ClaudeCode(self.model).child_env(), stdin=subprocess.DEVNULL,
                                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        except (OSError, AgentError) as e:
            raise ModelError("unavailable", f"could not start claude: {type(e).__name__}") from None
        t0 = time.time()
        while True:
            try:
                out, err = p.communicate(timeout=self.poll)
                break
            except subprocess.TimeoutExpired:
                if time.time() - t0 >= self.timeout:
                    ClaudeCode._kill(p)
                    p.communicate()
                    raise ModelError("timeout", f"claude did not answer within {self.timeout:g}s") from None
        try:
            d = parse_result(out)
        except AgentError:
            d = None
        said = str((d or {}).get("result") or err or out)[-300:]
        if (d or {}).get("is_error") or p.returncode != 0:
            raise ModelError("auth" if AUTH.search(said) else "quota" if QUOTA.search(said) else "unavailable", said)
        if d is None or not isinstance(d.get("result"), str) or not d["result"].strip():
            raise ModelError("invalid", "claude printed no usable result")
        usage = d.get("modelUsage")
        ran = sorted(usage) if isinstance(usage, dict) and usage else []
        self.last = {"provider": "claude-code", "model": ", ".join(ran) if ran else f"{self.model} (unverified)", "identity_source": "execution_record" if ran else "none"}
        return d["result"]
