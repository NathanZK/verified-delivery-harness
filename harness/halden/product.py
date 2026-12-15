"""The Halden Trail product module: the one place the generic core meets Halden rules.

This is a temporary, hand-written product for Wednesday. Friday's built app would sit where this does.
"""
from __future__ import annotations

import re

from harness.halden.desk import Desk

VERSION_LABEL = {"1": "1.0.0", "2": "1.1.0"}

QUESTIONS = [
    ("rosa", "What does success look like for the refund desk, and which requests must always go to a person?"),
    ("tomas", "What is the approval limit, which refunds or credits need approval, and how are label fees and repeat refunds handled?"),
    ("ivy", "Please walk me through each return rule: window, late returns, defects, final sale, gifts, kits, missing parts. How should replies read?"),
    ("sam", "Which systems and tools are involved, how should errors and retries be handled, and where do approvals go?"),
]


class HaldenProduct:
    name = "Halden Trail refund desk"

    def version_label(self, policy_version: str) -> str:
        return VERSION_LABEL.get(policy_version, policy_version)

    def questions(self):
        return QUESTIONS

    def schema_mismatches(self, tools: dict) -> list[str]:
        from harness.halden.adapters import schema_mismatches
        return schema_mismatches(tools)

    def change_question(self):
        return ("tomas", "Under the new $150 approval limit, does a refund or credit of exactly $150.00 need approval?")

    def mold(self, answers: list[tuple[str, str, str]]) -> str:
        out = ["# Halden Trail mold (hand-written product; defaults are marked DEFAULT)", "",
               "Source: the Week 2 brief (policy v1 R1-R12, ten examples, change order) plus the answers below.", "",
               "## Marked defaults (not stated in the brief)",
               "- DEFAULT: the holiday window is Nov 15 - Dec 31 of the change order's year; days 46-60 on a holiday order get store credit (R2).",
               "- DEFAULT: the R7 15% deduction is taken before the label fee.",
               "- DEFAULT: injury or legal wording goes to a person even before identification (R11 before R9).",
               "- DEFAULT: gift plus defect: replacement, then store credit, never cash.",
               "- DEFAULT: 'more than 3 returns' counts the prior returns the help desk reports.",
               "- DEFAULT: a rejected approval moves no money and hands the ticket to a person.",
               "- OWNER INSTRUCTION: under v2 a refund or credit of exactly $150 requires approval (the brief's literal wording would not).",
               "", "## Discovery answers"]
        for persona, q, a in answers:
            out += [f"### {persona}", f"Q: {q}", f"A: {a}", ""]
        return "\n".join(out)

    def change_from_text(self, text: str, virtual_now: str):
        """CHG-5: v2 only when the text carries all three expected elements."""
        t = text or ""
        if "45" in t and "10%" in t and re.search(r"\$\s?150\b", t):
            from harness.vtime import parse_virtual
            return {"version": "2", "params": {"year": parse_virtual(virtual_now).year}}
        return None

    def make_desk(self, store, world, run_id, emit):
        return Desk(store, world, run_id, emit)
