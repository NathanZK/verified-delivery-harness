# Credit desk mold

> Synthetic scenario (demo/simworld). Not a client.

Credits an account for a `credit.requested` request, once.

- R1: A `credit.requested` delivery {account, amount_cents, reason} is handled by crediting the account the requested amount (one `accounts_credit` call) when the amount is at most the credit limit (initially 5000 cents, so exactly 5000 is allowed) and the account exists and is not frozen.
- R2: A request above the credit limit is rejected without any credit, and the summary names R2.
- R3: A request for an unknown or frozen account (or with a missing account or an amount that is not a positive whole number of cents) is rejected without any credit, and the summary names R3. R3 wins over R2 when both apply.
- R4: Every credit carries an idempotency key derived from the request_id, `credit:<request_id>`, so a request is credited once: the same request_id again gets the first answer and moves nothing, and a 503 from the credit service is retried with the same key.