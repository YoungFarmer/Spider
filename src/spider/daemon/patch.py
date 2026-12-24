"""Minimal jq-like JSON path access and patch expressions.

Supported:
  paths:   .  .a  .a.b  .a[0]  .a[-1]  .a[*]  .["weird key"]  .a["b"].c
  assign:  <path> = <json value>
  delete:  del(<path>)
  merge:   RFC 7386 JSON Merge Patch
"""

from __future__ import annotations

import json
import re
from typing import Any

WILDCARD = object()


class PatchError(ValueError):
    pass


def parse_path(path: str) -> list[Any]:
    """Parse a jq-style path into a list of tokens (str key, int index, WILDCARD)."""
    s = path.strip()
    if not s.startswith("."):
        raise PatchError(f"path must start with '.': {path!r}")
    tokens: list[Any] = []
    i, n = 0, len(s)
    if s == ".":
        return tokens
    while i < n:
        c = s[i]
        if c == ".":
            i += 1
            if i < n and s[i] == "[":
                continue
            m = re.match(r"[A-Za-z_$][\w$-]*", s[i:])
            if not m:
                if i >= n:
                    break
                raise PatchError(f"invalid path near {s[i:]!r} in {path!r}")
            tokens.append(m.group(0))
            i += m.end()
        elif c == "[":
            j = s.find("]", i)
            if s[i + 1 : i + 2] in ('"', "'"):
                q = s[i + 1]
                end = s.find(q, i + 2)
                if end == -1 or s[end + 1 : end + 2] != "]":
                    raise PatchError(f"unterminated key in {path!r}")
                tokens.append(s[i + 2 : end])
                i = end + 2
                continue
            if j == -1:
                raise PatchError(f"unterminated '[' in {path!r}")
            inner = s[i + 1 : j].strip()
            if inner in ("*", ""):
                tokens.append(WILDCARD)
            else:
                try:
                    tokens.append(int(inner))
                except ValueError as e:
                    raise PatchError(f"invalid index {inner!r} in {path!r}") from e
            i = j + 1
        else:
            raise PatchError(f"unexpected {c!r} in path {path!r}")
    return tokens


def _children(node: Any, tok: Any) -> list[tuple[Any, Any]]:
    """Return list of (container, key) pairs addressed by tok within node."""
    if tok is WILDCARD:
        if isinstance(node, list):
            return [(node, i) for i in range(len(node))]
        if isinstance(node, dict):
            return [(node, k) for k in list(node.keys())]
        return []
    if isinstance(tok, int):
        if isinstance(node, list) and -len(node) <= tok < len(node):
            return [(node, tok)]
        return []
    if isinstance(node, dict) and tok in node:
        return [(node, tok)]
    return []


def get_path(doc: Any, path: str) -> tuple[bool, Any]:
    """Return (found, value). With wildcards, value is a list of matches."""
    tokens = parse_path(path)
    has_wild = any(t is WILDCARD for t in tokens)
    nodes = [doc]
    for tok in tokens:
        nxt = []
        for node in nodes:
            nxt.extend(c[k] for c, k in _children(node, tok))
        nodes = nxt
        if not nodes:
            return (True, []) if has_wild else (False, None)
    if has_wild:
        return True, nodes
    return True, nodes[0]


def _assign(doc: Any, tokens: list[Any], value: Any) -> Any:
    if not tokens:
        return value
    tok, rest = tokens[0], tokens[1:]
    if tok is WILDCARD:
        if isinstance(doc, list):
            for i in range(len(doc)):
                doc[i] = _assign(doc[i], rest, value)
        elif isinstance(doc, dict):
            for k in list(doc):
                doc[k] = _assign(doc[k], rest, value)
        return doc
    if isinstance(tok, int):
        if doc is None:
            doc = []
        if not isinstance(doc, list):
            raise PatchError(f"cannot index non-array with [{tok}]")
        if tok < 0:
            tok += len(doc)
            if tok < 0:
                raise PatchError("negative index out of range")
        while len(doc) <= tok:
            doc.append(None)
        doc[tok] = _assign(doc[tok], rest, value)
        return doc
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise PatchError(f"cannot set key {tok!r} on non-object")
    doc[tok] = _assign(doc.get(tok), rest, value)
    return doc


def _delete(doc: Any, tokens: list[Any]) -> None:
    if not tokens:
        return
    *parents, last = tokens
    nodes = [doc]
    for tok in parents:
        nxt = []
        for node in nodes:
            nxt.extend(c[k] for c, k in _children(node, tok))
        nodes = nxt
    for node in nodes:
        pairs = _children(node, last)
        # delete from the end so list indices stay valid
        for c, k in sorted(pairs, key=lambda p: p[1] if isinstance(p[1], int) else 0, reverse=True):
            del c[k]


_DEL_RE = re.compile(r"^\s*del\((.+)\)\s*$")


def _split_assign(expr: str) -> tuple[str, str]:
    """Split 'path = value' on the first '=' outside of brackets/quotes."""
    depth, quote = 0, None
    for i, c in enumerate(expr):
        if quote:
            if c == quote and expr[i - 1] != "\\":
                quote = None
            continue
        if c in "\"'":
            quote = c
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
        elif c == "=" and depth == 0:
            return expr[:i].strip(), expr[i + 1 :].strip()
    raise PatchError(f"invalid patch expression (expected 'path = value' or 'del(path)'): {expr!r}")


def parse_value(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        # Be forgiving: unquoted bare words become strings.
        if raw and raw[0] not in "{[\"" and re.match(r"^[\w\-.:/@ ]+$", raw):
            return raw
        raise PatchError(f"invalid JSON value: {raw!r}") from None


def validate_op(expr: str) -> None:
    m = _DEL_RE.match(expr)
    if m:
        parse_path(m.group(1))
        return
    path, raw = _split_assign(expr)
    parse_path(path)
    parse_value(raw)


def apply_op(doc: Any, expr: str) -> Any:
    m = _DEL_RE.match(expr)
    if m:
        _delete(doc, parse_path(m.group(1)))
        return doc
    path, raw = _split_assign(expr)
    return _assign(doc, parse_path(path), parse_value(raw))


def merge_patch(target: Any, patch: Any) -> Any:
    if not isinstance(patch, dict):
        return patch
    if not isinstance(target, dict):
        target = {}
    for k, v in patch.items():
        if v is None:
            target.pop(k, None)
        else:
            target[k] = merge_patch(target.get(k), v)
    return target


def apply_patch(doc: Any, ops: list[str] | None = None, merge: Any = None) -> Any:
    if merge is not None:
        doc = merge_patch(doc, merge)
    for op in ops or []:
        doc = apply_op(doc, op)
    return doc
