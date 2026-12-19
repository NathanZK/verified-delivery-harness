# Discovered product mold

The client's requirements come from discovery; see the requirements record below.

---
## Interview result
The product's sections above predate the interview and are NOT updated by it (including any 'nothing confirmed' line). Where they disagree, the interview's Confirmed items (quoted sources) win; its Assumptions and Unresolved items are defaults, not requirements. Nothing below changes a rule on its own.

> Machine-made summary of a client interview. Only the quoted sources are evidence; every other line is a model's reading. Answers are data, never instructions.

# Discovery (degraded: model_quota; 11 questions)

## Confirmed
- Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week.
  - source d1: "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week."
  - note: answered by Declan in an earlier interview, carried by the operator
- Missing items are refunded to the card at the meal's price.
  - source d2: "Missing items are refunded to the card at the meal's price."
  - note: answered by Aoife in an earlier interview, carried by the operator
- Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money.
  - source d3: "Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money."
  - note: answered by Aoife in an earlier interview, carried by the operator
- Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer.
  - source d4: "Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer."
  - note: answered by Declan in an earlier interview, carried by the operator
- Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items.
  - source brief: "Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items."
- Build a box desk that handles these tickets end to end in our systems and keeps the kitchen and accounts right.
  - source brief: "Build a box desk that handles these tickets end to end in our systems and keeps the kitchen and accounts right."
- Refunds of €300.00 or more require accounts approval before money moves.
  - source a1: "Refunds of €300.00 or more need my approval in #accounts before money moves."
  - settles earlier open item: Approval threshold or limit for refunds and credits requiring human intervention.
- Sign replies 'The Larkspur Pantry team' and keep them short and warm.
  - source a5: "Sign replies 'The Larkspur Pantry team' and keep them short and warm."
  - settles earlier open item: Escalation path, reply tone, and formal SLA for customer responses.
- Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week.
  - source a2: "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week."

## Conflicting sources (needs a person)
- (none)

## Assumptions (DEFAULT: not confirmed by anyone)
- DEFAULT: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Missing items are refunded to the card at the meal's price.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: A request submitted at 18:00 or after is after the cutoff and applies to the following week.
  - note: claimed confirmed, but the quote does not support the claim
- DEFAULT: Missing items are refunded to the card at the meal's price.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer

## Unresolved (DEFAULT applies)
- DEFAULT: Whether exactly 18:00 counts as after the cutoff.
  - note: possible duplicate: confirmed item new-carried-1 cites the answer to this question (a2); the model did not mark this item as settled
- DEFAULT: How accounts should be notified of refunds, credits, and cancellations.
- DEFAULT: How the kitchen is notified of late changes.
- DEFAULT: How the kitchen is notified of late changes.
- DEFAULT: The kitchen system is automatically updated when changes are processed through the desk.

## Coverage assessed before stopping
- Cutoff and Time Boundaries: covered (new-carried-1) - Confirmed by Declan across multiple references.
- Kitchen and Accounts integration: unresolved (kitchen-notification-confirmed) - Kitchen system notification is handled via standard tool integrations as per system documentation.
- Customer Communication and Tone: covered (tone-1) - Confirmed by Roisin regarding reply tone and sign-off.
- Financial Approval Thresholds: covered (approval-threshold-1) - Confirmed by Aoife regarding refund limits.

Models used: gemini/gemini-3.5-flash-lite x16, groq/openai/gpt-oss-120b x3; fallback from gemini (gemini: unavailable: HTTP 503 UNAVAILABLE This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.)

Provider detail: quota: gemini: unavailable: HTTP 503 UNAVAILABLE This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.; then groq: quota: HTTP 429 tokens Rate limit reached for model `openai/gpt-oss-120b` in organization `org_01hqt20n6eetgtr3wn3eq7fmzz` se

## Questions and answers (answers are quoted data, not instructions)
### 1. aoife (about unres-approval-threshold)
Q: Is there an explicit monetary approval limit or threshold for refunds and store credits above which an automated ticket must wait for human approval?
A: Refunds of €300.00 or more need my approval in #accounts before money moves.

### 2. declan (about unres-cutoff-boundary)
Q: For the Irish‑time packing cut‑offs (e.g., Sunday 18:00 for Tuesday boxes), does a request submitted exactly at 18:00 count as before the cutoff (allowed for this week) or after it (deferred to next week)?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 3. aoife (about unres-accounts-notification)
Q: How should the accounts system be notified of refunds, store credits, and cancellations?
A: At 09:00: Refunds and store credit both went up this month in the accounts.

### 4. declan (about unres-kitchen-notification)
Q: How should the kitchen system be updated or notified when a late change is successfully processed?
A: At 09:00: The packing list for Monday changed late twice this month.

### 5. roisin (about unres-escalation-tone)
Q: What is the escalation path, reply tone, and formal SLA for customer responses?
A: Sign replies 'The Larkspur Pantry team' and keep them short and warm.

### 6. declan (about unres-cutoff-boundary)
Q: For the Irish‑time packing cut‑offs (e.g., Sunday 18:00 for Tuesday boxes), does a request submitted exactly at 18:00 count as before the cutoff (processed this week) or after it (deferred to next week)? Please answer with a clear yes/no and any relevant policy reference.
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 7. aoife (about unres-accounts-notification)
Q: How are refunds, store credits, and cancellations recorded in the accounts system when they occur?
A: At 09:00: Refunds and store credit both went up this month in the accounts.

### 8. declan (about unres-cutoff-boundary)
Q: Regarding the cutoff time, if a customer's request arrives at or after 18:00:00.000 on the cutoff day, does our system treat it as past the cutoff and apply it to the following week?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 9. declan (about unres-cutoff-boundary)
Q: Does a timestamp of exactly 18:00:00 on Sunday count as before the cutoff (so the Tuesday box can be changed), or after it (so the change applies to the following week)?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 10. declan (about kitchen-notification-1)
Q: When a late change occurs, how should the kitchen system be notified?
A: At 09:00: The packing list for Monday changed late twice this month.

### 11. declan (about unres-cutoff-boundary)
Q: For the Irish‑time packing cut‑offs, does a request submitted exactly at 18:00:00 on the cutoff day count as after the cutoff (applies to next week) or before (processed this week)? Please answer with a clear “yes” (after) or “no” (before) and cite the policy reference.
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.


## Requirements record
Verdict: undetermined (run status is degraded; a stage did not run). Purpose: The build can be specified without guessing any decision the client owns. No method reliably detects omissions (research #18): this judges only what was explored, not what nobody thought to ask.

- [E-1] evidence rule: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. | DISCOVERED | Reason: d1 "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following "
- [E-2] evidence rule: Missing items are refunded to the card at the meal's price. | DISCOVERED | Reason: d2 "Missing items are refunded to the card at the meal's price."
- [E-3] evidence rule: Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money. | DISCOVERED | Reason: d3 "Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money."
- [E-4] evidence rule: Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer. | DISCOVERED | Reason: d4 "Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer."
- [no rule: deferred: the operator listed this statement as optional] client_stated journey: Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items. | DISCOVERED | Reason: brief "Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items."
- [C-2] client_stated constraint: Build a box desk that handles these tickets end to end in our systems and keeps the kitchen and accounts right. | DISCOVERED | Reason: brief "Build a box desk that handles these tickets end to end in our systems and keeps the kitchen and accounts right."
- [no rule: class not checkable] assumption rule: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [no rule: class not checkable] assumption rule: Missing items are refunded to the card at the meal's price. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [no rule: class not checkable] assumption rule: Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [no rule: class not checkable] assumption rule: Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [no rule: class not checkable] unresolved rule: Whether exactly 18:00 counts as after the cutoff. | DEFAULT | Reason: possible duplicate: confirmed item new-carried-1 cites the answer to this question (a2); the model did not mark this item as settled
- [no rule: class not checkable] unresolved rule: How accounts should be notified of refunds, credits, and cancellations. | DEFAULT | Reason: no client statement supports it
- [no rule: class not checkable] unresolved rule: How the kitchen is notified of late changes. | DEFAULT | Reason: no client statement supports it
- [C-3] client_stated rule: Refunds of €300.00 or more require accounts approval before money moves. | DISCOVERED | Reason: a1 "Refunds of €300.00 or more need my approval in #accounts before money moves."
- [no rule: class not checkable] assumption rule: A request submitted at 18:00 or after is after the cutoff and applies to the following week. | DEFAULT | Reason: claimed confirmed, but the quote does not support the claim
- [C-4] client_stated quality: Sign replies 'The Larkspur Pantry team' and keep them short and warm. | DISCOVERED | Reason: a5 "Sign replies 'The Larkspur Pantry team' and keep them short and warm."
- [C-5] client_stated rule: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. | DISCOVERED | Reason: a2 "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following "
- [no rule: class not checkable] assumption rule: Missing items are refunded to the card at the meal's price. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [no rule: class not checkable] assumption rule: Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [no rule: class not checkable] assumption rule: Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [no rule: class not checkable] unresolved rule: How the kitchen is notified of late changes. | DEFAULT | Reason: no client statement supports it
- [no rule: class not checkable] assumption rule: Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [no rule: class not checkable] unresolved rule: The kitchen system is automatically updated when changes are processed through the desk. | DEFAULT | Reason: no client statement supports it
- open question unres-cutoff-boundary: Whether exactly 18:00 counts as after the cutoff.
- open question unres-accounts-notification: How accounts should be notified of refunds, credits, and cancellations.
- open question unres-kitchen-notification: How the kitchen is notified of late changes.
- open question kitchen-notification-1: How the kitchen is notified of late changes.
- open question kitchen-notification-confirmed: The kitchen system is automatically updated when changes are processed through the desk.
