# Pipeline on, real coding agent (Antigravity, Gemini Flash Lite): run `run-20261218T115058Z-bb0074`

**This was a real model-backed run.** The relay, the world MCP, discovery, the pipeline and the agent were all real. It did **not** succeed: it ended `failed` at the first agent stage, with no release and no deploy.

## Configuration

- Tree: `e2e/integration` at `1e6bae3`. That is `main` plus the deploy work (#31), the refusal fix (#32), the stand-in world and the bridge fix (#33). All of these except the world are now on `main`.
- `TRANSPORT=relay`, `PIPELINE=1`, `HARNESS_PRODUCT=demo.simworld.product:CreditDeskProduct`, stand-in world over HTTPS on localhost.
- `DISCOVERY=1`, `DISCOVERY_MODEL_SOURCE=api` (Gemini API key already present in the owner's `.env`), `DISCOVERY_MAX_QUESTIONS=6`.
- Routes:
  - analyse, plan and implement: `{"agent": "antigravity", "model": "flash_lite", "accepts": ["gemini-3.5-flash-lite"]}`;
  - checks: `{"agent": "antigravity", "model": "gemini-4-hydrogen-low", "accepts": ["gemini-4-hydrogen"]}`.

  These were the cheapest models with a known actual id. The checks model must differ from the builders' by actual id, and the router enforces that. Checks were never reached.
- Bot GitHub writes were enabled (`verified-delivery-bot-dev`), the same scope as the owner-approved smoke run.

## Observed facts

Sources: `ledger/`, `calls.jsonl`, `client-tail.txt`, and the agent's own Antigravity transcript (conversation `4412e6aa-d712-4009-bd7d-00bb83826c75`, read locally, not copied here).

1. **Order and preflight.** The order is `order-c3cdc3`. Discovery asked the stand-in client's people 5 questions over the real world MCP (`ask_person`). Every answer is labelled synthetic. The requirements record and conversation are in `requirements/` and `conversations/`. Preflight was ok (13.7 s).
2. **Model.** Analyse ran on `gemini-3.5-flash-lite`, read from Antigravity's own execution record (`identity_source: execution_record`), with 8 model calls.
3. **The agent's steps, in order:**
   - listed `/` (its shell started in `/`, not in the workspace);
   - ran a command refused by Antigravity's sandbox ("Operation not permitted");
   - listed the harness checkout;
   - listed the assigned workspace and a folder inside it;
   - ended its last turn with a `write_file` call to `<workspace>/docs/analysis.md`, carrying a 2,071-character analysis of the credit desk rules. Its `Path` argument contained literal quote characters around the path.

   No execution result for that call was recorded, no file appeared in the workspace, and no `AGENT_DONE` marker was created.
4. **Timeout.** After the adapter's 900 s timeout the harness recorded analyse as `agent_unfinished` ("the agent did not signal completion", 901.73 s). The run ended `failed` (`agent_unfinished`, 917.65 s, 1 agent run). The order is `failed` / `build` / `failed: agent_unfinished`.
5. **No release, no deploy.** The world received no `mark_build_complete` and no `report_change_live`. No release or app process was produced. The client script ended `ok: false` with that reason.

## Hypotheses (not established)

These explain why the final write never executed:

- **Malformed tool arguments:** the quoted `Path` may have been rejected or ignored by Antigravity. That would be a model output-quality issue, plausible for the smallest model.
- **Pending approval:** Antigravity may have held the write for user approval, because the workspace is not a folder Antigravity trusts. That would be a workspace configuration issue. The earlier sandbox refusal is consistent with this.
- **Adapter behaviour:** `agentapi new-conversation` has no working-directory argument, so the adapter names the workspace only in the prompt. The agent's shell started in `/`.

Checking which one applies would need another Antigravity call, even just a metadata read. Per the owner's instruction, none was made.

## Earlier attempt on this path

`killed-run/` holds `run-20261218T114841Z-3ef762`. Its routes would have sent the checks role to Hydrogen XHigh (`pro`), so the owner's kill switch (`KILL-<run>`) stopped it during analyse. The ledger shows `analyse stopped`, then the run `kill_switch` (30.03 s), and the order `failed`. That is a real-agent demonstration of the kill switch. The adapter has no way to cancel an Antigravity conversation, so the app-side agent may have kept running briefly after the harness stopped waiting.

## Capability pings (`agent-checks/`)

One-line `ping`s were run to choose the cheapest route:

- `flash_lite` ran as `gemini-3.5-flash-lite`;
- `claude-haiku-4-5` is not served by Antigravity under that id, and the request **silently ran on `gemini-4-hydrogen-tiered-high`**.

The harness's `accepts` check would reject such a substitution (`model_substituted`), but only after the call has been made.

## Why Antigravity use stopped here

The owner restricted Antigravity to the cheapest models and ruled out further experiments. The only other known cheap id is Hydrogen Low. With Hydrogen Low on the builders, the checks route needs a different actual model: medium, high or XHigh, all ruled out, or Flash Lite, the model that just failed to finish analyse. No configuration that is both cheap and valid remains, so no retry was made.
