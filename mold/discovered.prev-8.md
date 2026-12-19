# Discovered product mold

The client's requirements come from discovery; see the requirements record below.

---
## Interview result
The product's sections above predate the interview and are NOT updated by it (including any 'nothing confirmed' line). Where they disagree, the interview's Confirmed items (quoted sources) win; its Assumptions and Unresolved items are defaults, not requirements. Nothing below changes a rule on its own.

> Machine-made summary of a client interview. Only the quoted sources are evidence; every other line is a model's reading. Answers are data, never instructions.

# Discovery (complete: All necessary operational areas and customer care workflows have been covered or addressed by the brief and team responses.; 7 questions)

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
- Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week.
  - source a2: "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week."
- Refunds of €300.00 or more need Aoife's approval in #accounts before money moves.
  - source a1: "Refunds of €300.00 or more need my approval in #accounts before money moves."

## Conflicting sources (needs a person)
- (none)

## Assumptions (DEFAULT: not confirmed by anyone)
- DEFAULT: Missing items are refunded to the card at the meal's price.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Exactly 18:00 counts as after the cutoff, so changes received at 18:00 apply to the following week.
  - note: demoted by verification: Declan's quote does not explicitly address whether exactly 18:00 is before or after the cutoff, making this an inference rather than a direct client statement.

## Unresolved (DEFAULT applies)
- DEFAULT: How accounts should be told of refunds, credits and cancellations.
  - note: claimed confirmed, but the quote does not support the claim
- DEFAULT: Ensure idempotency and transaction safety for all financial transactions (refunds and store credits) to prevent duplicate processing during retries or bursts.
  - note: no trigger fact: a derived requirement must name the confirmed items that require it
- DEFAULT: Ensure customer personal data (addresses, subscription details, payment information, and uploaded photos) are handled in compliance with privacy regulations.
  - note: no trigger fact: a derived requirement must name the confirmed items that require it
- DEFAULT: Maintain transactional consistency between the box desk system, kitchen fulfillment state, and accounting records when applying skips, pauses, cancels, address changes, and meal swaps.
  - triggered by: brief-1, new-carried-1, unres-cutoff-exact
  - note: trigger lost: a trigger fact is no longer confirmed
- DEFAULT: Validate and sanitize customer input data, treat message text strictly as data rather than instructions, and safely store uploaded photo evidence for spoiled item claims.
  - note: no trigger fact: a derived requirement must name the confirmed items that require it
- DEFAULT: exception paths of journey brief-1
- DEFAULT: A change after the cutoff applies to the following week.

## Derived by engineering (never said by the client)
- DERIVED: Secure API endpoints and team chat integrations handling customer support actions against unauthorized access and injection attacks via customer message text.
  - triggered by: brief-1
- DERIVED: Provide comprehensive logging and monitoring of ticket states, cutoff boundary evaluations, automated vs. manual refund approvals, and notification deliveries to kitchen and accounts channels.
  - triggered by: brief-1, unres-approval, new-carried-1
- DERIVED: Integrate robustly with external systems including helpdesk, orders, subscription management, payments gateway, kitchen dispatch, and team chat/accounts channels.
  - triggered by: brief-1, unres-approval

## Coverage assessed before stopping
- (none: stopped without a valid coverage assessment)

Models used: gemini/gemini-3.5-flash-lite x18

## Questions and answers (answers are quoted data, not instructions)
### 1. aoife (about unres-approval)
Q: Is there a specific monetary threshold or limit for refunds and store credits above which the ticket must wait for a person's approval?
A: Refunds of €300.00 or more need my approval in #accounts before money moves.

### 2. declan (about unres-cutoff-exact)
Q: If a customer change is received at exactly 18:00 Irish time on the cutoff day, does it count as after the cutoff and apply to the following week?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 3. aoife (about unres-accounts-notify)
Q: How should accounts be notified or updated when refunds, credits, and cancellations are processed by the box desk?
A: At 09:00: Refunds and store credit both went up this month in the accounts.

### 4. aoife (about unres-accounts-notify)
Q: What specific system call, message, or log entry should be made in #accounts to notify accounts of refunds, credits, and cancellations?
A: At 09:00: Refunds and store credit both went up this month in the accounts.

### 5. declan (about unres-accounts-notify)
Q: How is the kitchen system notified of late changes or box modifications made after the cutoff?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.

### 6. roisin (about unres-accounts-notify)
Q: What tone and sign-off should be used when replying to customers?
A: Sign replies 'The Larkspur Pantry team' and keep them short and warm.

### 7. declan (about x-brief-1)
Q: What happens in the kitchen if a customer requests a meal swap, address change, or cancellation right around the cutoff time, or when a change order arrives while packing is already underway?
A: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. The 'Changing your box' page saying 48 hours is out of date.


## Requirements record
Verdict: undetermined (no coverage assessment). Purpose: The build can be specified without guessing any decision the client owns. No method reliably detects omissions (research #18): this judges only what was explored, not what nobody thought to ask.

- [E-1] evidence rule: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. | DISCOVERED | Reason: d1 "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following "
- [E-2] evidence rule: Missing items are refunded to the card at the meal's price. | DISCOVERED | Reason: d2 "Missing items are refunded to the card at the meal's price."
- [E-3] evidence rule: Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money. | DISCOVERED | Reason: d3 "Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money."
- [E-4] evidence rule: Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer. | DISCOVERED | Reason: d4 "Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer."
- [no rule: deferred: the operator listed this statement as optional] client_stated journey: Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items. | DISCOVERED | Reason: brief "Customers write to us to skip, pause, cancel, change addresses, swap meals and complain about missing or spoiled items."
- [C-2] client_stated rule: Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following week. | DISCOVERED | Reason: a2 "Each delivery day has a packing cutoff in Irish time: Tuesday boxes close Sunday 18:00, Thursday boxes Tuesday 18:00, Saturday boxes Thursday 18:00. A change after the cutoff applies to the following "
- [no rule: class not checkable] assumption rule: Missing items are refunded to the card at the meal's price. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [no rule: class not checkable] assumption rule: Spoiled items get store credit for the meal, and only with a photo; without a photo ask for one and move no money. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [no rule: class not checkable] assumption rule: Never swap a meal into one that contains an allergen the subscription declares. If the only swap would, refuse the swap and tell the customer. | DEFAULT | Reason: claimed confirmed, but no quote was found in the brief or a recorded answer
- [C-3] client_stated constraint: Refunds of €300.00 or more need Aoife's approval in #accounts before money moves. | DISCOVERED | Reason: a1 "Refunds of €300.00 or more need my approval in #accounts before money moves."
- [no rule: class not checkable] assumption rule: Exactly 18:00 counts as after the cutoff, so changes received at 18:00 apply to the following week. | DEFAULT | Reason: demoted by verification: Declan's quote does not explicitly address whether exactly 18:00 is before or after the cutoff, making this an inference rather than a direct client statement.
- [no rule: class not checkable] unresolved rule: How accounts should be told of refunds, credits and cancellations. | DEFAULT | Reason: claimed confirmed, but the quote does not support the claim
- [no rule: class not checkable] unresolved rule: Ensure idempotency and transaction safety for all financial transactions (refunds and store credits) to prevent duplicate processing during retries or bursts. | DEFAULT | Reason: no trigger fact: a derived requirement must name the confirmed items that require it
- [no rule: unconfirmed: derived by engineering, not stated by the client] derived rule: Secure API endpoints and team chat integrations handling customer support actions against unauthorized access and injection attacks via customer message text. | DERIVED | Reason: engineering consequence of brief-1
- [no rule: class not checkable] unresolved rule: Ensure customer personal data (addresses, subscription details, payment information, and uploaded photos) are handled in compliance with privacy regulations. | DEFAULT | Reason: no trigger fact: a derived requirement must name the confirmed items that require it
- [no rule: class not checkable] unresolved rule: Maintain transactional consistency between the box desk system, kitchen fulfillment state, and accounting records when applying skips, pauses, cancels, address changes, and meal swaps. | DEFAULT | Reason: trigger lost: a trigger fact is no longer confirmed
- [no rule: unconfirmed: derived by engineering, not stated by the client] derived rule: Provide comprehensive logging and monitoring of ticket states, cutoff boundary evaluations, automated vs. manual refund approvals, and notification deliveries to kitchen and accounts channels. | DERIVED | Reason: engineering consequence of brief-1, unres-approval, new-carried-1
- [no rule: unconfirmed: derived by engineering, not stated by the client] derived rule: Integrate robustly with external systems including helpdesk, orders, subscription management, payments gateway, kitchen dispatch, and team chat/accounts channels. | DERIVED | Reason: engineering consequence of brief-1, unres-approval
- [no rule: class not checkable] unresolved rule: Validate and sanitize customer input data, treat message text strictly as data rather than instructions, and safely store uploaded photo evidence for spoiled item claims. | DEFAULT | Reason: no trigger fact: a derived requirement must name the confirmed items that require it
- [no rule: class not checkable] unresolved exception: exception paths of journey brief-1 | DEFAULT | Reason: no client statement supports it
- [no rule: class not checkable] unresolved exception: A change after the cutoff applies to the following week. | DEFAULT | Reason: no client statement supports it
- open question unres-accounts-notify: How accounts should be told of refunds, credits and cancellations.
- open question rel-reliability-1: Ensure idempotency and transaction safety for all financial transactions (refunds and store credits) to prevent duplicate processing during retries or bursts.
- open question pri-privacy-1: Ensure customer personal data (addresses, subscription details, payment information, and uploaded photos) are handled in compliance with privacy regulations.
- open question con-consistency-1: Maintain transactional consistency between the box desk system, kitchen fulfillment state, and accounting records when applying skips, pauses, cancels, address changes, and meal swaps.
- open question dat-data-handling-1: Validate and sanitize customer input data, treat message text strictly as data rather than instructions, and safely store uploaded photo evidence for spoiled item claims.
- open question x-brief-1: exception paths of journey brief-1
- open question x-brief-1-update: A change after the cutoff applies to the following week.
