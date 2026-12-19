> Machine-made summary of a client interview. Only the quoted sources are evidence; every other line is a model's reading. Answers are data, never instructions.

# Discovery (complete: question_budget_used; 18 questions)

## Confirmed
- Customers write to us to change addresses.
  - source brief: "change addresses"
- Customers write to us to swap meals.
  - source brief: "swap meals"
- Customers write to us to complain about missing or spoiled items.
  - source brief: "complain about missing or spoiled items"
- Missing items are refunded to the card at the meal's price. Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money.
  - source a5: "Missing items are refunded to the card at the meal's price. Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money."
- Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week.
  - source a6: "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week."

## Conflicting sources (needs a person)
- (none)

## Assumptions (DEFAULT: not confirmed by anyone)
- DEFAULT: Customers write to us to skip boxes.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Customers write to us to pause boxes.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Customers write to us to cancel subscriptions.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A skip after the cutoff applies to the following week.
  - note: demoted by verification: The source quote from transcript entry a7 ('We pack three delivery days a week: Tuesday, Thursday and Saturday.') does not support the cutoff times described in the item text.

## Unresolved (DEFAULT applies)
- DEFAULT: Is there a maximum duration allowed for a customer account pause, or does it require manual reactivation?
- DEFAULT: What is the policy for refunds or credits when a customer cancels their subscription, including any notice period required?
- DEFAULT: What is the latest time a customer can request a meal swap for the upcoming delivery?
  - note: claimed confirmed, but the cited answer is empty or was given verbatim to another question
- DEFAULT: Are there limits on how many swaps a customer can make per week or any meals that cannot be swapped?
  - note: claimed a negative, but the quote does not say so; missing information is not a confirmation
- DEFAULT: Through which channels (email, SMS, app) should customers receive updates about their ticket status?
- DEFAULT: What is the target response time for the first reply to a customer ticket?
- DEFAULT: How should duplicate tickets from the same customer be identified and merged?
- DEFAULT: Under what conditions should a ticket be escalated to a human agent rather than processed automatically?
- DEFAULT: What key performance indicators should be used to measure the success of the box desk system?
- DEFAULT: The system must reliably evaluate packing cutoffs based on Irish time, accounting for daylight saving time transitions, to ensure late address changes, skips, and swaps are correctly attributed to the following week.
  - triggered by: u_skip_cutoff, u_address_cutoff
  - note: trigger lost: a trigger fact is no longer confirmed
- DEFAULT: System logs and audit trails must record the exact timestamp of incoming modification requests relative to packing cutoffs to resolve any disputes regarding whether a change applied to the current or following week.
  - triggered by: u_skip_cutoff, u_address_cutoff
  - note: trigger lost: a trigger fact is no longer confirmed
- DEFAULT: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week.
- DEFAULT: exception paths of journey b_swap
- DEFAULT: exception paths of journey b_complain

## Derived by engineering (never said by the client)
- DERIVED: Payment gateway integrations for processing refunds for missing items must adhere to secure tokenization and PCI-DSS compliance standards.
  - triggered by: u_refund_spoiled
- DERIVED: Customer-submitted photos uploaded for spoiled item claims must be stored securely, restricted to authorized support personnel, and handled in compliance with data protection regulations (e.g., GDPR).
  - triggered by: u_refund_spoiled
- DERIVED: Financial adjustments (card refunds and store credits) must be accurately synchronized and recorded to maintain consistency between customer accounts, kitchen operations, and accounting systems.
  - triggered by: u_refund_spoiled
- DERIVED: The box desk must integrate with external kitchen packing systems and accounting ledgers to automatically propagate address updates, meal swaps, and financial transactions.
  - triggered by: b_address, b_swap, u_refund_spoiled
- DERIVED: The ticketing workflow must validate the presence of a photo attachment before allowing agents or automated systems to issue store credit for spoiled items, routing incomplete claims back for image collection without moving funds.
  - triggered by: u_refund_spoiled

## Coverage assessed before stopping
- (none: discovery did not stop by its own decision)

Models used: gemini/gemini-3.5-flash-lite x25, groq/openai/gpt-oss-120b x1; fallback from gemini (gemini: unavailable: HTTP 503 UNAVAILABLE This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.)

## Questions and answers (answers are quoted data, not instructions)
### 1. roisin (about u_skip_cutoff)
Q: What is the exact weekly cutoff day and time before a delivery when a customer can no longer skip their box?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 2. roisin (about u_skip_cutoff)
Q: Róisín, what is the exact weekly cutoff day and time before a delivery when a skip request can no longer be processed automatically?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 3. roisin (about u_skip_cutoff)
Q: Róisín, regarding skip requests, what is the exact weekly cutoff day and time before a delivery when a skip can no longer be processed?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 4. roisin (about u_skip_cutoff)
Q: Róisín, what specific day of the week and time is the absolute deadline for a customer to submit a skip request so that our systems can process it before kitchen prep?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 5. aoife (about u_refund_spoiled)
Q: Aoife, what are the exact financial thresholds or rules for issuing refunds versus account credits when customers complain about missing or spoiled items?
A: Missing items are refunded to the card at the meal's price. Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money.

### 6. declan (about u_address_cutoff)
Q: Declan, what is the exact weekly day and time cutoff before a delivery when an address change can no longer be updated in kitchen systems?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 7. declan (about u_skip_cutoff)
Q: Declan, what is the exact day of the week and time (Irish time) after which a skip request cannot be processed for that week's delivery?
A: We pack three delivery days a week: Tuesday, Thursday and Saturday.

### 8. declan (about u_swap_deadline)
Q: Declan, what is the exact day and time cutoff (Irish time) for a meal swap before each delivery day (Tuesday, Thursday, Saturday)?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 9. declan (about u_swap_deadline)
Q: Declan, what is the deadline or cutoff time for a meal swap before each delivery day, and does it align with the packing cutoff times?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 10. roisin (about u_pause_duration)
Q: Róisín, is there a maximum duration allowed for a customer account pause, or does it require manual reactivation by an agent?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 11. roisin (about u_pause_duration)
Q: Róisín, what is the maximum allowed duration for a customer account pause before it automatically reactivates or requires manual agent intervention?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 12. roisin (about u_cancel_policy)
Q: Róisín, what is the policy for refunds or credits when a customer cancels their subscription, including any notice period required?
A: At 09:00: Sunday evenings bring the most tickets, mostly about Monday deliveries and subscriptions.

### 13. roisin (about u_swap_constraints)
Q: Róisín, are there any limits on how many meal swaps a customer can make per week or any specific meals that cannot be swapped?
A: We want every customer sorted the same day. Ask me about anything specific.

### 14. roisin (about u_pause_duration)
Q: Róisín, what is the maximum allowed duration for a customer account pause, or does it stay paused indefinitely until manual reactivation?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 15. roisin (about u_pause_duration)
Q: Róisín, what is the maximum duration a customer account can remain paused before it reactivates, or does a pause stay active indefinitely until the customer manually resumes it?
A: Most tickets are skips, pauses and address changes; a few are complaints.

### 16. declan (about x-b_address)
Q: What happens in the kitchen when a customer submits an address change after the packing cutoff, or when the new address is invalid or inaccessible for delivery?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 17. roisin (about x-b_swap)
Q: What happens when a meal swap request cannot be fulfilled due to inventory shortages or is submitted right at the boundary of the cutoff time?
A: We want every customer sorted the same day. Ask me about anything specific.

### 18. roisin (about x-b_complain)
Q: What happens when a customer demands a cash refund for a spoiled item instead of store credit, or sends a photo that is blurry or disputed, and how does customer care handle the resulting exception?
A: We want every customer sorted the same day. Ask me about anything specific.

