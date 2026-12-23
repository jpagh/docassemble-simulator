"""Real-runtime coverage for declarative journey expectations."""

from __future__ import annotations

import json
import subprocess

import pytest
from test_real_runtime import (  # noqa: F401 - fixtures registered by import
    _environment,
    family_python,
    real_python,
    real_workspace,
)

pytestmark = pytest.mark.real_runtime


def _run_journey(interpreter, root, interview, journey, *requests):
    with journey.open("w", encoding="utf-8") as stream:
        for request in (*requests, {"id": "stop", "operation": "shutdown"}):
            print(json.dumps(request), file=stream)
    completed = subprocess.run(
        [
            str(interpreter),
            "-m",
            "docassemble_simulator",
            "--root",
            str(root),
            "--offline",
            "--interview",
            interview,
            "journey",
            "--journey",
            str(journey),
            "--timeout",
            "60",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_environment(),
        timeout=180,
    )
    responses = [
        json.loads(line) for line in completed.stdout.splitlines() if line.strip()
    ]
    return completed, responses


def test_native_journey_file_enforces_screen_and_attachment_expectations(
    family_python,  # noqa: F811
    real_workspace,  # noqa: F811
    tmp_path,
):
    case = family_python
    completed, responses = _run_journey(
        case.interpreter,
        real_workspace,
        "download.yml",
        tmp_path / "download.jsonl",
        {
            "id": "start",
            "operation": "start",
            "expect": {
                "screen": {"question_text": "Done"},
                "artifacts": [
                    {
                        "filename": "local_document.docx",
                        "extension": "docx",
                        "structure": "ok",
                        "diagnostics": [],
                        "readable": True,
                    }
                ],
            },
        },
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert [response["id"] for response in responses] == ["start", "stop"]
    assert responses[0]["ok"] is True, responses[0]
    assert responses[0]["scope"]["interview"] == (
        "docassemble.regression:data/questions/download.yml"
    )
    assert responses[0]["attachments"][0]["filename"] == "local_document.docx"

    completed, responses = _run_journey(
        case.interpreter,
        real_workspace,
        "download.yml",
        tmp_path / "wrong.jsonl",
        {
            "id": "start",
            "operation": "start",
            "expect": {
                "screen": {"question_text": "Done"},
                "artifacts": [{"filename": "wrong.docx", "extension": "docx"}],
            },
        },
    )

    assert completed.returncode == 2, completed.stdout + completed.stderr
    assert responses[0]["ok"] is False
    assert responses[0]["id"] == "start"
    assert responses[0]["error"]["kind"] == "expectation"
    assert responses[0]["attachments"][0]["filename"] == "local_document.docx"
    assert "artifacts" in json.dumps(responses[0]["error"]["details"]["mismatches"])
    assert "result" not in responses[0]


def test_native_journey_file_rejects_malformed_expectation_before_side_effects(
    family_python,  # noqa: F811
    real_workspace,  # noqa: F811
    tmp_path,
):
    case = family_python
    completed, responses = _run_journey(
        case.interpreter,
        real_workspace,
        "main.yml",
        tmp_path / "malformed.jsonl",
        {"id": "start", "operation": "start"},
        {
            "id": "bad",
            "operation": "answer",
            "assignments": {"filing_date": "2020-01-01"},
            "expect": {"artifacts": {}},
        },
        {"id": "status", "operation": "status"},
    )

    assert completed.returncode == 2, completed.stdout + completed.stderr
    assert [response["id"] for response in responses] == [
        "start",
        "bad",
        "status",
        "stop",
    ]
    assert responses[0]["ok"] is True
    assert responses[1]["ok"] is False
    assert responses[1]["error"]["kind"] == "input"
    assert "expect.artifacts must be an array" in responses[1]["error"]["message"]
    assert responses[2]["ok"] is True
    assert responses[2]["result"] == responses[0]["result"]
