"""An operator-named interface: the functions the built app must provide and the hidden checks may call. The builder, the check writer and
the repair model are all shown the same text, and it is enforced on both sides: without it the check writer has to guess names and answer
shapes the builder never heard of. The file is JSON: [{"function": "app:name", "args": {name: meaning}, "returns": {key: meaning},
"behavior": text}]. Which facts and outcomes exist is the operator's to say; nothing here knows any client."""
from __future__ import annotations

import ast
import json
import re

_FUNCTION = re.compile(r"^app:[a-z][a-z0-9_]{0,59}$")          # one module, the app's own


def load(path) -> list:
    with open(path, encoding="utf-8") as fh:
        items = json.load(fh)
    ok = isinstance(items, list) and items and all(
        isinstance(i, dict) and _FUNCTION.match(str(i.get("function"))) and isinstance(i.get("behavior", ""), str)
        and all(isinstance(i.get(k), dict) and i[k] and all(n.isidentifier() and isinstance(v, str) for n, v in i[k].items()) for k in ("args", "returns"))
        and "world" not in i["args"] for i in items)
    if not ok or len({i["function"] for i in items}) != len(items):
        raise ValueError(f"unusable interface file: {path}")
    return items


def _signature(i) -> str:
    return f"{i['function'].replace(':', '.')}({', '.join(i['args'])})"


def render(items) -> str:
    lines = ["Mandatory interface. It is the whole of this build: no later increment follows. Define each function below at the top level of app.py with exactly "
             "these argument names; take and return only JSON values; return an object with exactly the keys listed; never raise for an input described here; "
             "and have app.handle call it, directly or indirectly. These workflows may not be left deferred. Every other request may be. "
             "What each result must be is said by the client rules, not here."]
    for i in items:
        lines.append(f"- {_signature(i)}: {i.get('behavior', '')}\n"
                     + "".join(f"    argument {n}: {v}\n" for n, v in i["args"].items())
                     + "    returns {" + ", ".join(f'"{k}": {v}' for k, v in i["returns"].items()) + "}")
    return "\n".join(lines)


def missing(files: dict, items) -> list:
    """What the code lacks: parsed, never run. Reachability is by name from `handle`, so it catches unused functions, not a discarded result."""
    try:
        tree = ast.parse(files.get("app.py", ""))
    except (SyntaxError, ValueError):
        return ["app.py cannot be parsed"]
    defs, uses = {}, {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            defs[node.name], names = node, [node.name]
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):                       # a dispatch table counts as a way to reach its functions
            names = [t.id for t in getattr(node, "targets", [getattr(node, "target", None)]) if isinstance(t, ast.Name)]
        else:
            continue
        used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        for name in names:
            uses[name] = used
    reached, todo = set(), ["handle"]
    while todo:
        name = todo.pop()
        if name in uses and name not in reached:
            reached.add(name)
            todo.extend(uses[name])
    out = []
    for i in items:
        name, f = i["function"][4:], defs.get(i["function"][4:])
        if not isinstance(f, ast.FunctionDef):
            out.append(f"{_signature(i)} is not defined")
        elif [a.arg for a in f.args.posonlyargs + f.args.args] != list(i["args"]) or f.args.vararg or f.args.kwarg or f.args.kwonlyargs:
            out.append(f"{_signature(i)} is defined with other arguments")
        elif name not in reached:
            out.append(f"{_signature(i)} is never reached from handle")
    return out


def check_cases(cases: list, items) -> list:
    """What is wrong with the checks against the interface: case numbers and function names only, never a case's inputs or expected values."""
    by_name, out, seen = {i["function"]: i for i in items}, [], {}
    for n, c in enumerate(cases):
        i = by_name.get(c.get("call"))
        if i is None:
            out.append(f"case {n}: the call is not in the interface")
            continue
        args, kwargs = c.get("args", []), c.get("kwargs", {})
        if len(args) + len(kwargs) != len(i["args"]) or set(kwargs) - set(list(i["args"])[len(args):]):
            out.append(f"case {n}: wrong arguments for {i['function']}")
        if "expect" not in c:
            out.append(f"case {n}: {i['function']} returns a value, it never raises")
        elif not isinstance(c["expect"], dict) or set(c["expect"]) != set(i["returns"]):
            out.append(f"case {n}: {i['function']} returns other keys")
        else:
            seen.setdefault(i["function"], set()).add(json.dumps(c["expect"], sort_keys=True))
    out += [f"{f} needs cases expecting at least two different results" for f in by_name if len(seen.get(f, ())) < 2]
    return out
