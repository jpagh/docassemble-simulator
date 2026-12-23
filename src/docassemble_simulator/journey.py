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
        elif actual != expected:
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
    expected_unmatched, actual_unmatched = _unmatched_attachments(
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
                "actual": _attachment_summary(actual[index]),
            }
        )
    return mismatches


def _unmatched_attachments(
    expected_entries: list[dict[str, Any]], actuals: list[Any]
) -> tuple[list[int], list[int]]:
    """Multiset-match expected descriptors to actual attachments (order-insensitive)."""
    readability: dict[int, bool] = {}

    def matches(entry: dict[str, Any], actual_index: int) -> bool:
        actual = actuals[actual_index]
        if not isinstance(actual, dict):
            return False
        for field in _METADATA_FIELDS:
            if field in entry and actual.get(field) != entry[field]:
                return False
        if "readable" in entry:
            if actual_index not in readability:
                readability[actual_index] = _attachment_readable(actual)
            if readability[actual_index] != entry["readable"]:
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
    )


def _attachment_summary(attachment: Any) -> Any:
    if not isinstance(attachment, dict):
        return attachment
    return {
        field: attachment[field] for field in _METADATA_FIELDS if field in attachment
    }


def _attachment_readable(attachment: dict[str, Any]) -> bool:
    raw_path = attachment.get("path")
    if not isinstance(raw_path, str) or not raw_path:
        return False
    path = Path(raw_path)
    try:
        if not path.is_file():
            return False
        with path.open("rb") as stream:
            stream.read(1)
        extension = str(attachment.get("extension") or path.suffix.lstrip(".")).lower()
        if extension not in {"docx", "zip"}:
            return True
        with ZipFile(path) as archive:
            if archive.testzip() is not None:
                return False
            if extension == "docx":
                document = archive.read("word/document.xml")
                if not document:
                    return False
                ElementTree.fromstring(document)
        return True
    except (
        BadZipFile,
        ElementTree.ParseError,
        KeyError,
        OSError,
        RuntimeError,
        zlib.error,
    ):
        return False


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
