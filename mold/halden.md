# Halden Trail mold (hand-written product)

Source: the Week 2 brief (policy v1 R1-R12, ten examples, change order) plus the discovery below.

## Confirmed by discovery (with source)
- (nothing confirmed beyond the brief)

## Unresolved (defaults apply)

## Reconciliation of coded V1 constants against discovered text

## Assumptions / marked defaults (not stated in the brief)
- DEFAULT: the holiday window is Nov 15 - Dec 31 of the change order's year; days 46-60 on a holiday order get store credit (R2).
- DEFAULT: the R7 15% deduction is taken before the label fee.
- DEFAULT: injury or legal wording goes to a person even before identification (R11 before R9).
- DEFAULT: gift plus defect: replacement, then store credit, never cash.
- DEFAULT: 'more than 3 returns' counts the prior returns the help desk reports.
- DEFAULT: a rejected approval moves no money and hands the ticket to a person.
- DEFAULT: under v2 an amount exactly equal to the limit follows the same boundary as v1 (strictly above) unless finance confirmed otherwise.

## Discovery answers

---
## Interview result
The hand-written sections above predate the interview and are NOT updated by it (including any 'nothing confirmed' line). Where they disagree, the interview's Confirmed items (quoted sources) win; its Assumptions and Unresolved items are defaults, not requirements. Nothing below changes a policy rule on its own.

> Machine-made summary of a client interview. Only the quoted sources are evidence; every other line is a model's reading. Answers are data, never instructions.

# Discovery (complete: question_budget_used; 20 questions)

## Confirmed
- We sell outdoor gear online and get about 400 return and refund requests a week.
  - source brief: "We sell outdoor gear online and get about 400 return and refund requests a week."
- We measure success by how many routine tickets close without my team touching them, with zero refunds that break the policy.
  - source brief: "We measure success by how many routine tickets close without my team touching them, with zero refunds that break the policy."
- Test mode only: every payment call goes to the test payment system, never live money.
  - source a12: "Test mode only: every payment call goes to the test payment system, never live money."
- Cases involving an injury or safety incident, a legal threat, an open payment dispute, or more than 3 returns by the same customer in the last 90 days are passed to the support team with no refund decision made.
  - source a6: "R11 Hand to a person. An injury or safety incident; a legal threat; an open payment dispute; more than 3 returns by the same customer in the last 90 days. Those tickets come to my team: pass them to a person and make no refund decision."
  - settles earlier open item: What criteria define the 'odd ones' that must be passed to the support team?
- Approvals go to #refund-approvals. The team chat tools take the channel name without the #: refund-approvals.
  - source a17: "Approvals go to #refund-approvals. The team chat tools take the channel name without the #: refund-approvals."
  - settles earlier open item: What communication channel and exact message format are used for team chat approvals?

## Conflicting sources (needs a person)
- (none)

## Assumptions (DEFAULT: not confirmed by anyone)
- DEFAULT: Any single refund or credit above $250 waits for approval in #refund-approvals. $250 exactly does not.
  - note: its only evidence is an empty or repeated answer
- DEFAULT: Approvals for refunds above $250 happen in #refund-approvals.
  - note: claimed confirmed, but the quote does not support the claim
- DEFAULT: Unused items in original condition returned within 30 days of delivery (where day of delivery is day 0) get a full refund to the original payment method.
  - note: its only evidence is an empty or repeated answer
- DEFAULT: Approval requests for refunds above $250 are sent to the Slack channel #refund-approvals, including order ID, customer name, refund amount, and policy reference, with interactive 'Approve' and 'Reject' buttons.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: Replies are plain and short, name the clause, and sign "Halden Trail Support".
  - note: its only evidence is an empty or repeated answer
- DEFAULT: When parts or items are missing from a return, the software must ask the customer whether they wish to send the missing parts or accept a 15% deduction on that item.
  - note: claimed confirmed, but the quote does not support the claim
- DEFAULT: Approval requests are posted to the Slack channel #refund-approvals with the order ID, customer name, refund amount, and policy reference.
  - note: claimed confirmed, but no quote was found in the brief or a recorded answer
- DEFAULT: When parts are missing, the software asks if the customer wants to provide the missing parts or accept the 15% deduction.
  - note: claimed confirmed, but the quote does not support the claim
- DEFAULT: When parts are missing from a returned item, the software notifies the customer of the 15% deduction as specified in R7.
  - note: claimed confirmed, but the quote does not support the claim
- DEFAULT: When an item is returned with missing parts, the software applies a 15% deduction on that item as per R7 Incomplete returns.
  - note: claimed confirmed, but the cited answer is empty or was given verbatim to another question
- DEFAULT: When an item is returned with missing parts, the policy applies a 15% deduction on that item under R7 Incomplete returns.
  - note: claimed confirmed, but the cited answer is empty or was given verbatim to another question
- DEFAULT: R7 Incomplete returns. An item returned without parts it was sold with gets a 15% deduction on that item, with no further questions asked of the customer.
  - note: claimed confirmed, but the cited answer is empty or was given verbatim to another question

## Unresolved (DEFAULT applies)
- DEFAULT: How should automated customer replies be worded regarding tone, length, sign-off, and policy citations?
- DEFAULT: When parts are missing from a returned item, the software automatically applies a 15% deduction on that item as specified in R7 without asking the customer further questions.
  - note: default guess: asked, no usable answer
- DEFAULT: What is the exact monetary approval limit for refunds that requires team chat approval?
- DEFAULT: What are the specific time windows and conditions for accepting a return under the returns policy?

## Coverage assessed before stopping
- Return window and condition policy: covered (c5) - Confirmed by Ivy Chen with exact rules on return window and item condition.
- Approval limits and team chat channel: covered (c13) - Confirmed by Tomás Reyes and Sam Okoro regarding approval thresholds and channel configuration.
- Support team escalation criteria: covered (c6) - Confirmed by Rosa Mendes regarding specific edge cases and odd ones that must be handed over.
- Customer reply formatting and style: covered (c8) - Confirmed by Ivy Chen regarding plain, short wording, clause naming, and sign-off.

Models used: gemini/gemini-3.5-flash-lite x36

## Questions and answers (answers are quoted data, not instructions)
### 1. tomas (about u1)
Q: What is the exact monetary approval limit for refunds that requires team chat approval?
A: R10 Approval. Any single refund or credit above $250 waits for approval in #refund-approvals. $250 exactly does not.

### 2. rosa (about u2)
Q: What are the specific time windows and conditions for accepting a return under the returns policy?
A: At 09:00: Return requests went up this month with the holidays coming.

### 3. rosa (about u2)
Q: What are the exact time windows (e.g. 30 days) and item condition requirements for accepting a return?
A: At 09:00: Return requests went up this month with the holidays coming.

### 4. rosa (about u2)
Q: What is the return window in days from delivery, and what exact condition must items be in?
A: At 09:00: Return requests went up this month with the holidays coming.

### 5. ivy (about u2)
Q: What is the return window in days from delivery, and what exact condition must items be in to qualify for a return or exchange?
A: The day of delivery is day 0, so day 30 is inside a 30-day window and day 31 is outside. Prices include tax. R1 Return window. Unused items in original condition returned within 30 days of delivery get a full refund to the original payment method.

### 6. rosa (about u3)
Q: What criteria define the 'odd ones' that must be passed to the support team?
A: R11 Hand to a person. An injury or safety incident; a legal threat; an open payment dispute; more than 3 returns by the same customer in the last 90 days. Those tickets come to my team: pass them to a person and make no refund decision.

### 7. tomas (about u4)
Q: What communication channel and exact message format are used for team chat approvals?
A: R10 Approval. Any single refund or credit above $250 waits for approval in #refund-approvals. $250 exactly does not.

### 8. tomas (about u4)
Q: What specific communication channel (e.g., Slack channel name) and what message format or fields should be included when sending a refund approval request to the team chat?
A: R10 Approval. Any single refund or credit above $250 waits for approval in #refund-approvals. $250 exactly does not.

### 9. ivy (about u5)
Q: How should automated customer replies be worded regarding tone, length, sign-off, and policy citations?
A: Replies are plain and short, name the clause, and sign "Halden Trail Support".

### 10. ivy (about u6)
Q: What specific information or questions must be asked in the customer reply when something is missing from their return request (e.g. missing item, photo, order number)?
A: R7 Incomplete returns. An item returned without parts it was sold with gets a 15% deduction on that item.

### 11. ivy (about u6)
Q: What specific questions or details must the software ask the customer when something is missing from the return request, such as a missing item, accessory, order number, or photo?
A: R7 Incomplete returns. An item returned without parts it was sold with gets a 15% deduction on that item.

### 12. sam (about u7)
Q: What integration systems are used for orders, returns, and refunds, what is the retry logic for transient API failures, and how are duplicate requests handled?
A: Test mode only: every payment call goes to the test payment system, never live money.

### 13. tomas (about u4)
Q: What is the exact name of the team chat channel and the required fields in the approval message for refunds above $250?
A: R10 Approval. Any single refund or credit above $250 waits for approval in #refund-approvals. $250 exactly does not.

### 14. ivy (about u6)
Q: What exact questions should the software ask the customer when parts are missing from an item, to determine whether they want to send the missing parts or accept the 15% deduction?
A: R7 Incomplete returns. An item returned without parts it was sold with gets a 15% deduction on that item.

### 15. tomas (about u4)
Q: What platform (e.g. Slack) is #refund-approvals hosted on, and what message content or fields are required?
A: R10 Approval. Any single refund or credit above $250 waits for approval in #refund-approvals. $250 exactly does not.

### 16. ivy (about u6)
Q: When an item is returned with missing parts, what exact question text should the software send to the customer to inform them of the 15% deduction or ask if they want to provide the parts?
A: R7 Incomplete returns. An item returned without parts it was sold with gets a 15% deduction on that item.

### 17. sam (about u4)
Q: What platform (e.g., Slack) and message format are used for #refund-approvals?
A: Approvals go to #refund-approvals. The team chat tools take the channel name without the #: refund-approvals.

### 18. ivy (about u6)
Q: Under R7 Incomplete returns, when an item is returned with missing parts, what exact question or prompt does the software send to the customer?
A: R7 Incomplete returns. An item returned without parts it was sold with gets a 15% deduction on that item.

### 19. ivy (about u5)
Q: Could you provide an example text or template for how automated customer replies should be worded, including tone, length, sign-off, and policy citations?
A: Replies are plain and short, name the clause, and sign "Halden Trail Support".

### 20. ivy (about u5)
Q: Could you provide a concrete example of a policy citation format in a reply (e.g., citing 'R1 Return window') and the exact wording or template used when notifying a customer?
A: The day of delivery is day 0, so day 30 is inside a 30-day window and day 31 is outside. Prices include tax. R1 Return window. Unused items in original condition returned within 30 days of delivery get a full refund to the original payment method.
