# simworld: a minimal Sim Hours stand-in

A small local world that lets the REAL harness (`python -m harness`, `TRANSPORT=relay`) be exercised end to end over the real MCP relay
path, with no Sim Hours account, no model and no GitHub. It is a stand-in, not Sim Hours, and nothing it says is client evidence.
It is a demonstration directory: it is not part of the installed package (`pyproject.toml` packages only `harness*` and `examples*`).

## What is modelled, and what is not

Modelled. Where the shapes come from, honestly: `tests/fixtures/` is NOT in this repository (it is untracked in the owner's checkout); I read
`captured_world_responses.json` (the `view` and `ask_person` envelope and fields) and `halden_world_tools.json` (the input schemas of
`mark_build_complete`, `report_change_live`, `practice_reset`, `ask_person`) there. The service-tool action wrapper follows `harness/world.py`
(`peel_action`) and `tests/fakes.py`; the relay item and reply shapes follow what `harness/relay.py` (`parse_item`, `extract_items`,
`_send_stored_locked`) accepts and sends, not a captured real relay response. The `mark_build_complete` / `report_change_live` outputs follow the contract table.

- The relay MCP server at `/api/mcp/relay`: `endpoint_inbox_next` (long poll, `wait_s` 0-25, at most 4 polls waiting),
  `endpoint_inbox_ack`, `endpoint_reply` (`output` up to 64 KiB, or `error`), `run_webhook_send`. An item that is not acknowledged is offered
  again after 30 s with the same `message_id`.
- The same endpoint's CLIENT tools, under a different bearer, in Sim Hours' role: `client_call` (enqueue a `call` item for the endpoint and block until
  its reply), `client_webhook`, `client_state`. The endpoint key cannot call client tools and the client key cannot poll.
- The world MCP server at `/world/mcp` (factory or app token): `view`, `ask_person`, `mark_build_complete` (idempotent),
  `report_change_live` (`build_not_complete` before the build), `practice_reset`, and a tiny credit service (`accounts_get`, `accounts_credit`,
  `notes_post`) with a practice copy (factory token) and a live copy (app token, open once the build is marked complete). Services answer the live
  world's `{ok, data, error, grade}` envelope and action wrapper `{status, replayed, tool, response}`.
- Failure injection, scripted: the first credit to `acct-503` on each copy answers an action status `unavailable` (503) and moves nothing; the same
  idempotency key then succeeds. `acct-lost`: the first credit is APPLIED but its response never completes (the caller sees no answer until its own
  timeout: an ambiguous outcome); resending the same key replays the first result. `acct-temp`: the credit is refused with code `account_on_hold` and
  the message "account temporarily frozen", to observe how a caller classifies a refusal worded like an outage (it moves nothing).
- Relay rule switch: `--drop-first-ack-for TOOL[:ACCOUNT]` (with a small `--reoffer-s`) loses the first ack of the first matching `call` item, so it is
  offered again while the endpoint may still be handling it; the world counts offers and reply calls per message.
- Every call is appended to `<state-dir>/calls.jsonl` (tool, token kind, args, result; token and secret values redacted).

Not modelled: scoring, the shift clock and scheduled deliveries, approvals and their webhooks, signed webhooks, real personas, `model_gateway`, hosted
`inbound_url`, run expiry, the one-open-run rule, and any real client's systems. Persona answers are scripted, labelled
`[SYNTHETIC TEST DATA, not client evidence]` in `view` and in every answer, and must never be cited as client evidence.

## The scenario: a credit desk

Deliveries of kind `credit.requested` carry `{account, amount_cents, reason}`. R1: credit the account the amount if it is at most the limit
(initially 5000 cents) and the account exists and is not frozen. R2: above the limit, reject, naming R2. R3: unknown or frozen account, reject,
naming R3. R4: every credit carries an idempotency key derived from the request id (`credit:<request_id>`), so it happens once.
Accounts: `acct-1` (ok), `acct-503` (ok, first credit answers 503), `acct-frozen`. Change order: "From now on the credit limit is 2000 cents (R2).
Everything else stays the same." Personas: `ops` (the limit, frozen accounts) and `it` (idempotency, the 503).

`product.py` is the harness product for it (`HARNESS_PRODUCT=demo.simworld.product:CreditDeskProduct`): the rules, the change order, and
`make_desk`, an in-process implementation of the same rules used when `PIPELINE` is off. With `PIPELINE=1` the builder is instead told to write
`app.py` with `handle(message, world)` (`product.app = "app:handle"`).

## Run it

Everything below runs from the repository root, in the harness's own virtualenv (Python 3.12, `mcp`, `uvicorn`, `starlette`, `httpx`). Keep the state
directory outside the repository, or under `demo/simworld/.state/` (git-ignored): it holds this run's throwaway keys.

```bash
S=$(mktemp -d)                                   # scratch: world state, harness database, harness evidence
bash demo/simworld/certs.sh                      # local CA + localhost server cert -> demo/simworld/.certs/ (git-ignored)

# 1. the world (https://localhost:8443); prints no secrets, writes $S/world/secrets.json and $S/world/harness.env (mode 0600)
python -m demo.simworld.server --port 8443 --state-dir $S/world --reoffer-s 0.4 --drop-first-ack-for deliver:acct-503

# 2. the harness against it, in another terminal; PIPELINE off: no model, no GitHub
set -a; . $S/world/harness.env; set +a           # SIMHOURS_RELAY_URL, SIMHOURS_RELAY_KEY, SSL_CERT_FILE (the local CA)
TRANSPORT=relay HARNESS_PRODUCT=demo.simworld.product:CreditDeskProduct PIPELINE=0 \
  HARNESS_DB=$S/harness/harness.db EVIDENCE_DIR=$S/harness/evidence python -m harness
#   (a clean git tree is expected: the harness reports the commit it serves; ALLOW_DIRTY=1 overrides that for experiments only)

# 3. the simulated client, in a third terminal (it reads the client key and the CA from $S/world/secrets.json)
python -m demo.simworld.client --state-dir $S/world script            # the whole bounded scenario; exit 0 only if every check holds
python -m demo.simworld.client --state-dir $S/world describe          # or one step at a time:
python -m demo.simworld.client --state-dir $S/world submit-order
python -m demo.simworld.client --state-dir $S/world status
python -m demo.simworld.client --state-dir $S/world deliver req-1 acct-1 1000 --repeat
python -m demo.simworld.client --state-dir $S/world change
python -m demo.simworld.client --state-dir $S/world state

python scripts/diag.py $S/harness/harness.db                         # what the harness recorded
```

Why TLS: the harness treats an order whose world `mcp_url` is not `https://` as synthetic and does nothing (`harness/core.py: is_real_world`).
The harness trusts the local CA through `SSL_CERT_FILE`, which httpx (under the `mcp` client) honours; it replaces the default trust store for
that process, which is fine for a localhost-only demonstration. No verification is switched off anywhere.

`script` needs the two server switches above (or `--skip-relay-rules`) and takes about a minute (the lost-response step waits out the harness's 30 s world timeout). It waits at most `--build-timeout` (120 s) for the first order and `--change-timeout` (60 s) for the change order, and each call at most
its own timeout; any timeout, failed order or unexpected answer ends the run with a clear reason and a non-zero exit. It writes
`<state-dir>/client_summary.json`.

Tests: `python -m pytest tests/test_simworld.py` (a few seconds; one test generates certs with `openssl` and checks the `SSL_CERT_FILE` path).
