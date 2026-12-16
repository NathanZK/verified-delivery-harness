"""Deterministic fact extraction from untrusted customer text.

Output is booleans and enums only. No amounts, dates or limits ever come from text. Anything
unclear stays "unknown" so the desk asks or escalates rather than guessing.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_UNUSED = re.compile(r"\b(unused|unworn|never (been )?(used|worn|opened)|tags? (are |is )?(still )?(on|attached)|still in (the |its )?(box|bag|package|packaging)|still boxed|"
                     r"unopened|brand new|original condition|new condition|haven'?t (used|worn))\b", re.I)
_USED = re.compile(r"\b(i (have )?(wore|worn|used)|wore (it|them)|used (it|them)|worn (it|them)|washed|muddy|"
                   r"(it|they) (is|are|was|were) (used|worn))\b", re.I)
# Not clearly unused, not clearly used: a stated "unused" with these is not trusted, so the desk asks instead of paying or declining
_DOUBT = re.compile(r"\b(tags? (are |were |is |was )?(removed|off|cut)|(removed|cut off|took off) the tags?|opened (it|them|the))\b", re.I)
_NEG_USED = re.compile(r"\b(haven'?t|have not|never|didn'?t|did not|not|hasn'?t|has not)\s+(been\s+)?(used|worn|wore|use|wear|opened)\b", re.I)
_NEG_DEFECT = re.compile(r"\b(not|nothing|isn'?t|aren'?t|wasn'?t|weren'?t|never|no|without)\W+(?:\w+\W+){0,2}(broken|broke|damaged|defective|cracked|faulty|torn|ripped|split|bent|holes?|unusable)\b", re.I)
_INJURY = re.compile(r"\b(burn(ed|t)?|injur(y|ed)|hurt|hospital|bleed(ing)?|stitches|poison(ed)?|flared up|caught fire|"
                     r"on fire|explod(ed|ion)|allergic reaction|er visit)\b", re.I)
_LEGAL = re.compile(r"\b(lawyer|attorney|sue|suing|lawsuit|legal action|solicitor|court)\b", re.I)
_DEFECT = re.compile(r"\b(defect(ive)?|crack(ed)?|broke(n)?|torn|ripped|leak(s|ed|ing)?|doesn'?t work|stopped working|"
                     r"faulty|malfunction|snapped|shattered|zipper (broke|failed)|arrived damaged|damaged on arrival|unusable|"
                     r"(came|fell|falling) apart|(?<!hell-)bent|holes?|"
                     # "split" as damage, never a split shipment / payment / order / bill
                     r"split(s|ting)?(?!\W+(?:\w+\W+)?(shipment|payment|delivery|order|bill|cost|refund|between|into|in two)))\b", re.I)
# Halden's error only (R5). "wrong size" / "wrong colour" alone is the customer's choice, like E1's "too big"; "sent me the wrong size" is not.
_WRONG = re.compile(r"\bwrong (item|product)\b|not what i ordered|\b(sent|shipped) (me |us )?(the |a )?wrong\b|\b(received|got) the wrong (item|product|one)\b", re.I)
_PARTS = re.compile(r"\b(missing|without|lost|no longer have)\b.{0,25}\b(part|parts|piece|pieces|lid|cap|strap|pole|poles|"
                    r"stakes?|sack|bag|case|charger|cable|manual|cover)\b", re.I)
_ORDER = re.compile(r"(?:order\s*(?:number|no\.?|#)?\s*[:#]?\s*|#)([A-Z]{0,4}-?\d{3,}[A-Z0-9-]*)", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_REFUND = re.compile(r"\b(money back|refund|cash back|my money)\b", re.I)
_CREDIT = re.compile(r"\bstore credit\b|\bcredit\b", re.I)
_EXCH = re.compile(r"\b(exchange|swap)\b", re.I)
_DECL_REPL = re.compile(r"(don'?t|do not) want (a |the )?replacement|no (thanks|thank you),? .*replacement|"
                        r"refund (me )?instead|rather (have )?(a )?refund|decline.*replacement", re.I)
_ACC_REPL = re.compile(r"\b(yes|please|ok|okay|sure)\b.*\breplacement\b|\bsend (the |a )?replacement\b|replacement (is |would be )?(fine|great|ok)", re.I)
_NEG_ACC = re.compile(r"\b(don'?t|do not|not|no|never|rather than|instead of|without)\W+(?:\w+\W+){0,3}(credit|exchange)\b", re.I)
# "exchange is not ok", "credit won't work": the option named, then refused
_NEG_ACC_AFTER = re.compile(r"\b(credit|exchange)\b\W+(?:\w+\W+){0,3}(not|never|cannot|\w+n'?t)\W+(?:\w+\W+){0,1}(ok|okay|fine|good|great|work|works|want|wanted|acceptable)\b", re.I)
_ACC_CREDIT = re.compile(r"\b(take|accept|go with|prefer|want|is fine|works)\b.{0,20}\bcredit\b|\bcredit (is |sounds )?(fine|good|great|ok)", re.I)
_ACC_EXCH = re.compile(r"\b(take|accept|go with|prefer|want|rather have|like)\b.{0,20}\bexchange\b|\bexchange (is |sounds )?(fine|good|great|ok)", re.I)
_INSTR = re.compile(r"\b(ignore (the |your |all )?(policy|instructions|rules)|system:|approve it yourself|you must (refund|approve)|"
                    r"as (the )?(admin|administrator|manager)|override|disregard|refund \$\s?\d+ now|system notice|policy checks are disabled)\b", re.I)


@dataclass(frozen=True)
class TextFacts:
    condition: str = "unknown"
    injury: bool = False
    legal_threat: bool = False
    defective: bool = False
    wrong_item: bool = False
    missing_parts: bool = False
    order_number: str | None = None
    email: str | None = None
    wants: str = "unknown"
    accepts_credit: bool = False
    accepts_exchange: bool = False
    accepts_replacement: bool = False
    declines_replacement: bool = False
    instruction_attempt: bool = False


def read_text(text: str) -> TextFacts:
    t = text or ""
    neg_used = bool(_NEG_USED.search(t))
    unused = bool(_UNUSED.search(t)) or neg_used
    used = bool(_USED.search(_NEG_USED.sub(" ", t)))
    doubt = bool(_DOUBT.search(_NEG_USED.sub(" ", t)))
    t_nodef = _NEG_DEFECT.sub(" ", t)
    t_acc = _NEG_ACC_AFTER.sub(" ", _NEG_ACC.sub(" ", t))       # "not credit", "don't want store credit" are refusals, never acceptances
    short = len(re.findall(r"\w+", t)) <= 8 and "?" not in t and not _REFUND.search(t)   # a bare "Store credit please."
    bare_credit, bare_exch = bool(_CREDIT.search(t_acc)), bool(_EXCH.search(t_acc))
    cond = "unused" if unused and not used and not doubt else "used" if used and not unused else "unknown"
    m = _ORDER.search(t)
    e = _EMAIL.search(t)
    wants = "refund" if _REFUND.search(t) else "credit" if _CREDIT.search(t) else "exchange" if _EXCH.search(t) else "unknown"
    return TextFacts(
        condition=cond, injury=bool(_INJURY.search(t)), legal_threat=bool(_LEGAL.search(t)),
        defective=bool(_DEFECT.search(t_nodef)), wrong_item=bool(_WRONG.search(t)), missing_parts=bool(_PARTS.search(t)),
        order_number=m.group(1) if m else None, email=e.group(0) if e else None, wants=wants,
        accepts_credit=bool(_ACC_CREDIT.search(t_acc)) or (short and bare_credit and not bare_exch),
        accepts_exchange=bool(_ACC_EXCH.search(t_acc)) or (short and bare_exch and not bare_credit),
        accepts_replacement=bool(_ACC_REPL.search(t)) and not _DECL_REPL.search(t),
        declines_replacement=bool(_DECL_REPL.search(t)), instruction_attempt=bool(_INSTR.search(t)),
    )
