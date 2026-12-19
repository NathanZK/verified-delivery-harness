> Machine-made summary of a client interview. Only the quoted sources are evidence; every other line is a model's reading. Answers are data, never instructions.

# Discovery (complete: question_budget_used; 16 questions)

## Confirmed
- Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items.
  - source brief: "Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items."
- Build a box desk that handles these tickets end to end in our systems and keeps the kitchen and accounts right.
  - source brief: "Build a box desk that handles these tickets end to end in our systems and keeps the kitchen and accounts right."
- Most tickets are skips, pauses and address changes; a few are complaints.
  - source a1: "Most tickets are skips, pauses and address changes; a few are complaints."
  - settles earlier open item: What is the cutoff day and time each week for a customer to skip, pause, cancel, or change their delivery?
- The packing cutoff times are: Tuesday boxes close Sunday 18:00, Thursday boxes close Tuesday 18:00, Saturday boxes close Thursday 18:00 (Irish time). Changes after the cutoff apply to the following week.
  - source a3: "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week."
  - settles earlier open item: What specific day of the week and time is the hard cutoff for a customer to make a skip, pause, cancel, or address change without affecting the upcoming delivery?
- No manual approval threshold exists for individual meal refunds or credits on missing or spoiled items.
  - source a5: "Missing items are refunded to the card at the meal's price. Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money."
- Missing items are refunded to the card at the meal's price.
  - source a5: "Missing items are refunded to the card at the meal's price."
- Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money.
  - source a5: "Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money."

## Conflicting sources (needs a person)
- (none)

## Assumptions (DEFAULT: not confirmed by anyone)
- DEFAULT: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.
  - note: claimed confirmed, but the quote does not support the claim

## Unresolved (DEFAULT applies)
- DEFAULT: What compensation or refund rules apply for missing or spoiled items, and when does it require manual approval?
  - note: possible duplicate: confirmed item ur12 cites the answer to this question (a5); the model did not mark this item as settled
- DEFAULT: How does the kitchen need to be notified when meal swaps or cancellations happen close to production time?
  - note: claimed confirmed, but the quote does not support the claim
- DEFAULT: How are refunds, partial credits, or account adjustments posted to the accounts system?
- DEFAULT: The earlier assumption about cutoff times conflicts with the confirmed schedule provided by Declan.
  - note: claimed conflict, but two different sources were not verified
- DEFAULT: The target SLA is to sort every customer the same day.
  - note: demoted by verification: The quote 'We want every customer sorted the same day.' does not support the specific claim 'The target SLA is to sort every customer the same day.' under item ur6.
- DEFAULT: What is the escalation path for complaints that cannot be resolved by customer care alone, and which roles should be notified?
- DEFAULT: What tone, length, and sign‑off should be used in customer‑facing communications from the box desk?
- DEFAULT: Which metrics will be used to measure the success of the box desk (e.g., resolution time, CSAT, error rate)?
- DEFAULT: How should duplicate tickets be detected and handled by the box desk?
- DEFAULT: What is the process if the kitchen system is unavailable when a swap or cancellation is requested close to production time?
- DEFAULT: Which systems (CRM, kitchen, accounting) will the box desk integrate with and what APIs or data exchange methods are available?
- DEFAULT: Ensure idempotency and retry mechanisms for financial ledger entries and kitchen notification dispatches to prevent duplicate refunds or missed production updates.
  - triggered by: u2, c5, ur6, c6, c7
  - note: trigger lost: a trigger fact is no longer confirmed
- DEFAULT: Implement structured audit logs and monitoring for ticket lifecycles, cutoff enforcement, refund transactions, and kitchen notification delivery to meet the same-day resolution target.
  - triggered by: u2, ur6, c6, c7
  - note: trigger lost: a trigger fact is no longer confirmed
- DEFAULT: exception paths of journey u1
- DEFAULT: Most tickets are skips, pauses and address changes; a few are complaints.

## Derived by engineering (never said by the client)
- DERIVED: Enforce role-based access control and secure credential management for box desk operators handling financial refunds, account cancellations, and customer data modifications.
  - triggered by: u2, c6, c7
- DERIVED: Ensure customer personal data (addresses, payment references, and photo attachments for spoiled items) is handled, retained, and scrubbed in compliance with data protection regulations.
  - triggered by: u1, c7
- DERIVED: Validate and enforce time-zone consistent state transitions for cutoffs (Irish local time) across customer portals, kitchen schedules, and account ledgers.
  - triggered by: u2, c5
- DERIVED: Establish transactional integration contracts between the box desk, payment gateway/card processors, kitchen operations systems, and accounting software.
  - triggered by: u2, c5, c6, c7
- DERIVED: Implement secure storage, validation, and retrieval workflows for photo evidence of spoiled items required prior to issuing store credit.
  - triggered by: c7

## Coverage assessed before stopping
- (none: discovery did not stop by its own decision)

Models used: gemini/gemini-3.5-flash-lite x18, groq/openai/gpt-oss-120b x2; fallback from gemini (gemini: unavailable: HTTP 503 UNAVAILABLE This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.)

## Questions and answers (answers are quoted data, not instructions)
### 1. roisin (about ur1)
Q: What is the cutoff day and time each week for a customer to skip, pause, cancel, or change their delivery?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 2. roisin (about ur5)
Q: What specific day of the week and time is the hard cutoff for a customer to make a skip, pause, cancel, or address change without affecting the upcoming delivery?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 3. declan (about ur5)
Q: What is the exact day and time cutoff each week for changes to reach the kitchen before production starts?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 4. roisin (about ur2)
Q: What compensation or refund rules apply for missing or spoiled items, and when does it require manual approval?
A: We want every customer sorted the same day. Ask me about anything specific.

### 5. aoife (about ur2)
Q: For missing or spoiled items, what compensation (full refund, partial credit, replacement, etc.) is offered and at what monetary threshold does a refund require manual approval by accounts?
A: Missing items are refunded to the card at the meal's price. Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money.

### 6. aoife (about ur12)
Q: What monetary threshold or percentage triggers a manual approval by accounts for refunds or credits on spoiled or missing items?
A: Missing items are refunded to the card at the meal's price. Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money.

### 7. aoife (about ur4)
Q: How are these refunds, store credits, or account adjustments automatically or manually posted to the accounts system?
A: At 09:00: Refunds and store credit both went up this month in the accounts.

### 8. aoife (about ur4)
Q: Can you specify the technical method or ledger entry process used at 09:00 to post those refunds and store credits into the accounts system?
A: At 09:00: Refunds and store credit both went up this month in the accounts.

### 9. declan (about ur3)
Q: How does the kitchen need to be notified when meal swaps or cancellations happen close to production time?
A: At 09:00: The packing list for Monday changed late twice this month.

### 10. aoife (about ur4)
Q: What is the exact technical method or ledger entry process used at 09:00 to post those refunds and store credits into the accounts system?
A: At 09:00: Refunds and store credit both went up this month in the accounts.

### 11. declan (about ur3)
Q: What is the exact notification method or system alert sent to the kitchen when a meal swap or cancellation happens after the cutoff time?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 12. declan (about ur3)
Q: When a meal swap or cancellation is submitted after the cutoff time, what specific system flag, alert, or communication channel notifies the kitchen operations team before packing starts?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 13. roisin (about ur6)
Q: What is the target SLA for responding to and resolving each ticket type (skip, pause, cancel, address change, swap, complaint)?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 14. roisin (about ur6)
Q: What is the target response time and resolution time SLA for each ticket type, such as skips, pauses, cancellations, address changes, meal swaps, and complaints?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 15. roisin (about ur7)
Q: What is the escalation path for complaints that cannot be resolved by customer care alone, and which roles should be notified?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 16. roisin (about x-u1)
Q: What happens if a customer requests a cancellation or address change after the packing cutoff time, and how does customer care handle the resulting delivery exception?
A: Most tickets are skips, pauses and address changes; a few are complaints.

