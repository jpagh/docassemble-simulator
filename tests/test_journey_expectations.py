"""Declarative screen and published attachment expectations for native journey requests."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from docassemble_simulator import cli
from docassemble_simulator._outcomes import (
    ErrorKind,
    Failure,
    Outcome,
    PublishedAttachment,
)
from docassemble_simulator.execution import Answer, ExecutionScope, Status
from docassemble_simulator.journey import (
    JourneyExpectationError,
    JourneyObserver,
    apply_request_expectation,
    expectation_mismatches,
    validate_expectation,
    validate_request_expectation,
)
from docassemble_simulator.worker import Worker, serve

DOCX_MIMETYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


class FakeExecution:
    _identity = "docassemble.example:data/questions/main.yml"

    def __init__(self, tmp_path, *outcomes):
        self.scope = ExecutionScope(
            tmp_path,
            self._identity,
            "",
            tmp_path / "sessions",
            tmp_path / "sessions" / "main.pkl",
        )
        self._outcomes = list(outcomes)
        self.operations = []

    def run(self, operation):
        self.operations.append(operation)
        if self._outcomes:
            return self._outcomes.pop(0)
        return Outcome(True, {"kind": "question", "orig_sought": "done"})


def _serve(worker, observer, incoming):
    outgoing = io.StringIO()
    code = serve(worker, io.StringIO(incoming), outgoing, observer=observer)
    return code, [json.loads(line) for line in outgoing.getvalue().splitlines()]


def _write_docx(path: Path, document: str = "<document><body/></document>"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document)


def _write_zip(path: Path, members: dict[str, str] | None = None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, "w") as archive:
        for name, content in (members or {"member.txt": "content"}).items():
            archive.writestr(name, content)


def _attachment_dict(path: Path, *, extension: str | None = None) -> dict:
    extension = extension or path.suffix.lstrip(".").lower()
    return {
        "filename": path.name,
        "extension": extension,
        "mimetype": DOCX_MIMETYPE if extension == "docx" else "application/zip",
        "path": str(path),
        "uri": path.as_uri(),
        "diagnostics": [],
        "structure": "ok" if extension == "docx" else "n/a",
    }


@pytest.mark.parametrize(
    "expectation",
    [
        None,
        [],
        "screen",
        {},
        {"screen": {}},
        {"screen": []},
        {"screen": {"": 1}},
        {1: "value"},
        {"screen": {"orig_sought": "done"}, "extra": True},
        {"artifacts": {}},
        {"artifacts": [None]},
        {"artifacts": [{}]},
        {"artifacts": [{"unknown": True}]},
        {"artifacts": [{1: "value"}]},
        {"artifacts": [{"filename": ""}]},
        {"artifacts": [{"filename": 3}]},
        {"artifacts": [{"extension": None}]},
        {"artifacts": [{"mimetype": ""}]},
        {"artifacts": [{"structure": None}]},
        {"artifacts": [{"diagnostics": "none"}]},
        {"artifacts": [{"diagnostics": {}}]},
        {"artifacts": [{"readable": "yes"}]},
        {"artifacts": [{"readable": 1}]},
    ],
)
def test_malformed_expectations_are_rejected(expectation):
    with pytest.raises(JourneyExpectationError):
        validate_expectation(expectation)


def test_request_validation_ignores_requests_without_expect():
    validate_request_expectation({"operation": "start"})
    validate_request_expectation({"operation": "start", "expect": {"artifacts": []}})
    validate_request_expectation("not a request")
    validate_request_expectation(None)

    with pytest.raises(JourneyExpectationError, match="unsupported field"):
        validate_request_expectation({"operation": "start", "expect": {"bogus": True}})


def test_serve_validates_expectation_before_dispatching_the_operation(tmp_path):
    execution = FakeExecution(tmp_path, Outcome(True, {"kind": "finished"}))
    worker = Worker(tmp_path, execution=execution)
    recorded = []
    observer = JourneyObserver(
        lambda request, response: recorded.append(json.loads(json.dumps(response)))
    )

    code, responses = _serve(
        worker,
        observer,
        '{"id":"bad","operation":"answer","assignments":{"x":"1"},'
        '"expect":{"unknown":true}}\n'
        '{"id":"ok","operation":"status"}\n'
        '{"id":"stop","operation":"shutdown"}\n',
    )

    assert code == 2
    assert responses[0]["id"] == "bad"
    assert responses[0]["ok"] is False
    assert responses[0]["error"]["kind"] == "input"
    assert "unsupported field" in responses[0]["error"]["message"]
    assert not any(isinstance(operation, Answer) for operation in execution.operations)
    assert any(isinstance(operation, Status) for operation in execution.operations)
    assert [response["id"] for response in recorded] == ["ok", "stop"]


def test_screen_expectation_is_a_subset_match_and_reports_differences():
    response = {
        "ok": True,
        "result": {
            "kind": "question",
            "question_text": "Done",
            "orig_sought": "download_documents",
            "nested": {"list": [1, 2]},
            "extra": "ignored",
        },
    }
    expectation = {
        "screen": {
            "kind": "question",
            "orig_sought": "download_documents",
            "nested": {"list": [1, 2]},
        }
    }
    assert expectation_mismatches(expectation, response) == []

    mismatches = expectation_mismatches(
        {"screen": {"orig_sought": "review", "missing": 1}}, response
    )
    assert {
        "check": "screen.orig_sought",
        "expected": "review",
        "actual": "download_documents",
    } in mismatches
    assert mismatches[1]["check"] == "screen.missing"
    assert mismatches[1]["expected"] == 1
    assert "missing" in mismatches[1]["message"]

    non_screen = expectation_mismatches(
        {"screen": {"kind": "finished"}}, {"ok": True, "result": "done"}
    )
    assert non_screen[0]["check"] == "screen"
    assert "not a screen object" in non_screen[0]["message"]


def test_expectations_distinguish_booleans_from_numbers():
    response = {
        "ok": True,
        "result": {
            "dynamic_fields": False,
            "count": 1,
            "nested": {"flags": [True, 0]},
        },
        "attachments": [
            {
                "filename": "report.docx",
                "diagnostics": [{"count": 1, "fatal": False}],
            }
        ],
    }
    assert (
        expectation_mismatches(
            {
                "screen": {
                    "dynamic_fields": False,
                    "count": 1,
                    "nested": {"flags": [True, 0]},
                },
                "artifacts": [
                    {
                        "filename": "report.docx",
                        "diagnostics": [{"count": 1, "fatal": False}],
                    }
                ],
            },
            response,
        )
        == []
    )
    mismatches = expectation_mismatches(
        {
            "screen": {
                "dynamic_fields": 0,
                "count": True,
                "nested": {"flags": [1, False]},
            },
            "artifacts": [
                {
                    "filename": "report.docx",
                    "diagnostics": [{"count": True, "fatal": 0}],
                }
            ],
        },
        response,
    )
    checks = [item["check"] for item in mismatches]
    assert "screen.dynamic_fields" in checks
    assert "screen.count" in checks
    assert "screen.nested" in checks
    assert "artifacts" in checks


def test_apply_request_expectation_rewrites_only_unmet_successes():
    request = {
        "operation": "answer",
        "expect": {"screen": {"orig_sought": "download_documents"}},
    }
    passed = {
        "ok": True,
        "id": "1",
        "result": {"kind": "question", "orig_sought": "download_documents"},
    }
    apply_request_expectation(request, passed)
    assert passed["ok"] is True
    assert passed["result"]["orig_sought"] == "download_documents"

    unmet = {
        "ok": True,
        "id": "2",
        "result": {"kind": "question", "orig_sought": "review"},
        "attachments": [{"filename": "report.docx"}],
    }
    apply_request_expectation(request, unmet)
    assert unmet["ok"] is False
    assert "result" not in unmet
    assert unmet["attachments"] == [{"filename": "report.docx"}]
    assert unmet["error"]["kind"] == "expectation"
    assert unmet["error"]["details"]["expectation"] == request["expect"]
    assert unmet["error"]["details"]["mismatches"][0]["check"] == "screen.orig_sought"
    assert "orig_sought" in unmet["error"]["message"]

    failed = {
        "ok": False,
        "id": "3",
        "error": {"kind": "validation", "message": "required field", "details": {}},
    }
    apply_request_expectation(request, failed)
    assert failed["error"]["kind"] == "validation"
    assert failed["error"]["message"] == "required field"


def test_attachments_expectation_is_an_exact_order_insensitive_multiset():
    actual = [
        {
            "filename": "A.docx",
            "extension": "docx",
            "mimetype": DOCX_MIMETYPE,
            "structure": "ok",
        },
        {
            "filename": "bundle.zip",
            "extension": "zip",
            "mimetype": "application/zip",
            "structure": "n/a",
        },
    ]
    response = {"ok": True, "result": {}, "attachments": actual}
    expected = [
        {"filename": "bundle.zip", "extension": "zip", "structure": "n/a"},
        {"filename": "A.docx", "extension": "docx", "structure": "ok"},
    ]
    assert expectation_mismatches({"artifacts": expected}, response) == []

    overlapping_actual = [
        {"filename": "A.docx", "extension": "docx"},
        {"filename": "B.docx", "extension": "docx"},
    ]
    overlapping_expected = [{"extension": "docx"}, {"filename": "A.docx"}]
    assert (
        expectation_mismatches(
            {"artifacts": overlapping_expected},
            {"ok": True, "result": {}, "attachments": overlapping_actual},
        )
        == []
    )

    duplicate = expectation_mismatches(
        {"artifacts": [{"filename": "A.docx"}, {"filename": "A.docx"}]},
        {"ok": True, "result": {}, "attachments": [{"filename": "A.docx"}]},
    )
    assert {"check": "artifacts.count", "expected": 2, "actual": 1} in duplicate
    assert any(
        item.get("message") == "no published attachment matched expectation #2"
        for item in duplicate
    )

    extra = expectation_mismatches(
        {"artifacts": []},
        {"ok": True, "result": {}, "attachments": actual[:1]},
    )
    assert {"check": "artifacts.count", "expected": 0, "actual": 1} in extra
    assert any(
        item.get("message") == "unexpected published attachment #1"
        and item["actual"]["filename"] == "A.docx"
        for item in extra
    )

    missing = expectation_mismatches(
        {"artifacts": [{"filename": "A.docx"}]},
        {"ok": True, "result": {}, "attachments": []},
    )
    assert {"check": "artifacts.count", "expected": 1, "actual": 0} in missing
    assert any(
        item.get("message") == "no published attachment matched expectation #1"
        and item["expected"] == {"filename": "A.docx"}
        for item in missing
    )

    assert expectation_mismatches({"artifacts": []}, {"ok": True, "result": {}}) == []
    not_array = expectation_mismatches(
        {"artifacts": []}, {"ok": True, "result": {}, "attachments": "nope"}
    )
    assert not_array == [
        {
            "check": "artifacts",
            "message": "response attachments is not an array",
            "actual": "str",
        }
    ]


def test_attachments_readable_expectation_checks_file_and_archive_contents(tmp_path):
    docx = tmp_path / "ok.docx"
    _write_docx(docx)
    bundle = tmp_path / "ok.zip"
    _write_zip(bundle)
    plain = tmp_path / "notes.txt"
    plain.write_text("hello", encoding="utf-8")
    empty_plain = tmp_path / "empty.pdf"
    empty_plain.write_bytes(b"")
    missing_plain = tmp_path / "missing.txt"
    corrupt = tmp_path / "corrupt.docx"
    corrupt.write_text("not a zip", encoding="utf-8")
    missing = tmp_path / "missing.docx"
    malformed = tmp_path / "malformed.docx"
    _write_docx(malformed, "<not-xml")
    no_document = tmp_path / "no-document.docx"
    _write_zip(no_document, {"other.txt": "x"})

    for path, extension in (
        (docx, "docx"),
        (bundle, "zip"),
        (plain, "txt"),
        (empty_plain, "pdf"),
        (missing_plain, "txt"),
        (corrupt, "docx"),
        (corrupt, ".docx"),
        (missing, "docx"),
        (malformed, "docx"),
        (no_document, "docx"),
    ):
        response = {
            "ok": True,
            "result": {},
            "attachments": [_attachment_dict(path, extension=extension)],
        }
        expected = [
            {
                "filename": path.name,
                "extension": extension,
                "readable": True,
            }
        ]
        mismatches = expectation_mismatches({"artifacts": expected}, response)
        if path in {docx, bundle, plain}:
            assert mismatches == [], path
        else:
            assert any(
                item.get("message") == "no published attachment matched expectation #1"
                for item in mismatches
            ), path
            unexpected = [
                item
                for item in mismatches
                if item.get("message") == "unexpected published attachment #1"
            ]
            assert len(unexpected) == 1, mismatches
            assert unexpected[0]["actual"]["readable"] is False, unexpected[0]
            assert unexpected[0]["actual"]["readability_error"], unexpected[0]

    unreadable = {
        "ok": True,
        "result": {},
        "attachments": [_attachment_dict(corrupt, extension="docx")],
    }
    assert (
        expectation_mismatches(
            {
                "artifacts": [
                    {
                        "filename": corrupt.name,
                        "extension": "docx",
                        "readable": False,
                    }
                ]
            },
            unreadable,
        )
        == []
    )


def test_attachments_diagnostics_expectation_matches_and_mismatches():
    clean = {
        "ok": True,
        "result": {},
        "attachments": [{"filename": "a.docx", "diagnostics": []}],
    }
    warned = {
        "ok": True,
        "result": {},
        "attachments": [
            {
                "filename": "a.docx",
                "diagnostics": [{"kind": "docx-structure", "message": "nested"}],
            }
        ],
    }
    assert (
        expectation_mismatches(
            {"artifacts": [{"filename": "a.docx", "diagnostics": []}]}, clean
        )
        == []
    )
    mismatches = expectation_mismatches(
        {"artifacts": [{"filename": "a.docx", "diagnostics": []}]}, warned
    )
    assert any(
        item.get("message") == "no published attachment matched expectation #1"
        for item in mismatches
    )


def test_serve_isolates_unexpected_observer_validation_errors(tmp_path):
    class BrokenValidator:
        def validate(self, request):
            if isinstance(request, dict) and request.get("id") == "boom":
                raise RuntimeError("validator exploded")

        def __call__(self, request, response):
            pass

    execution = FakeExecution(tmp_path, Outcome(True, {"kind": "finished"}))
    worker = Worker(tmp_path, execution=execution)
    code, responses = _serve(
        worker,
        BrokenValidator(),
        '{"id":"boom","operation":"status"}\n'
        '{"id":"ok","operation":"status"}\n'
        '{"id":"stop","operation":"shutdown"}\n',
    )
    assert code == 2
    assert [response["id"] for response in responses] == ["boom", "ok", "stop"]
    assert responses[0]["ok"] is False
    assert responses[0]["error"]["kind"] == "input"
    assert "validator exploded" in responses[0]["error"]["message"]
    assert responses[1]["ok"] is True


def test_serve_enforces_expectations_after_recording_the_actual_response(tmp_path):
    report = tmp_path / "report.docx"
    _write_docx(report)
    attachment = PublishedAttachment(
        "report.docx",
        "docx",
        DOCX_MIMETYPE,
        report,
        report.as_uri(),
        (),
        "ok",
    )
    execution = FakeExecution(
        tmp_path,
        Outcome(
            True,
            {
                "kind": "question",
                "orig_sought": "download_documents",
                "question_text": "Done",
            },
            attachments=(attachment,),
        ),
        Outcome(
            True,
            {"kind": "question", "orig_sought": "review"},
            attachments=(attachment,),
        ),
        Outcome(
            False,
            error=Failure(ErrorKind.VALIDATION, "required fields missing", {}),
        ),
    )
    worker = Worker(tmp_path, execution=execution)
    recorded = []
    observer = JourneyObserver(
        lambda request, response: recorded.append(
            (request["id"], response["ok"], "result" in response)
        )
    )
    requests = [
        {
            "id": "pass",
            "operation": "answer",
            "assignments": {"x": "1"},
            "expect": {
                "screen": {"orig_sought": "download_documents"},
                "artifacts": [
                    {
                        "filename": "report.docx",
                        "extension": "docx",
                        "structure": "ok",
                        "readable": True,
                    }
                ],
            },
        },
        {
            "id": "mismatch",
            "operation": "answer",
            "assignments": {"x": "1"},
            "expect": {"screen": {"orig_sought": "download_documents"}},
        },
        {
            "id": "failed",
            "operation": "answer",
            "assignments": {"x": "1"},
            "expect": {"screen": {"orig_sought": "review"}},
        },
        {"id": "stop", "operation": "shutdown"},
    ]

    code, responses = _serve(
        worker,
        observer,
        "".join(json.dumps(request) + "\n" for request in requests),
    )

    assert code == 2
    by_id = {response["id"]: response for response in responses}
    assert by_id["pass"]["ok"] is True
    assert by_id["pass"]["result"]["orig_sought"] == "download_documents"
    assert by_id["pass"]["attachments"][0]["filename"] == "report.docx"
    assert by_id["mismatch"]["ok"] is False
    assert by_id["mismatch"]["id"] == "mismatch"
    assert by_id["mismatch"]["scope"]["interview"] == FakeExecution._identity
    assert by_id["mismatch"]["error"]["kind"] == "expectation"
    assert "result" not in by_id["mismatch"]
    assert by_id["mismatch"]["attachments"][0]["filename"] == "report.docx"
    assert by_id["failed"]["ok"] is False
    assert by_id["failed"]["error"]["kind"] == "validation"
    assert by_id["failed"]["error"]["message"] == "required fields missing"
    assert ("pass", True, True) in recorded
    assert ("mismatch", True, True) in recorded
    assert ("failed", False, False) in recorded


def test_worker_command_wraps_the_journey_recorder_in_an_expectation_observer(
    monkeypatch, tmp_path
):
    import docassemble_simulator.worker as worker_module

    seen = {}

    class FakeWorker:
        closed = False

        def __init__(self, *args, **kwargs):
            pass

    def fake_serve(worker, stream, output, observer=None):
        seen["observer"] = observer
        return 0

    monkeypatch.setattr(worker_module, "Worker", FakeWorker)
    monkeypatch.setattr(worker_module, "serve", fake_serve)
    args = SimpleNamespace(
        session_root=str(tmp_path / "sessions"),
        journey=None,
        interview=None,
        timeout=1.0,
        timings=False,
        project_root=None,
        _worker_protocol_stdout=io.StringIO(),
    )

    assert cli.cmd_worker(args, tmp_path) == 0
    assert isinstance(seen["observer"], JourneyObserver)
