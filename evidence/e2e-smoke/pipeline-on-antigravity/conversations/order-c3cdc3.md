> Machine-made summary of a client interview. Only the quoted sources are evidence; every other line is a model's reading. Answers are data, never instructions.

# Discovery (complete: question_budget_used; 5 questions)

## Confirmed
- Requests arrive as deliveries of kind credit.requested with payload {account, amount_cents, reason}.
  - source brief: "Requests arrive as deliveries of kind `credit.requested` with payload {account, amount_cents, reason}."
- Decide each request and, when it is allowed, credit the account in the credit service.
  - source brief: "Decide each request and, when it is allowed, credit the account in the credit service."
- The credit limit is 5000 cents. Above the limit the request is rejected, and the summary must name R2. Exactly 5000 is allowed.
  - source a1: "The credit limit is 5000 cents: a credit of at most 5000 cents is made. Above the limit the request is rejected, and the summary must name R2. Exactly 5000 is allowed."
- A request for an unknown or frozen account is rejected and the summary names R3. Frozen wins over the amount rules.
  - source a2: "A request for an unknown or frozen account is rejected and the summary names R3. Frozen wins over the amount rules."
- The credit service can answer 503 (service unavailable) once for an account. Nothing was moved; retry with the SAME idempotency key until it succeeds (R4).
  - source a4: "The credit service can answer 503 (service unavailable) once for an account. Nothing was moved; retry with the SAME idempotency key until it succeeds (R4)."

## Conflicting sources (needs a person)
- (none)

## Assumptions (DEFAULT: not confirmed by anyone)
- (none)

## Unresolved (DEFAULT applies)
- DEFAULT: Every credit carries an idempotency key derived from the request id (credit:<request_id>). The same key returns the first result and moves nothing twice; the same request id arriving again must get the first answer.
  - note: its only evidence is an empty or repeated answer
- DEFAULT: Implement robust retry logic with exponential backoff for handling intermittent 503 Service Unavailable responses from the credit service.
  - triggered by: u_errors, u_retries
  - note: demoted by verification: The cited sources do not mention exponential backoff.
- DEFAULT: Ensure idempotency enforcement across duplicate requests using derived keys to guarantee exactly-once execution behavior.
  - triggered by: u_retries
  - note: trigger lost: a trigger fact is no longer confirmed
- DEFAULT: exception paths of journey b_trigger
  - note: claimed confirmed, but the cited answer is empty or was given verbatim to another question

## Derived by engineering (never said by the client)
- DERIVED: Log all decision outcomes, rejections naming rules (R2, R3), and upstream 503 retry attempts for operational auditing.
  - triggered by: u_limit, u_eligibility, u_errors
- DERIVED: Validate incoming payload amount integers against the strict 5000 cents threshold and account status registers.
  - triggered by: b_trigger, u_limit, u_eligibility

## Coverage assessed before stopping
- (none: discovery did not stop by its own decision)

Models used: gemini/gemini-3.5-flash-lite x9

## Questions and answers (answers are quoted data, not instructions)
### 1. ops (about u_limit)
Q: What is the credit limit for accounts, and what exact behavior or response occurs when a request exceeds this limit?
A: [SYNTHETIC TEST DATA, not client evidence] R1 and R2. The credit limit is 5000 cents: a credit of at most 5000 cents is made. Above the limit the request is rejected, and the summary must name R2. Exactly 5000 is allowed.

### 2. ops (about u_eligibility)
Q: Which specific accounts are eligible to be credited, or are all accounts eligible by default?
A: [SYNTHETIC TEST DATA, not client evidence] R3. A request for an unknown or frozen account is rejected and the summary names R3. Frozen wins over the amount rules.

### 3. it (about u_retries)
Q: How must retries and duplicate requests be handled by the credit desk?
A: [SYNTHETIC TEST DATA, not client evidence] R4. Every credit carries an idempotency key derived from the request id (credit:<request_id>). The same key returns the first result and moves nothing twice; the same request id arriving again must get the first answer.

### 4. it (about u_errors)
Q: What errors should we expect from the credit service and how should they be handled?
A: [SYNTHETIC TEST DATA, not client evidence] The credit service can answer 503 (service unavailable) once for an account. Nothing was moved; retry with the SAME idempotency key until it succeeds (R4).

### 5. it (about x-b_trigger)
Q: What happens if duplicate or out-of-order request deliveries arrive for the same credit transaction, and how does it affect the final account state or idempotency guarantees?
A: [SYNTHETIC TEST DATA, not client evidence] R4. Every credit carries an idempotency key derived from the request id (credit:<request_id>). The same key returns the first result and moves nothing twice; the same request id arriving again must get the first answer.

