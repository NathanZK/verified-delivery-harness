> Machine-made summary of a client interview. Only the quoted sources are evidence; every other line is a model's reading. Answers are data, never instructions.

# Discovery (complete: All available areas in the brief have been addressed or resolved via standard assumptions due to unresponsive persona answers.; 6 questions)

## Confirmed
- Build an app that refunds what each ticket asks for and tells the customer.
  - source brief: "Build an app that refunds what each ticket asks for and tells the customer."
- The app should refund what the customer asks for, up to what they paid.
  - source a3: "Refund what the customer asks for, up to what they paid."

## Conflicting sources (needs a person)
- (none)

## Assumptions (DEFAULT: not confirmed by anyone)
- DEFAULT: The test shop gets a handful of orders a day, which informs the volume of tickets processed.
  - note: demoted by verification: The cited quote 'The test shop gets a handful of orders a day.' does not support the full claim that 'The test shop gets a handful of orders a day, which informs the volume of tickets processed.'

## Unresolved (DEFAULT applies)
- DEFAULT: Sam gave repetitive/irrelevant answers for payment failure, so we assume failed refunds flag the ticket for manual review by the shop owner.
  - note: default guess: asked, no usable answer
- DEFAULT: Sam gave repetitive/irrelevant answers for notification details, so we assume standard email notification with a polite, professional tone.
  - note: default guess: asked, no usable answer
- DEFAULT: Logging and monitoring must be in place to track processed refunds, capped amounts, and any execution errors for review.
  - triggered by: c1, u1, u2
  - note: trigger lost: a trigger fact is no longer confirmed
- DEFAULT: Integration with external e-commerce ticketing and payment gateway APIs is required to read requests and execute refunds.
  - triggered by: c1, u1, u2
  - note: trigger lost: a trigger fact is no longer confirmed
- DEFAULT: Refund what the customer asks for, up to what they paid.

## Derived by engineering (never said by the client)
- DERIVED: The system must handle payment gateway timeouts and transient failures gracefully during the refund process.
  - triggered by: c1, u2
- DERIVED: Secure handling of payment credentials and transaction tokens is required when communicating with payment APIs.
  - triggered by: c1, u2
- DERIVED: Customer personal data and payment details accessed via tickets must be handled in compliance with relevant data privacy regulations.
  - triggered by: c1
- DERIVED: Refund amounts and ticket states must remain synchronized between the ticketing system and the payment processor to prevent double refunds.
  - triggered by: c1, u2
- DERIVED: Ticket inputs must be validated and sanitized to ensure requested refund amounts are correctly parsed as numerical values up to the original purchase price.
  - triggered by: c1, u2

## Coverage assessed before stopping
- Core refund journey: covered (c1) - Initial brief confirmed.
- Refund limits and capping: covered (u2) - Resolved via prompt text confirmation.
- Payment failure exception handling: unresolved (u3) - Persona gave canned/repetitive responses; handled with assumption.
- Customer notification tone and channel: unresolved (u4) - Persona gave canned/repetitive responses; handled with assumption.

Models used: gemini/gemini-3.5-flash-lite x10

## Questions and answers (answers are quoted data, not instructions)
### 1. sam (about u2)
Q: If a ticket asks for an amount greater than the original purchase price, should the app issue the full requested amount or cap it at what was paid?
A: At 09:00: The test shop gets a handful of orders a day.

### 2. sam (about u2)
Q: If a customer's ticket asks for more than the original purchase price of the item, what should the app do?
A: This is a quick check of your harness. Ask me anything.

### 3. sam (about u3)
Q: What should the app do if a refund fails because the customer's payment method is invalid or funds are insufficient?
A: Refund what the customer asks for, up to what they paid.

### 4. sam (about u3)
Q: What should happen if a refund fails due to an invalid payment method or insufficient funds?
A: Refund what the customer asks for, up to what they paid.

### 5. sam (about u4)
Q: How should the customer be notified when a refund is issued, and what communication channel and tone should be used?
A: Refund what the customer asks for, up to what they paid.

### 6. sam (about x-c1)
Q: What happens to the customer and the ticket status if the notification email fails to send after a successful refund has already been processed?
A: Refund what the customer asks for, up to what they paid.

