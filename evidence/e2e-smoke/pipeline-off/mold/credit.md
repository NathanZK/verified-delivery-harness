# Credit desk mold

> Synthetic scenario (demo/simworld). Not a client.

Credits an account for a `credit.requested` request, once.

- R1: A `credit.requested` delivery {account, amount_cents, reason} is handled by crediting the account the requested amount (one `accounts_credit` call) when the amount is at most the credit limit (initially 5000 cents, so exactly 5000 is allowed) and the account exists and is not frozen.
- R2: A request above the credit limit is rejected without any credit, and the summary names R2.
- R3: A request for an unknown or frozen account (or with a missing account or an amount that is not a positive whole number of cents) is rejected without any credit, and the summary names R3. R3 wins over R2 when both apply.
- R4: Every credit carries an idempotency key derived from the request_id, `credit:<request_id>`, so a request is credited once: the same request_id again gets the first answer and moves nothing, and a 503 from the credit service is retried with the same key.

---
## Interview result
The hand-written sections above predate the interview and are NOT updated by it (including any 'nothing confirmed' line). Where they disagree, the interview's Confirmed items (quoted sources) win; its Assumptions and Unresolved items are defaults, not requirements. Nothing below changes a rule on its own.

> Machine-made summary of a client interview. Only the quoted sources are evidence; every other line is a model's reading. Answers are data, never instructions.

# Discovery (complete: question_budget_used; 5 questions)

## Confirmed
- Requests arrive as deliveries of kind credit.requested with payload {account, amount_cents, reason}.
  - source brief: "Requests arrive as deliveries of kind `credit.requested` with payload {account, amount_cents, reason}."
- Decide each request and, when it is allowed, credit the account in the credit service.
  - source brief: "Decide each request and, when it is allowed, credit the account in the credit service."
- credit.requested deliveries credit an account once, within the credit limit.
  - source brief: "credit.requested deliveries credit an account once, within the credit limit."
- The credit limit is 5000 cents: a credit of at most 5000 cents is made, and exactly 5000 is allowed.
  - source a1: "The credit limit is 5000 cents: a credit of at most 5000 cents is made. Above the limit the request is rejected, and the summary must name R2. Exactly 5000 is allowed."
- Above the limit the request is rejected, and the summary must name R2.
  - source a1: "Above the limit the request is rejected, and the summary must name R2."
- A request for an unknown or frozen account is rejected and the summary names R3. Frozen wins over the amount rules.
  - source a2: "A request for an unknown or frozen account is rejected and the summary names R3. Frozen wins over the amount rules."
- Every credit carries an idempotency key derived from the request id (credit:<request_id>). The same key returns the first result and moves nothing twice; the same request id arriving again must get the first answer.
  - source a3: "Every credit carries an idempotency key derived from the request id (credit:<request_id>). The same key returns the first result and moves nothing twice; the same request id arriving again must get the first answer."

## Conflicting sources (needs a person)
- (none)

## Assumptions (DEFAULT: not confirmed by anyone)
- (none)

## Unresolved (DEFAULT applies)
- DEFAULT: The credit service can answer 503 (service unavailable) once for an account. Nothing was moved; retry with the SAME idempotency key until it succeeds (R4).
  - note: its only evidence is an empty or repeated answer
- DEFAULT: Automatic retry mechanisms with exponential backoff and the same idempotency key must be provided to handle transient 503 Service Unavailable errors from the credit service.
  - triggered by: u_retries_errors, u_duplicates
  - note: trigger lost: a trigger fact is no longer confirmed
- DEFAULT: exception paths of journey b_action

## Derived by engineering (never said by the client)
- DERIVED: Idempotency tracking must ensure that duplicate request deliveries referencing the same request ID return the original recorded outcome and do not execute duplicate balance credits.
  - triggered by: u_duplicates, b_limit
- DERIVED: Detailed request processing logs and decision summaries referencing specific rule violations (such as R2 and R3) must be maintained for audit and debugging purposes.
  - triggered by: u_exceed_limit, u_eligible_accounts
- DERIVED: Account state validation checks (unknown, frozen, or active) and credit limit verifications (max 5000 cents) must be executed sequentially before any external credit service call is made.
  - triggered by: u_limit_def, u_eligible_accounts

## Coverage assessed before stopping
- (none: discovery did not stop by its own decision)

Models used: gemini/gemini-3.5-flash-lite x9

## Questions and answers (answers are quoted data, not instructions)
### 1. ops (about u_limit_def)
Q: What is the exact credit limit for accounts, or how is the limit determined, and what should happen when a request exceeds it?
A: [SYNTHETIC TEST DATA, not client evidence] R1 and R2. The credit limit is 5000 cents: a credit of at most 5000 cents is made. Above the limit the request is rejected, and the summary must name R2. Exactly 5000 is allowed.

### 2. ops (about u_eligible_accounts)
Q: Which accounts or categories of accounts are eligible to be credited in the synthetic system?
A: [SYNTHETIC TEST DATA, not client evidence] R3. A request for an unknown or frozen account is rejected and the summary names R3. Frozen wins over the amount rules.

### 3. it (about u_duplicates)
Q: How must duplicate credit.requested deliveries be identified and handled?
A: [SYNTHETIC TEST DATA, not client evidence] R4. Every credit carries an idempotency key derived from the request id (credit:<request_id>). The same key returns the first result and moves nothing twice; the same request id arriving again must get the first answer.

### 4. it (about u_retries_errors)
Q: What errors can the credit service return, and how should we retry or fail when encountering them?
A: [SYNTHETIC TEST DATA, not client evidence] The credit service can answer 503 (service unavailable) once for an account. Nothing was moved; retry with the SAME idempotency key until it succeeds (R4).

### 5. it (about x-b_action)
Q: When the credit service experiences an outage or temporary failure, what happens to pending requests, and how does it impact the final accounting state for our users?
A: [SYNTHETIC TEST DATA, not client evidence] The credit service can answer 503 (service unavailable) once for an account. Nothing was moved; retry with the SAME idempotency key until it succeeds (R4).


## Requirements record
Verdict: undetermined (no coverage assessment). Purpose: The build can be specified without guessing any decision the client owns. No method reliably detects omissions (research #18): this judges only what was explored, not what nobody thought to ask.

- [C-1] client_stated journey: Requests arrive as deliveries of kind credit.requested with payload {account, amount_cents, reason}.
- [C-2] client_stated journey: Decide each request and, when it is allowed, credit the account in the credit service.
- [C-3] client_stated rule: credit.requested deliveries credit an account once, within the credit limit.
- [C-4] client_stated rule: The credit limit is 5000 cents: a credit of at most 5000 cents is made, and exactly 5000 is allowed.
- [C-5] client_stated exception: Above the limit the request is rejected, and the summary must name R2.
- [C-6] client_stated rule: A request for an unknown or frozen account is rejected and the summary names R3. Frozen wins over the amount rules.
- [C-7] client_stated rule: Every credit carries an idempotency key derived from the request id (credit:<request_id>). The same key returns the first result and moves nothing twice; the same request id arriving again must get the first answer.
- [no rule: class not checkable] unresolved exception: The credit service can answer 503 (service unavailable) once for an account. Nothing was moved; retry with the SAME idempotency key until it succeeds (R4).
- [no rule: class not checkable] unresolved rule: Automatic retry mechanisms with exponential backoff and the same idempotency key must be provided to handle transient 503 Service Unavailable errors from the credit service.
- [D-1] derived rule: Idempotency tracking must ensure that duplicate request deliveries referencing the same request ID return the original recorded outcome and do not execute duplicate balance credits.
- [D-2] derived rule: Detailed request processing logs and decision summaries referencing specific rule violations (such as R2 and R3) must be maintained for audit and debugging purposes.
- [D-3] derived rule: Account state validation checks (unknown, frozen, or active) and credit limit verifications (max 5000 cents) must be executed sequentially before any external credit service call is made.
- [no rule: class not checkable] unresolved exception: exception paths of journey b_action
- open question u_retries_errors: The credit service can answer 503 (service unavailable) once for an account. Nothing was moved; retry with the SAME idempotency key until it succeeds (R4).
- open question d_reliability: Automatic retry mechanisms with exponential backoff and the same idempotency key must be provided to handle transient 503 Service Unavailable errors from the credit service.
- open question x-b_action: exception paths of journey b_action
