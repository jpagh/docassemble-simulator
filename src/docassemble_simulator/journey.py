"""Declarative screen and published attachment expectations for native journey requests.

A native journey request may carry an optional ``expect`` object. The worker
journey observer validates it before dispatching the operation and, after a
successful response, compares it with the published screen and attachments.
An unmet expectation becomes a typed ``expectation`` failure while the
operation's own error, trace recording, and session state remain untouched.
"""

from __future__ import annotations

import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from docassemble_simulator._outcomes import ErrorKind

__all__ = [
    "JourneyExpectationError",
    "JourneyObserver",
]

_EXPECT_FIELDS = frozenset({"screen", "artifacts"})
_TEXT_FIELDS = ("filename", "extension", "mimetype", "structure")
_METADATA_FIELDS = (*_TEXT_FIELDS, "diagnostics")
_ATTACHMENT_FIELDS = frozenset((*_METADATA_FIELDS, "readable"))
_MISSING = object()


class JourneyExpectationError(ValueError):
    """A journey request declared a malformed ``expect`` object."""


class JourneyObserver:
    """Pre-validate expectations, record the real response, then enforce them.

    ``serve`` calls ``validate`` before the operation runs (so a malformed
    expectation has no side effects) and calls the observer itself after a
    successful response. The recorder sees the real response before an unmet
    expectation rewrites it into an ``expectation`` failure.
    """

    def __init__(self, recorder: Callable[[Any, dict[str, Any]], None] | None = None):
        self._recorder = recorder

    def validate(self, request: Any) -> None:
        validate_request_expectation(request)

    def __call__(self, request: Any, response: dict[str, Any]) -> None:
        if self._recorder is not None:
            self._recorder(request, response)
        apply_request_expectation(request, response)


def validate_request_expectation(request: Any) -> None:
    """Validate a decoded request's optional ``expect`` field before dispatch."""
    if not isinstance(request, dict) or "expect" not in request:
        return
    validate_expectation(request["expect"])


def _validate_descriptor(
    value: Any, label: str, allowed: frozenset[str] | None = None
) -> None:
    if not isinstance(value, dict) or not value:
        raise JourneyExpectationError(f"{label} must be a non-empty object")
    if any(not isinstance(key, str) or not key for key in value):
        raise JourneyExpectationError(f"{label} keys must be non-empty strings")
    if allowed is not None and (unknown := set(value) - allowed):
        raise JourneyExpectationError(
            f"{label} has unsupported field(s): {', '.join(sorted(unknown))}"
        )


def validate_expectation(expectation: Any) -> None:
    """Reject a malformed expectation object with an input-facing message."""
    _validate_descriptor(expectation, "expect", _EXPECT_FIELDS)
    if "screen" in expectation:
        _validate_descriptor(expectation["screen"], "expect.screen")
    if "artifacts" in expectation:
        attachments = expectation["artifacts"]
        if not isinstance(attachments, list):
            raise JourneyExpectationError("expect.artifacts must be an array")
        for index, entry in enumerate(attachments):
            _validate_attachment_entry(entry, index)


def _validate_attachment_entry(entry: Any, index: int) -> None:
    label = f"expect.artifacts[{index}]"
    _validate_descriptor(entry, label, _ATTACHMENT_FIELDS)
    if "diagnostics" in entry and not isinstance(entry["diagnostics"], list):
        raise JourneyExpectationError(f"{label}.diagnostics must be an array")
    for field in _TEXT_FIELDS:
        if field in entry and (not isinstance(entry[field], str) or not entry[field]):
            raise JourneyExpectationError(f"{label}.{field} must be a non-empty string")
    if "readable" in entry and type(entry["readable"]) is not bool:
        raise JourneyExpectationError(f"{label}.readable must be a boolean")


def expectation_mismatches(
    expectation: dict[str, Any], response: dict[str, Any]
) -> list[dict[str, Any]]:
    """Return every screen and published attachment mismatch between expectation and response."""
    mismatches: list[dict[str, Any]] = []
    if "screen" in expectation:
        mismatches.extend(_screen_mismatches(expectation["screen"], response))
    if "artifacts" in expectation:
        mismatches.extend(_attachment_mismatches(expectation["artifacts"], response))
    return mismatches


def _json_equal(left: Any, right: Any) -> bool:
    """Compare decoded JSON values without conflating booleans and numbers."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _json_equal(left[key], right[key]) for key in left
        )
    return left == right


def _screen_mismatches(
    expected_screen: dict[str, Any], response: dict[str, Any]
) -> list[dict[str, Any]]:
    result = response.get("result")
    if not isinstance(result, dict):
        return [
            {
                "check": "screen",
                "message": "response result is not a screen object",
                "expected": expected_screen,
                "actual": result,
            }
        ]
    mismatches: list[dict[str, Any]] = []
    for key, expected in expected_screen.items():
        actual = result.get(key, _MISSING)
        if actual is _MISSING:
            mismatches.append(
                {
                    "check": f"screen.{key}",
                    "message": f"response result is missing {key!r}",
                    "expected": expected,
                }
            )
        elif not _json_equal(actual, expected):
            mismatches.append(
                {
                    "check": f"screen.{key}",
                    "expected": expected,
                    "actual": actual,
                }
            )
    return mismatches


def _attachment_mismatches(
    expected_entries: list[dict[str, Any]], response: dict[str, Any]
) -> list[dict[str, Any]]:
    raw_actual = response.get("attachments")
    if raw_actual is None:
        actual: list[Any] = []
    elif isinstance(raw_actual, list):
        actual = raw_actual
    else:
        return [
            {
                "check": "artifacts",
                "message": "response attachments is not an array",
                "actual": type(raw_actual).__name__,
            }
        ]
    mismatches: list[dict[str, Any]] = []
    if len(expected_entries) != len(actual):
        mismatches.append(
            {
                "check": "artifacts.count",
                "expected": len(expected_entries),
                "actual": len(actual),
            }
        )
    expected_unmatched, actual_unmatched, readability_issues = _unmatched_attachments(
        expected_entries, actual
    )
    for index in expected_unmatched:
        mismatches.append(
            {
                "check": "artifacts",
                "message": f"no published attachment matched expectation #{index + 1}",
                "expected": expected_entries[index],
            }
        )
    for index in actual_unmatched:
        mismatches.append(
            {
                "check": "artifacts",
                "message": f"unexpected published attachment #{index + 1}",
                "actual": _attachment_summary(
                    actual[index],
                    readability_issue=readability_issues.get(index, _MISSING),
                ),
            }
        )
    return mismatches


def _unmatched_attachments(
    expected_entries: list[dict[str, Any]], actuals: list[Any]
) -> tuple[list[int], list[int], dict[int, str | None]]:
    """Multiset-match expected descriptors to actual attachments (order-insensitive)."""
    readability_issues: dict[int, str | None] = {}

    def matches(entry: dict[str, Any], actual_index: int) -> bool:
        actual = actuals[actual_index]
        if not isinstance(actual, dict):
            return False
        for field in _METADATA_FIELDS:
            if field in entry and not _json_equal(actual.get(field), entry[field]):
                return False
        if "readable" in entry:
            if actual_index not in readability_issues:
                readability_issues[actual_index] = _attachment_readability_issue(actual)
            if (readability_issues[actual_index] is None) != entry["readable"]:
                return False
        return True

    adjacency = [
        [
            actual_index
            for actual_index in range(len(actuals))
            if matches(entry, actual_index)
        ]
        for entry in expected_entries
    ]
    assigned_actual: dict[int, int] = {}

    def augment(expected_index: int, seen: set[int]) -> bool:
        for actual_index in adjacency[expected_index]:
            if actual_index in seen:
                continue
            seen.add(actual_index)
            existing = assigned_actual.get(actual_index)
            if existing is None or augment(existing, seen):
                assigned_actual[actual_index] = expected_index
                return True
        return False

    matched_expected: set[int] = set()
    for expected_index in range(len(expected_entries)):
        if augment(expected_index, set()):
            matched_expected.add(expected_index)
    matched_actual = set(assigned_actual)
    return (
        sorted(set(range(len(expected_entries))) - matched_expected),
        sorted(set(range(len(actuals))) - matched_actual),
        readability_issues,
    )


def _attachment_summary(attachment: Any, *, readability_issue: Any = _MISSING) -> Any:
    if not isinstance(attachment, dict):
        return attachment
    summary = {
        field: attachment[field] for field in _METADATA_FIELDS if field in attachment
    }
    if readability_issue is not _MISSING:
        summary["readable"] = readability_issue is None
        if readability_issue is not None:
            summary["readability_error"] = readability_issue
    return summary


def _attachment_readability_issue(attachment: dict[str, Any]) -> str | None:
    raw_path = attachment.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        return "missing attachment path"
    path = Path(raw_path)
    try:
        if not path.is_file():
            return "file does not exist" if not path.exists() else "path is not a file"
        with path.open("rb") as stream:
            if not stream.read(1):
                return "file is empty"
        extension = (
            str(attachment.get("extension") or path.suffix).strip().lstrip(".").lower()
        )
        if extension not in {"docx", "zip"}:
            return None
        with ZipFile(path) as archive:
            bad_member = archive.testzip()
            if bad_member is not None:
                return f"corrupt archive entry: {bad_member}"
            if extension == "docx":
                document = archive.read("word/document.xml")
                if not document:
                    return "word/document.xml is empty"
                ElementTree.fromstring(document)
        return None
    except (
        BadZipFile,
        EOFError,
        ElementTree.ParseError,
        KeyError,
        NotImplementedError,
        OSError,
        RuntimeError,
        ValueError,
        zlib.error,
    ) as error:
        return f"{type(error).__name__}: {error}"


def apply_request_expectation(request: Any, response: dict[str, Any]) -> None:
    """Turn a successful response that misses its expectation into a typed failure."""
    if not isinstance(request, dict) or "expect" not in request:
        return
    expectation = request["expect"]
    if not response.get("ok"):
        return
    mismatches = expectation_mismatches(expectation, response)
    if not mismatches:
        return
    response["ok"] = False
    response["error"] = {
        "kind": str(ErrorKind.EXPECTATION),
        "message": _failure_message(mismatches),
        "details": {"mismatches": mismatches, "expectation": expectation},
    }
    response.pop("result", None)


def _failure_message(mismatches: list[dict[str, Any]]) -> str:
    first = mismatches[0]
    check = first.get("check", "expectation")
    if "message" in first:
        summary = f"{check}: {first['message']}"
    elif "actual" in first:
        summary = f"{check}: expected {first['expected']!r}, got {first['actual']!r}"
    else:
        summary = f"{check}: expected {first['expected']!r}"
    remaining = len(mismatches) - 1
    if remaining:
        summary += f" (+{remaining} more)"
    return f"journey expectation failed: {summary}"
