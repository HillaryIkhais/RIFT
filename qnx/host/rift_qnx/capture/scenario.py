"""Scenario loading.

RIFT-QNX reads its scenario files with a small dependency-free YAML subset
parser so the host tool runs from a clean clone with nothing to install.

Supported subset (which is exactly what the scenario files use):
  - nested block mappings by indentation
  - block sequences of scalars ("- item") and of mappings ("- key: value")
  - scalars: integers, floats, booleans, null, quoted strings, plain strings
  - "#" comments and blank lines

Anything outside that subset raises ScenarioError rather than being guessed at.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Tuple


class ScenarioError(Exception):
    """Raised when a scenario file cannot be parsed or is missing required keys."""


def _parse_scalar(text: str) -> Any:
    text = text.strip()
    if text == "":
        return ""
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    low = text.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "~", "none"):
        return None
    try:
        if text.startswith("0x"):
            return int(text, 16)
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


def _strip_comment(line: str) -> str:
    out = []
    quote = None
    for i, ch in enumerate(line):
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            continue
        if ch == "#" and (i == 0 or line[i - 1] in (" ", "\t")):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _tokenize(text: str) -> List[Tuple[int, str]]:
    """Return (indent, content) for every meaningful line."""
    tokens: List[Tuple[int, str]] = []
    for raw in text.splitlines():
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise ScenarioError("tabs are not allowed for indentation")
        line = _strip_comment(raw)
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        tokens.append((indent, line.strip()))
    return tokens


def _split_flow_items(body: str) -> List[str]:
    """Split a flow collection body on top-level commas."""
    items: List[str] = []
    depth = 0
    quote = None
    current: List[str] = []
    for ch in body:
        if quote:
            current.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            current.append(ch)
            continue
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
        if ch == "," and depth == 0:
            items.append("".join(current).strip())
            current = []
            continue
        current.append(ch)
    tail = "".join(current).strip()
    if tail:
        items.append(tail)
    return items


def _parse_flow(text: str) -> Any:
    """Parse a flow sequence ([a, b]) or flow mapping ({a: b})."""
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        return [_parse_flow_item(i) for i in _split_flow_items(text[1:-1]) if i != ""]
    if text.startswith("{") and text.endswith("}"):
        out: Dict[str, Any] = {}
        for item in _split_flow_items(text[1:-1]):
            if not item:
                continue
            key, sep, val = item.partition(":")
            if not sep:
                raise ScenarioError(f"malformed flow mapping entry: {item!r}")
            out[key.strip()] = _parse_flow_item(val.strip())
        return out
    raise ScenarioError(f"not a flow collection: {text!r}")


def _parse_flow_item(text: str) -> Any:
    text = text.strip()
    if (text.startswith("[") and text.endswith("]")) or (
        text.startswith("{") and text.endswith("}")
    ):
        return _parse_flow(text)
    return _parse_scalar(text)


def _is_balanced(text: str) -> bool:
    depth = 0
    quote = None
    for ch in text:
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
            continue
        if ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
    return depth <= 0


def _parse_block_scalar(
    tokens: List[Tuple[int, str]], pos: int, indent: int, folded: bool
) -> Tuple[str, int]:
    """Collect a folded (>) or literal (|) block scalar body."""
    lines: List[str] = []
    while pos < len(tokens) and tokens[pos][0] > indent:
        lines.append(tokens[pos][1])
        pos += 1
    if folded:
        return " ".join(lines), pos
    return "\n".join(lines), pos


def _parse_block(tokens: List[Tuple[int, str]], pos: int, indent: int) -> Tuple[Any, int]:
    """Parse a block at the given indentation. Returns (value, next_pos)."""
    if pos >= len(tokens):
        return None, pos

    cur_indent, cur_content = tokens[pos]

    if cur_content.startswith("- "):
        return _parse_sequence(tokens, pos, cur_indent)
    if cur_content == "-":
        return _parse_sequence(tokens, pos, cur_indent)
    return _parse_mapping(tokens, pos, cur_indent)


def _parse_sequence(tokens: List[Tuple[int, str]], pos: int, indent: int) -> Tuple[List[Any], int]:
    items: List[Any] = []
    while pos < len(tokens):
        cur_indent, cur_content = tokens[pos]
        if cur_indent != indent or not (cur_content == "-" or cur_content.startswith("- ")):
            break

        rest = cur_content[1:].strip()
        pos += 1

        if not rest:
            # "-" alone: the item is the nested block that follows.
            if pos < len(tokens) and tokens[pos][0] > indent:
                value, pos = _parse_block(tokens, pos, tokens[pos][0])
                items.append(value)
            else:
                items.append(None)
            continue

        if ":" in rest and not rest.startswith(("'", '"')):
            # "- key: value" starts a mapping whose remaining keys are
            # indented to the column where "key" begins.
            key, _, val = rest.partition(":")
            item: Dict[str, Any] = {}
            key = key.strip()
            val = val.strip()
            item_indent = indent + 2
            if val == "":
                if pos < len(tokens) and tokens[pos][0] > indent:
                    value, pos = _parse_block(tokens, pos, tokens[pos][0])
                    item[key] = value
                else:
                    item[key] = None
            else:
                item[key] = _parse_scalar(val)
            # Remaining keys of this mapping item.
            while pos < len(tokens) and tokens[pos][0] >= item_indent and not (
                tokens[pos][1] == "-" or tokens[pos][1].startswith("- ")
            ):
                _, content = tokens[pos]
                if ":" not in content:
                    raise ScenarioError(f"malformed mapping entry: {content!r}")
                k2, _, v2 = content.partition(":")
                k2 = k2.strip()
                v2 = v2.strip()
                pos += 1
                if v2 == "":
                    if pos < len(tokens) and tokens[pos][0] > item_indent:
                        value, pos = _parse_block(tokens, pos, tokens[pos][0])
                        item[k2] = value
                    else:
                        item[k2] = None
                else:
                    item[k2] = _parse_scalar(v2)
            items.append(item)
            continue

        items.append(_parse_scalar(rest))

    return items, pos


def _parse_mapping(tokens: List[Tuple[int, str]], pos: int, indent: int) -> Tuple[Dict[str, Any], int]:
    mapping: Dict[str, Any] = {}
    while pos < len(tokens):
        cur_indent, cur_content = tokens[pos]
        if cur_indent != indent:
            break
        if cur_content == "-" or cur_content.startswith("- "):
            break
        if ":" not in cur_content:
            raise ScenarioError(f"malformed mapping entry: {cur_content!r}")

        key, _, val = cur_content.partition(":")
        key = key.strip()
        val = val.strip()
        pos += 1

        if val == "":
            if pos < len(tokens) and tokens[pos][0] > indent:
                value, pos = _parse_block(tokens, pos, tokens[pos][0])
                mapping[key] = value
            elif pos < len(tokens) and tokens[pos][0] == indent and (
                tokens[pos][1] == "-" or tokens[pos][1].startswith("- ")
            ):
                value, pos = _parse_sequence(tokens, pos, indent)
                mapping[key] = value
            else:
                mapping[key] = None
        elif val in (">", "|", ">-", "|-"):
            value, pos = _parse_block_scalar(tokens, pos, indent, folded=val[0] == ">")
            mapping[key] = value
        elif val[:1] in ("[", "{"):
            # Flow collection, possibly continued on following lines.
            joined = val
            while not _is_balanced(joined) and pos < len(tokens):
                joined += " " + tokens[pos][1]
                pos += 1
            mapping[key] = _parse_flow(joined)
        else:
            mapping[key] = _parse_scalar(val)

    return mapping, pos


def parse_yaml(text: str) -> Any:
    tokens = _tokenize(text)
    if not tokens:
        return {}
    value, pos = _parse_block(tokens, 0, tokens[0][0])
    if pos != len(tokens):
        raise ScenarioError(
            f"unparsed content at token {pos}: {tokens[pos][1]!r}"
        )
    return value


REQUIRED_KEYS = (
    "scenario_id",
    "resource_manager",
    "pool_configuration",
    "workload",
)


def load_scenario(path: str) -> Dict[str, Any]:
    """Load and validate a scenario file."""
    if not os.path.exists(path):
        raise ScenarioError(f"scenario not found: {path}")
    with open(path) as fh:
        text = fh.read()
    try:
        data = parse_yaml(text)
    except ScenarioError:
        raise
    except Exception as exc:
        raise ScenarioError(f"{path}: {exc}")

    if not isinstance(data, dict):
        raise ScenarioError(f"{path}: top level must be a mapping")

    missing = [k for k in REQUIRED_KEYS if k not in data]
    if missing:
        raise ScenarioError(f"{path}: missing required keys: {', '.join(missing)}")

    data["_path"] = os.path.abspath(path)
    return data


def scenario_workload(scenario: Dict[str, Any]) -> Dict[str, Any]:
    return dict(scenario.get("workload") or {})


def scenario_pool(scenario: Dict[str, Any]) -> Dict[str, Any]:
    return dict(scenario.get("pool_configuration") or {})


def scenario_resource_manager(scenario: Dict[str, Any]) -> Dict[str, Any]:
    return dict(scenario.get("resource_manager") or {})
