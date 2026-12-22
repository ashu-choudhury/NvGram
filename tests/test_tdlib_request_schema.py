"""Every TDLib request the app builds must match the TDLib schema.

TDLib silently drops fields it does not know and defaults the ones it is missing,
so a renamed or misspelled field is a request that looks fine and does nothing.
This test walks the source, finds every typed dict literal, and checks it against
the signatures in ``tdlib_schema_subset.py`` (generated from ``td_api.tl`` for
TDLib 1.8.71).
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from tests.tdlib_schema_subset import CLASSES, FAMILIES, FUNCTIONS, OPTIONAL_FIELDS

SRC = Path(__file__).resolve().parent.parent / "src" / "nvgram"

# Objects the UI builds for its own bookkeeping, not for TDLib. The message shapes
# are the optimistic row chat_panel puts in its list before TDLib answers; they are
# never sent as a request.
INTERNAL_TYPES = frozenset(
    {
        "unread_separator",
        "message",
        "messageReplyToMessage",
        "messageSendingStatePending",
        "messageText",
        "messageVoiceNote",
    }
)

UNKNOWN = object()


class _Collector(ast.NodeVisitor):
    """Collect every dict literal that carries a constant ``@type``."""

    def __init__(self) -> None:
        self.found: list[tuple[int, Any]] = []

    def value_of(self, node: ast.AST) -> Any:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (str, int, float, bool)) or node.value is None:
                return node.value
            return UNKNOWN
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            inner = self.value_of(node.operand)
            return -inner if isinstance(inner, (int, float)) else UNKNOWN
        if isinstance(node, ast.Dict):
            out: dict[Any, Any] = {}
            for key, val in zip(node.keys, node.values):
                if key is None:
                    out["__spread__"] = UNKNOWN
                elif isinstance(key, ast.Constant):
                    out[key.value] = self.value_of(val)
                else:
                    out["__spread__"] = UNKNOWN
            return out
        if isinstance(node, (ast.List, ast.Tuple)):
            items = [self.value_of(item) for item in node.elts]
            return UNKNOWN if any(item is UNKNOWN for item in items) else items
        return UNKNOWN

    def visit_Dict(self, node: ast.Dict) -> None:
        keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
        if "@type" in keys:
            self.found.append((node.lineno, self.value_of(node)))
        self.generic_visit(node)


def _collect() -> list[tuple[str, int, Any]]:
    out: list[tuple[str, int, Any]] = []
    for path in sorted(SRC.rglob("*.py")):
        collector = _Collector()
        collector.visit(ast.parse(path.read_text(encoding="utf-8"), filename=str(path)))
        for lineno, literal in collector.found:
            out.append((str(path.relative_to(SRC.parent.parent)), lineno, literal))
    return out


def _check_value(value: Any, type_name: str, where: str, errors: list[str]) -> None:
    if value is UNKNOWN or value is None:
        return
    if type_name == "Bool":
        if not isinstance(value, bool):
            errors.append(f"{where}: expected Bool, got {type(value).__name__}")
        return
    if type_name in ("int32", "int53", "int64"):
        if not isinstance(value, int) or isinstance(value, bool):
            errors.append(f"{where}: expected {type_name}, got {type(value).__name__}")
        return
    if type_name == "double":
        if not isinstance(value, (int, float)):
            errors.append(f"{where}: expected double")
        return
    if type_name == "string":
        if not isinstance(value, str):
            errors.append(f"{where}: expected string, got {type(value).__name__}")
        return
    if type_name == "bytes":
        if not isinstance(value, str):
            errors.append(f"{where}: expected base64 string for bytes")
        return
    if type_name.startswith("vector<"):
        inner = type_name[len("vector<"):-1]
        if not isinstance(value, list):
            errors.append(f"{where}: expected a list for {type_name}")
            return
        for index, item in enumerate(value):
            _check_value(item, inner, f"{where}[{index}]", errors)
        return

    if not isinstance(value, dict):
        errors.append(f"{where}: expected a {type_name} object")
        return
    actual = value.get("@type")
    if actual is UNKNOWN:
        return
    if not isinstance(actual, str):
        errors.append(f"{where}: object has a non-constant @type")
        return
    if actual not in CLASSES:
        errors.append(f"{where}: {actual!r} is not a TDLib type")
        return
    if type_name in FAMILIES and actual not in FAMILIES[type_name]:
        errors.append(
            f"{where}: {actual!r} is not a {type_name} "
            f"(expected one of {sorted(FAMILIES[type_name])})"
        )
    declared = dict(CLASSES[actual])
    for key, sub in value.items():
        if key in ("@type", "__spread__"):
            continue
        if key not in declared:
            errors.append(f"{where}: {actual!r} has no field {key!r} (has {sorted(declared)})")
        else:
            _check_value(sub, declared[key], f"{where}.{key}", errors)


def _check_literal(literal: Any, where: str, errors: list[str]) -> None:
    kind = literal.get("@type")
    if not isinstance(kind, str):
        return
    if kind in INTERNAL_TYPES:
        return
    if kind in FUNCTIONS:
        declared = dict(FUNCTIONS[kind])
        nullable = OPTIONAL_FIELDS.get(kind, frozenset())
        if "__spread__" not in literal:
            for arg, _type in FUNCTIONS[kind]:
                if arg not in literal and arg not in nullable:
                    errors.append(f"{where}: {kind} is missing required field {arg!r}")
        for key, value in literal.items():
            if key in ("@type", "__spread__", "@extra"):
                continue
            if key not in declared:
                errors.append(f"{where}: {kind} has no field {key!r} (has {sorted(declared)})")
            else:
                _check_value(value, declared[key], f"{where}.{key}", errors)
        return
    if kind in CLASSES:
        _check_value(literal, _family_of(kind), where, errors)
        return
    errors.append(f"{where}: {kind!r} is not a TDLib function or type")


def _family_of(class_name: str) -> str:
    for family, members in FAMILIES.items():
        if class_name in members:
            return family
    return class_name


def test_every_tdlib_request_matches_the_schema() -> None:
    errors: list[str] = []
    literals = _collect()
    assert literals, "no typed dict literals were found; the scan is broken"
    for where, _lineno, literal in literals:
        _check_literal(literal, where, errors)
    assert not errors, "TDLib schema mismatches:\n  " + "\n  ".join(sorted(set(errors)))


def test_schema_subset_covers_every_function_the_app_calls() -> None:
    """A new TDLib function in the app must be added to the subset, not silently skipped."""
    missing = sorted(
        {
            literal["@type"]
            for _where, _lineno, literal in _collect()
            if isinstance(literal.get("@type"), str)
            and literal["@type"] not in FUNCTIONS
            and literal["@type"] not in CLASSES
            and literal["@type"] not in INTERNAL_TYPES
        }
    )
    assert not missing, (
        "these @types are used in src/nvgram but missing from tests/tdlib_schema_subset.py: "
        f"{missing}. Regenerate the subset from the TDLib schema."
    )


@pytest.mark.parametrize(
    ("literal", "expected"),
    [
        (
            {"@type": "discardCall", "call_id": 1},
            "discardCall is missing required field 'invite_link'",
        ),
        (
            {"@type": "loadChats", "chat_list": {"@type": "messageSenderUser", "user_id": 1}},
            "is not a ChatList",
        ),
        (
            {"@type": "getChatFilters"},
            "'getChatFilters' is not a TDLib function",
        ),
        (
            {"@type": "sendMessage", "chat_id": 1, "message_thread_id": 2},
            "sendMessage has no field 'message_thread_id'",
        ),
    ],
)
def test_the_checks_catch_the_bugs_they_were_written_for(
    literal: dict[str, Any], expected: str
) -> None:
    errors: list[str] = []
    _check_literal(literal, "sample", errors)
    assert any(expected in error for error in errors), errors
