"""Structure-only descriptions of world responses, for diagnostics.

What is recorded: key names (only plain lower-case words), value TYPES, list lengths, string LENGTH BUCKETS and whether a string is blank,
and the dotted paths of non-blank strings. What is never recorded: any string, number or boolean value, identifiers, e-mail addresses,
payment details or message text. A key that is not a plain lower-case word (an id, an address, anything with digits or capitals) is
recorded as "<key>". Used to learn the real shape of a response without storing the response.
"""
from __future__ import annotations

import json
from typing import Any

import re

MAX_DEPTH, MAX_KEYS, MAX_PATHS = 6, 40, 40
_WORD_KEY = re.compile(r"^[a-z]+(?:_[a-z]+)*$")


def _key(k: Any) -> str:
    k = str(k)
    return k if len(k) <= 30 and _WORD_KEY.match(k) else "<key>"


def _bucket(s: str) -> str:
    n = len(s)
    return "str:blank" if not s.strip() else "str:1-20" if n <= 20 else "str:21-200" if n <= 200 else "str:201+"


def structure(obj: Any, depth: int = 0) -> Any:
    """Types and nesting only."""
    if depth >= MAX_DEPTH:
        return "<deeper>"
    if isinstance(obj, dict):
        out = {}
        for k, v in list(obj.items())[:MAX_KEYS]:
            name = _key(k)
            while name in out:
                name += "+"
            out[name] = structure(v, depth + 1)
        if len(obj) > MAX_KEYS:
            out["<more>"] = len(obj) - MAX_KEYS
        return out
    if isinstance(obj, (list, tuple)):
        return {"list": len(obj), "item": structure(obj[0], depth + 1) if obj else None}
    if isinstance(obj, str):
        return _bucket(obj)
    if obj is None:
        return "null"
    return type(obj).__name__                                   # bool, int, float: the type, never the value


def text_paths(obj: Any, prefix: str = "", depth: int = 0, out: list | None = None) -> list:
    """Dotted paths (lists as `[]`) of the non-blank strings, with their length bucket: where the text lives."""
    out = [] if out is None else out
    if depth >= MAX_DEPTH or len(out) >= MAX_PATHS:
        return out
    if isinstance(obj, dict):
        for k, v in list(obj.items())[:MAX_KEYS]:
            text_paths(v, f"{prefix}.{_key(k)}" if prefix else _key(k), depth + 1, out)
    elif isinstance(obj, (list, tuple)):
        if obj:
            text_paths(obj[0], f"{prefix}[]", depth + 1, out)
    elif isinstance(obj, str) and obj.strip():
        out.append({"path": prefix or "<root>", "len": _bucket(obj)})
    return out


def describe_mcp_result(res: Any) -> dict:
    """The MCP result exactly as the SDK returned it, before our transport turns it into a dict."""
    if isinstance(res, dict):
        return {"result": "dict (already a dict)", "structure": structure(res), "text_paths": text_paths(res)}
    content = list(getattr(res, "content", None) or [])
    structured = getattr(res, "structuredContent", None)
    parts = []
    for c in content[:5]:
        text = getattr(c, "text", None)
        part = {"type": str(getattr(c, "type", type(c).__name__))[:20]}
        resource_text = getattr(getattr(c, "resource", None), "text", None)
        if isinstance(resource_text, str):                       # an embedded resource carries its text one level down
            part["resource_text"] = _bucket(resource_text)
        if isinstance(text, str):
            part["text"] = _bucket(text)
            try:
                parsed = json.loads(text)
                part["json"] = structure(parsed)
                part["json_text_paths"] = text_paths(parsed)
            except ValueError:
                part["json"] = None
        parts.append(part)
    return {"result": type(res).__name__, "is_error": bool(getattr(res, "isError", False)),
            "has_structured_content": structured is not None,
            "structured": structure(structured) if structured is not None else None,
            "structured_text_paths": text_paths(structured) if structured is not None else [],
            "content_parts": len(content), "content": parts}


def signature(report: dict) -> str:
    """Identical structures (ignoring string-length buckets) are logged once."""
    return re.sub(r"str:[0-9a-z+\-]+", "str", json.dumps(report, sort_keys=True, default=str))


def candidate_report(resp: Any, paths: tuple, dig) -> dict:
    """For each path the extractor reads: missing, blank, a non-blank string (length bucket) or some other type. Never a value."""
    out = {}
    for p in paths:
        v = dig(resp, p) if isinstance(resp, dict) else None
        out[p] = "missing" if v is None else _bucket(v) if isinstance(v, str) else f"not_a_string:{type(v).__name__}"
    return out
