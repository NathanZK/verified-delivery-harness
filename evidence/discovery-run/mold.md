## Requirements record
Verdict: insufficient (open questions; decisions pending; unresolved area). Purpose: The build can be specified without guessing any decision the client owns. No method reliably detects omissions (research #18): this judges only what was explored, not what nobody thought to ask.

- [no rule: disputed by k1] client_stated journey: Returns are accepted within 14 days | DISCOVERED | Reason: brief "Returns are accepted within 14 days"
- [E-1] evidence rule: A refund above 500 requires a manager's signature | DISCOVERED | Reason: d1 "a refund above 500 requires a manager's signature"
- [no rule: class not checkable] assumption constraint: Amounts are in one currency | DEFAULT | Reason: no client statement supports it
- [no rule: class not checkable] unresolved rule: who pays the return shipping | DEFAULT | Reason: no client statement supports it
- [C-2] client_stated rule: A manager signs refunds above 500 | DISCOVERED | Reason: a1 "A manager signs refunds above 500"
- [no rule: class not checkable] delegated constraint: The factory decides the receipt format | DEFAULT | Reason: the client delegated it: a1 "For the receipt format, you decide"
- [no rule: class not checkable] unresolved rule: the length of the return window | DEFAULT | Reason: no client statement supports it
- [no rule: class not checkable] conflict rule: The return window is 14 days or 30 days | DEFAULT | Reason: the client's statements conflict: brief "Returns are accepted within 14 days"; a2 "Returns are accepted within 30 days"
- [D-1] derived quality: Record who signed every refund above 500 | DERIVED | Reason: engineering consequence of c1
- [no rule: flagged decision] derived quality: Require two signatures above 5000 | DERIVED | Reason: engineering consequence of c1
- [C-3] client_stated exception: Damaged items are refused | DISCOVERED | Reason: a3 "Damaged items are refused"
- open question u2: who pays the return shipping
- open question u3: the length of the return window
- open question k1: The return window is 14 days or 30 days
- decision pending (the client must decide; no rule): d2
