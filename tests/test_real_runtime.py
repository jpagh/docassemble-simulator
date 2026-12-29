from __future__ import annotations

import json
import os
import queue
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import warnings
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache
from pathlib import Path
from zipfile import ZipFile

import pytest

from docassemble_simulator import compatibility

pytestmark = pytest.mark.real_runtime


class RuntimeProbe(str, Enum):
    """Capability marker distinguishing the supported runtime families."""

    MODERN = "modern"
    LEGACY = "legacy"
    UNKNOWN = "unknown"


MODERN = RuntimeProbe.MODERN
LEGACY = RuntimeProbe.LEGACY
UNKNOWN = RuntimeProbe.UNKNOWN


@dataclass(frozen=True)
class RuntimeFamily:
    """One supported docassemble runtime family under test."""

    label: str  # "1.10+" or "1.9.x" for failure messages
    interpreter: Path
    probe: RuntimeProbe


def _family_probe_cmd():
    # Capability probe, not version branching: every supported family
    # provides docassemble.base; the thread_context marker distinguishes the
    # modern interface from the legacy one.
    return (
        "import docassemble.base, importlib.util; "
        "print('modern' if importlib.util.find_spec("
        "'docassemble.base.thread_context') is not None else 'legacy')"
    )


@lru_cache(maxsize=8)
def _run_family_probe(interpreter_path: str) -> tuple[int, str, str]:
    completed = subprocess.run(
        [interpreter_path, "-c", _family_probe_cmd()],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode, completed.stdout, completed.stderr


def _query_family(interpreter, *, strict, env_var="") -> RuntimeProbe:
    """Return MODERN/LEGACY for an interpreter, or UNKNOWN when lax."""
    returncode, stdout, stderr = _run_family_probe(str(interpreter))
    if returncode:
        if not strict:
            return UNKNOWN
        message = (stderr or stdout).strip()
        if env_var and os.environ.get(env_var):
            pytest.fail(
                "the configured real-runtime interpreter cannot import the "
                "docassemble runtime: " + message
            )
        pytest.skip(
            "docassemble runtime is not installed in the pytest interpreter: " + message
        )
    return (
        RuntimeProbe.MODERN
        if stdout.strip() == RuntimeProbe.MODERN.value
        else RuntimeProbe.LEGACY
    )


def _probe_interpreter(env_var, description):
    configured = os.environ.get(env_var)
    interpreter = Path(configured or sys.executable).expanduser().absolute()
    if not interpreter.is_file():
        if configured:
            pytest.fail(f"real-runtime interpreter does not exist: {interpreter}")
        pytest.skip(f"set {env_var} to a {description} target-package interpreter")
    _query_family(interpreter, strict=True, env_var=env_var)
    return interpreter


@pytest.fixture
def real_python():
    # Run against the interpreter executing pytest by default.  The override
    # remains useful for a separately provisioned target package.
    interpreter = _probe_interpreter("DASIMULATOR_REAL_PYTHON", "1.10.18+")
    if _runtime_family(interpreter) != MODERN:
        pytest.fail(
            "docassemble 1.9.x is no longer supported: provision a 1.10.18+ "
            "target-package interpreter (see docs/runtime-compatibility.md)"
        )
    return interpreter


def _runtime_family(interpreter):
    return _query_family(interpreter, strict=False)


def _assert_family_interpreter(case: RuntimeFamily) -> None:
    """The provisioned interpreter must expose the expected family."""
    assert _runtime_family(case.interpreter) == case.probe, (
        f"{case.label} interpreter does not expose the expected runtime family"
    )


def _assert_question_screen(screen, case: RuntimeFamily) -> None:
    """The stable snake-case screen shape holds for either family."""
    assert screen["kind"] == "question", case.label
    assert screen["question_text"], case.label
    for leaked in ("questionText", "subquestionText", "continueLabel"):
        assert leaked not in screen, (case.label, leaked)


@pytest.fixture
def family_python(real_python):
    """The single supported docassemble runtime family.

    The fixture keeps its name so the contract tests read the same as they did
    when a legacy entry existed; docassemble 1.9.x is no longer provisioned or
    supported (see docs/adr/0020-drop-docassemble-1-9-and-python-before-3-12.md).
    """
    return RuntimeFamily("1.10+", real_python, MODERN)


@pytest.fixture
def real_workspace(tmp_path, real_python):
    package = tmp_path / "docassemble" / "regression"
    questions = package / "data" / "questions"
    templates = package / "data" / "templates"
    questions.mkdir(parents=True)
    templates.mkdir()
    (package / "__init__.py").write_text("")
    (package / "helpers.py").write_text(
        "def declared_helper(value):\n    return f'declared:{value}'\n"
    )
    (questions / "main.yml").write_text(
        "---\n"
        "modules:\n"
        "  - docassemble.regression.helpers\n"
        "---\n"
        "mandatory: True\n"
        "question: Dates\n"
        "fields:\n"
        "  - Filing date: filing_date\n"
        "    datatype: date\n"
        "    required: False\n"
        "  - Caption: caption\n"
        "    required: False\n"
    )
    (questions / "generic.yml").write_text(
        "---\n"
        "objects:\n"
        "  - rav: DAObject\n"
        "---\n"
        "generic object: DAObject\n"
        "question: |\n"
        "  What is the date?\n"
        "fields:\n"
        "  - label: no label\n"
        "    field: x.date\n"
        "    datatype: date\n"
        "---\n"
        "mandatory: True\n"
        "question: Start\n"
        "fields:\n"
        "  - Start: start\n"
        "---\n"
        "mandatory: True\n"
        "code: |\n"
        "  rav = DAObject()\n"
        "---\n"
        "mandatory: True\n"
        "question: Summary\n"
        "subquestion: |\n"
        "  Date: ${ rav.date }\n"
    )
    (questions / "generic-nested.yml").write_text(
        "---\n"
        "objects:\n"
        "  - rav: DAObject\n"
        "  - rav.cos: DAObject\n"
        "---\n"
        "generic object: DAObject\n"
        "question: |\n"
        "  What is the date?\n"
        "fields:\n"
        "  - label: no label\n"
        "    field: x.date\n"
        "    datatype: date\n"
        "---\n"
        "mandatory: True\n"
        "question: Start\n"
        "fields:\n"
        "  - Start: start\n"
        "---\n"
        "mandatory: True\n"
        "code: |\n"
        "  rav = DAObject()\n"
        "  rav.cos = DAObject()\n"
        "---\n"
        "mandatory: True\n"
        "question: Summary\n"
        "subquestion: |\n"
        "  ${ rav.cos.date }\n"
    )
    (questions / "generic-code-root.yml").write_text(
        "---\n"
        "code: |\n"
        "  T = DAObject()\n"
        "---\n"
        "objects:\n"
        "  - T.miscellaneous: DAObject\n"
        "  - T.miscellaneous.rav: DAObject\n"
        "---\n"
        "generic object: DAObject\n"
        "question: |\n"
        "  What is the date?\n"
        "fields:\n"
        "  - label: no label\n"
        "    field: x.date\n"
        "    datatype: date\n"
        "---\n"
        "mandatory: True\n"
        "question: Start\n"
        "fields:\n"
        "  - Start: start\n"
        "---\n"
        "mandatory: True\n"
        "question: Summary\n"
        "subquestion: |\n"
        "  ${ T.miscellaneous.rav.date }\n"
    )
    (questions / "resolution.yml").write_text(
        "---\n"
        "modules:\n"
        "  - docassemble.regression.helpers\n"
        "---\n"
        "order:\n"
        "  - resolution-helper\n"
        "  - resolution-fallback\n"
        "---\n"
        "id: resolution-helper\n"
        "mandatory: True\n"
        "if: declared_helper('ready') == 'declared:ready'\n"
        "question: Helper-backed candidate\n"
        "fields:\n"
        "  - Value: resolution_value\n"
        "---\n"
        "id: resolution-fallback\n"
        "mandatory: True\n"
        "if: declared_helper('missing') == 'declared:missing'\n"
        "question: Fallback candidate\n"
        "fields:\n"
        "  - Value: resolution_value\n"
    )
    (questions / "resolution-unknown.yml").write_text(
        "---\n"
        "mandatory: True\n"
        "question: Resolution seed\n"
        "fields:\n"
        "  - Seed: resolution_seed\n"
        "---\n"
        "id: unknown-first\n"
        "if: missing_resolution_guard == 'one'\n"
        "question: Unknown first\n"
        "fields:\n"
        "  - Value: unresolved_resolution_value\n"
        "---\n"
        "id: unknown-second\n"
        "if: missing_resolution_guard == 'one'\n"
        "question: Unknown second\n"
        "fields:\n"
        "  - Value: unresolved_resolution_value\n"
    )
    (questions / "background.yml").write_text(
        "---\n"
        "mandatory: True\n"
        "question: Greeter\n"
        "fields:\n"
        "  - Your name: user_name\n"
        "---\n"
        "code: |\n"
        "  greeting_task = background_action('shout_name')\n"
        "  greeting = greeting_task.get()\n"
        "---\n"
        "mandatory: True\n"
        "question: Result\n"
        "subquestion: ${ greeting }\n"
        "---\n"
        "event: shout_name\n"
        "code: |\n"
        "  background_response('hi:' + user_name)\n"
    )
    (questions / "download.yml").write_text(
        "---\n"
        "modules:\n"
        "  - docassemble.regression.helpers\n"
        "---\n"
        "mandatory: True\n"
        "code: |\n"
        "  final_document\n"
        "---\n"
        "attachment:\n"
        "  name: Local document\n"
        "  filename: local_document\n"
        "  variable name: final_document\n"
        "  docx template file: helpers.docx\n"
        "  valid formats:\n"
        "    - docx\n"
        "---\n"
        "mandatory: True\n"
        "question: Done\n"
        "subquestion: |\n"
        '  <a href="${ final_document.docx.url_for() }">Download</a>\n'
    )
    (questions / "cyclic.yml").write_text(
        "---\n"
        "mandatory: True\n"
        "code: |\n"
        "  M.a = DAObject()\n"
        "  M.b = DAObject()\n"
        "  M.c = DAObject()\n"
        "  M.d = DAObject()\n"
        "  M.a.b = M.b\n"
        "  M.a.c = M.c\n"
        "  M.a.d = M.d\n"
        "  M.b.a = M.a\n"
        "  M.b.c = M.c\n"
        "  M.b.d = M.d\n"
        "  M.c.a = M.a\n"
        "  M.c.b = M.b\n"
        "  M.c.d = M.d\n"
        "  M.d.a = M.a\n"
        "  M.d.b = M.b\n"
        "  M.d.c = M.c\n"
        "---\n"
        "mandatory: True\n"
        "code: |\n"
        "  no_such_variable_xyz\n"
    )
    (questions / "al-bundle.yml").write_text(
        "---\n"
        "include:\n"
        "  - docassemble.AssemblyLine:assembly_line.yml\n"
        "---\n"
        "objects:\n"
        "  - test_doc: ALDocument.using(title='Test', filename='test', "
        "enabled=True, has_addendum=False)\n"
        "  - test_doc2: ALDocument.using(title='Test Two', filename='test2', "
        "enabled=True, has_addendum=False)\n"
        "  - test_bundle: ALDocumentBundle.using(title='Bundle', "
        "filename='bundle', elements=[test_doc, test_doc2])\n"
        "---\n"
        "attachment:\n"
        "  name: Test document\n"
        "  variable name: test_doc[i]\n"
        "  docx template file: bundle.docx\n"
        "---\n"
        "attachment:\n"
        "  name: Test document two\n"
        "  variable name: test_doc2[i]\n"
        "  docx template file: bundle.docx\n"
        "---\n"
        "mandatory: True\n"
        "question: Name\n"
        "fields:\n"
        "  - Name: bundle_user_name\n"
        "---\n"
        "mandatory: True\n"
        "code: |\n"
        "  test_bundle.generate_downloads_task = background_action("
        "test_bundle.attr_name('create_downloads'))\n"
        "---\n"
        "mandatory: True\n"
        "question: Waiting\n"
        "subquestion: |\n"
        "  ready: ${ test_bundle.generate_downloads_task.ready() }\n"
        "fields:\n"
        "  - Task ready: bundle_task_ready\n"
        "    required: False\n"
        "---\n"
        "mandatory: True\n"
        "question: Done\n"
        "subquestion: |\n"
        "  ${ test_bundle.download_list_html(format='pdf', include_zip=True, "
        "include_full_pdf=True, zip_format='pdf', zip_include_pdf=True) }\n"
    )
    generator = """
import sys
from pathlib import Path
from docx import Document

templates = Path(sys.argv[1])
contents = {
    "helpers.docx": "{{ currency(1234.5) }}|{{ redact('secret') }}|{{ nice_number(2) }}|{{ capitalize('hello') }}|{{ declared_helper('x') }}|{{ format_date(as_datetime('2026-08-26'), 'MM/dd/yyyy') }}",
    "date.docx": "{{ filing_date.format('MM/dd/yyyy') }}|{{ caption }}",
    "bundle.docx": "Generated bundle document for {{ bundle_user_name }}.",
}
for name, text in contents.items():
    document = Document()
    document.add_paragraph(text)
    document.save(templates / name)
"""
    generated = subprocess.run(
        [str(real_python), "-c", generator, str(templates)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert generated.returncode == 0, generated.stdout + generated.stderr
    fixture = tmp_path / "fixture.py"
    fixture.write_text("fixture_value = 'loaded'\n")
    return tmp_path


BIRTHDATE_METADATA_FIXTURE = (
    "---\n"
    "id: simulator-birthdate-fixture\n"
    "mandatory: True\n"
    "question: |\n"
    "  Compatibility birthdate\n"
    "fields:\n"
    "  - Birthdate: simulator_probe_birthdate\n"
    "    datatype: BirthDate\n"
    "    alMonthLabel: ${ word('Month') }\n"
    "    alDayLabel: ${ word('Day') }\n"
    "    alYearLabel: ${ word('Year') }\n"
)

ASSEMBLYLINE_TARGET_FIXTURE = (
    "---\n"
    "include:\n"
    "  - docassemble.AssemblyLine:assembly_line.yml\n"
    "---\n"
    "objects:\n"
    "  - target_client: DAObject\n"
    "---\n"
    "generic object: DAObject\n"
    "question: |\n"
    "  What is the date?\n"
    "fields:\n"
    "  - label: no label\n"
    "    field: x.date\n"
    "    datatype: date\n"
    "---\n"
    "mandatory: True\n"
    "question: |\n"
    "  AssemblyLine-backed target start\n"
    "fields:\n"
    "  - Name: target_user_name\n"
    "  - Do you want to provide a date?: target_wants_date\n"
    "    datatype: yesno\n"
    "---\n"
    "mandatory: True\n"
    "question: |\n"
    "  Target summary\n"
    "subquestion: |\n"
    "  % if target_wants_date:\n"
    "  ${ target_client.date }\n"
    "  % else:\n"
    "  No date provided.\n"
    "  % endif\n"
)

MISSING_INCLUDE_FIXTURE = (
    "---\n"
    "include:\n"
    "  - docassemble.AssemblyLine:does-not-exist.yml\n"
    "---\n"
    "mandatory: True\n"
    "question: |\n"
    "  Missing include\n"
    "fields:\n"
    "  - Name: missing_user_name\n"
)


@pytest.fixture
def assemblyline_workspace(tmp_path):
    """A minimal AssemblyLine compatibility reproducer plus a target smoke path."""
    package = tmp_path / "docassemble" / "altarget"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (questions / "birthdate.yml").write_text(BIRTHDATE_METADATA_FIXTURE)
    (questions / "main.yml").write_text(ASSEMBLYLINE_TARGET_FIXTURE)
    (questions / "missing-include.yml").write_text(MISSING_INCLUDE_FIXTURE)
    return tmp_path


@pytest.fixture
def incompatible_assemblyline_workspace(tmp_path):
    """A workspace-local ALToolbox whose BirthDate lacks mako parameters.

    The installed distribution metadata still marks AssemblyLine as present,
    so the compatibility probe runs and the real compiler rejects the
    standard field metadata.
    """
    package = tmp_path / "docassemble" / "altarget"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (questions / "birthdate.yml").write_text(BIRTHDATE_METADATA_FIXTURE)
    toolbox = tmp_path / "docassemble" / "ALToolbox"
    toolbox.mkdir()
    (toolbox / "__init__.py").write_text("")
    (toolbox / "ThreePartsDate.py").write_text(
        "from docassemble.base.util import CustomDataType\n\n\n"
        "class BirthDate(CustomDataType):\n"
        '    name = "BirthDate"\n'
        '    input_type = "BirthDate"\n'
    )
    return tmp_path


def _environment():
    root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    python_path = [str(root / "src")]
    if environment.get("PYTHONPATH"):
        python_path.append(environment["PYTHONPATH"])
    environment["PYTHONPATH"] = os.pathsep.join(python_path)
    # A module warns while it is *compiled*, so a third-party package with an
    # invalid escape sequence or a `break` in a `finally` block writes to
    # stderr on its first import after a reinstall, then stays silent once its
    # bytecode is cached. That is environment noise, not simulator output, and
    # the stderr assertions in _run/_command are about the latter. Appended
    # filters take precedence, so an outer PYTHONWARNINGS setting survives.
    filters = (
        [environment["PYTHONWARNINGS"]] if environment.get("PYTHONWARNINGS") else []
    )
    filters.append("ignore::SyntaxWarning")
    environment["PYTHONWARNINGS"] = ",".join(filters)
    return environment


def _run(
    real_python,
    root,
    *arguments,
    expected_code=0,
    timeout=120,
    stderr_contains=None,
):
    completed = subprocess.run(
        [
            str(real_python),
            "-m",
            "docassemble_simulator",
            "--root",
            str(root),
            "--json",
            *arguments,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_environment(),
        timeout=timeout,
    )
    assert completed.returncode == expected_code, completed.stdout + completed.stderr
    if stderr_contains is None:
        assert completed.stderr == ""
    else:
        assert stderr_contains in completed.stderr
    return json.loads(completed.stdout)


def _run_human(real_python, root, *arguments, expected_code):
    completed = subprocess.run(
        [
            str(real_python),
            "-m",
            "docassemble_simulator",
            "--root",
            str(root),
            *arguments,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_environment(),
        timeout=180,
    )
    assert completed.returncode == expected_code, completed.stdout + completed.stderr
    return completed.stdout + completed.stderr


_WORKER_EXIT = object()

# How long a bounded stderr wait may take before it fails the journey. The
# diagnostic is written by the worker process, not the drain thread, so a
# generous bound only ever costs time on a genuine failure.
_STDERR_WAIT = 30.0

# How long ``close()`` waits for the shutdown answer that a teardown abort
# must follow. It only ever costs time on a worker that died before answering.
_SHUTDOWN_WAIT = 10.0

# ONNX Runtime's 1DS telemetry teardown can write this line just before
# aborting during native static destruction (see runtime-compatibility.md).
# It happens intermittently on both supported families and is
# written after the shutdown response, so it is teardown noise from the runtime
# rather than authored interview output: a journey whose worker died this way is
# not held to the empty-stderr guarantee, and the abort is reported as a warning
# so it stays visible in the gate's summary.
_RUNTIME_ABORT = "libc++abi: terminating due to uncaught exception"
# The rest of the one known teardown abort: libc++abi appends the exception's
# ``what()``, which is the recursive-mutex failure. Both halves are required,
# so an unrelated native abort that merely carries the libc++abi prefix is
# still an unexpected death.
_RUNTIME_ABORT_LOCK = "recursive_mutex lock failed"
# The complete known teardown line. It is matched as a whole so a prefixed,
# suffixed, or otherwise contaminated line cannot qualify as the tolerated
# wart; a new variant fails the test loudly with the stderr attached.
_KNOWN_TEARDOWN_ABORT = (
    _RUNTIME_ABORT
    + " of type std::__1::system_error: "
    + _RUNTIME_ABORT_LOCK
    + ": Invalid argument"
)


def _signal_death(returncode) -> str:
    """Describe a signal return code for a failure message."""
    number = -int(returncode)
    try:
        return f"signal {number} ({signal.Signals(number).name})"
    except ValueError:
        return f"signal {number}"


class WorkerJourney:
    """One persistent ``sim worker`` process for a branching runtime drive.

    The process compiles the interview once and serves every later operation in
    a fraction of a per-command startup, so a multi-operation scenario costs
    one interpreter start instead of one per command. Requests are written one
    line at a time and one response is read back, so a drive can branch on the
    screen it just received instead of committing to a pre-written journey
    file. Authored output is drained from stderr on a thread so it can neither
    deadlock the pipe nor be mistaken for a protocol frame.

    That drain thread is asynchronous, so ``stderr_text()`` is only a snapshot:
    use ``wait_for_stderr()`` when a response is expected to have produced a
    diagnostic. ``close()`` joins the process and the drain before checking
    stderr, so a journey that produced output nobody expected fails there
    unless the test declared it with ``allow_stderr()``; a worker that aborted
    at interpreter teardown reports its runtime abort as a warning instead
    (see ``_RUNTIME_ABORT``). The caller declares the runtime family
    (``family=case.probe``) so a journey that never declared one cannot claim
    the exemption; the harness never guesses the family from the interpreter
    path.

    ``SimulatorRunner`` (ADR-0017) is not reused here on purpose. It returns
    transport failures (timeout, crash, unusable frame) as typed ``ok: false``
    responses, which is right for a client and wrong for a contract harness: a
    hung or crashed worker must fail the test with its drained stderr attached,
    not arrive as one more interview-shaped outcome. It also inherits stderr
    rather than capturing it, and it owns workspace isolation, config layers,
    and ``PYTHONUNBUFFERED`` environment handling this harness must not adopt.
    """

    def __init__(
        self,
        interpreter,
        root,
        *,
        family=UNKNOWN,
        interview=None,
        session_root=None,
        arguments=(),
        operation_timeout=120.0,
        response_timeout=120.0,
    ):
        self.interpreter = Path(interpreter)
        self.family = family
        self.root = Path(root)
        self.session_root = (
            Path(session_root)
            if session_root is not None
            else self.root / ".simulator" / "sessions"
        )
        self.response_timeout = response_timeout
        self.operation_timeout = operation_timeout
        self._responses: queue.Queue = queue.Queue()
        self._stderr: list[str] = []
        self._allowed_stderr: list[str] = []
        self._aborted_at_exit = False
        self._shutdown_acknowledged = False
        self._closed = False
        self._sequence = 0
        command = [
            str(self.interpreter),
            "-m",
            "docassemble_simulator",
            "--root",
            str(self.root),
            *(["--interview", interview] if interview else []),
            *arguments,
            "worker",
            "--session-root",
            str(self.session_root),
            "--timeout",
            str(operation_timeout),
        ]
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=_environment(),
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name="worker-journey-stderr", daemon=True
        )
        self._stdout_thread = threading.Thread(
            target=self._drain_stdout, name="worker-journey-stdout", daemon=True
        )
        self._stderr_thread.start()
        self._stdout_thread.start()

    # -- transport ---------------------------------------------------------
    def _drain_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            self._stderr.append(line)

    def _drain_stdout(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self._responses.put(line)
        self._responses.put(_WORKER_EXIT)

    def stderr_text(self) -> str:
        """A snapshot of the diagnostics drained so far; may still grow."""
        return "".join(self._stderr)

    def wait_for_stderr(self, text: str, *, timeout: float = _STDERR_WAIT) -> str:
        """Return the drained stderr once it contains ``text``.

        A response only proves the operation ran, not that the drain thread has
        consumed the diagnostics it wrote, so this is the deterministic accessor
        for asserting on authored output. It fails the journey with the drained
        stderr attached once the deadline passes or the worker is gone.
        """
        deadline = time.monotonic() + timeout
        while True:
            drained = self.stderr_text()
            if text in drained:
                return drained
            if time.monotonic() >= deadline or not self._stderr_thread.is_alive():
                raise AssertionError(
                    self.failure_message(
                        f"worker stderr never reported {text!r} within {timeout:g}s"
                    )
                )
            time.sleep(0.05)

    def allow_stderr(self, text: str) -> None:
        """Declare authored output this journey is expected to write.

        ``close()`` fails a journey that leaves stderr empty of anything it did
        not expect, which is the guarantee the migrated per-command runs had.
        Tests whose subject *is* a diagnostic declare it here.
        """
        self._allowed_stderr.append(text)

    def assert_no_unexpected_stderr(self) -> None:
        """Fail unless every stderr line was declared with ``allow_stderr``.

        A worker that died by the one known teardown abort reports that abort
        as a warning instead (see ``_is_known_teardown_abort``); every other
        signal death is an unexpected death even when it wrote nothing.
        """
        if self._aborted_at_exit:
            warnings.warn(
                self.failure_message("worker journey aborted at exit"),
                RuntimeWarning,
                stacklevel=2,
            )
            return
        returncode = self.process.returncode
        if returncode is not None and returncode < 0:
            raise AssertionError(
                self.failure_message(
                    f"unexpected worker death from {_signal_death(returncode)}"
                )
            )
        unexpected = [
            line
            for line in self._stderr
            if line.strip()
            and not any(allowed in line for allowed in self._allowed_stderr)
        ]
        assert not unexpected, self.failure_message(
            "unexpected worker stderr:\n" + "".join(unexpected)
        )

    def _is_known_teardown_abort(self) -> bool:
        """Whether the worker died by the one known interpreter teardown abort.

        Every condition is required, because the exemption trades a checked
        guarantee for a tolerated runtime wart: the journey declared a runtime
        family (an undeclared journey cannot claim it), the worker answered
        ``shutdown`` before it died, its return code is exactly ``-SIGABRT``,
        and its non-empty stderr consists only of the exact known teardown line
        (the whole libc++abi abort message carrying the recursive-mutex
        failure). The abort is native to the runtime and has been observed on
        both supported families, so either declaration qualifies. Any other
        signal, an abort before the shutdown answer, empty stderr, a prefixed
        or suffixed line, or the generic libc++abi prefix without the mutex
        message is an unexpected death instead.
        """
        if self.family not in (LEGACY, MODERN):
            return False
        if not self._shutdown_acknowledged:
            return False
        if self.process.returncode != -signal.SIGABRT:
            return False
        lines = [line for line in self._stderr if line.strip()]
        if not lines:
            return False
        return all(line.strip() == _KNOWN_TEARDOWN_ABORT for line in lines)

    def failure_message(self, reason: str) -> str:
        return (
            f"{reason}\n"
            f"interpreter: {self.interpreter}\n"
            f"worker stderr:\n{self.stderr_text()}"
        )

    def request(self, operation: str, **fields):
        """Send one operation and wait for its single protocol response."""
        self._sequence += 1
        request = {"id": str(self._sequence), "operation": operation, **fields}
        payload = json.dumps(request) + "\n"
        try:
            assert self.process.stdin is not None
            self.process.stdin.write(payload)
            self.process.stdin.flush()
        except (BrokenPipeError, ValueError) as error:
            raise AssertionError(
                self.failure_message(
                    f"worker stdin rejected a {operation} request: {error}"
                )
            ) from error
        try:
            line = self._responses.get(timeout=self.response_timeout)
        except queue.Empty:
            raise AssertionError(
                self.failure_message(
                    f"worker did not answer {operation} within "
                    f"{self.response_timeout:g}s"
                )
            )
        if line is _WORKER_EXIT:
            raise AssertionError(
                self.failure_message(f"worker exited before answering {operation}")
            )
        response = json.loads(line)
        assert response["id"] == request["id"], self.failure_message(
            f"worker answered {response['id']!r} for {request['id']!r}"
        )
        return response

    # -- operation helpers -------------------------------------------------
    def start(self):
        return self.request("start")

    def status(self):
        return self.request("status")

    def refresh(self):
        return self.request("refresh")

    def answer(self, *assignments, **options):
        if assignments:
            options["assignments"] = list(assignments)
        return self.request("answer", **options)

    def seek(self, variable, **options):
        return self.request("seek", variable=variable, **options)

    def evaluate(self, expression):
        return self.request("eval", expression=expression)

    def execute(self, code, *, assemble=True):
        return self.request("exec", code=code, assemble=assemble)

    def seed(self, code, *, assemble=False):
        return self.request("seed", code=code, assemble=assemble)

    # -- lifecycle ---------------------------------------------------------
    def _send_shutdown(self) -> None:
        """Ask the worker to stop and record its shutdown acknowledgment.

        The teardown-abort exemption requires proof that the abort happened at
        interpreter teardown rather than mid-operation, and the shutdown answer
        is that proof. Requests are strictly synchronous, so an outstanding
        shutdown is answered by the next frame; a worker that died first puts
        the exit marker there instead and is left unacknowledged.
        """
        if self.process.poll() is not None:
            return
        try:
            assert self.process.stdin is not None
            self.process.stdin.write('{"id":"shutdown","operation":"shutdown"}\n')
            self.process.stdin.flush()
        except (BrokenPipeError, ValueError):
            return
        try:
            line = self._responses.get(timeout=_SHUTDOWN_WAIT)
        except queue.Empty:
            return
        if line is _WORKER_EXIT:
            return
        response = json.loads(line)
        self._shutdown_acknowledged = bool(
            response.get("ok") and response.get("id") == "shutdown"
        )

    def close(self) -> None:
        """Stop the worker, drain its streams, and check its stderr."""
        if self._closed:
            return
        self._closed = True
        self._send_shutdown()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
        # Join the drains before closing the pipes: once the process is gone
        # every buffered diagnostic is in ``self._stderr``, and the snapshot
        # close() asserts on is then deterministic.
        self._stderr_thread.join(timeout=5)
        self._stdout_thread.join(timeout=5)
        alive_drains = [
            thread.name
            for thread in (self._stderr_thread, self._stdout_thread)
            if thread.is_alive()
        ]
        assert not alive_drains, self.failure_message(
            f"worker stream drains still alive; output may be incomplete: {alive_drains}"
        )
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        self._aborted_at_exit = self._is_known_teardown_abort()
        self.assert_no_unexpected_stderr()


@pytest.fixture
def worker_journey():
    """Start persistent workers and close every one, including after failures."""
    journeys: list[WorkerJourney] = []

    def start(interpreter, root, **options):
        journey = WorkerJourney(interpreter, root, **options)
        journeys.append(journey)
        return journey

    try:
        yield start
    finally:
        for journey in journeys:
            journey.close()


@lru_cache(maxsize=8)
def _assemblyline_available_for_path(interpreter_path: str) -> bool:
    completed = subprocess.run(
        [
            interpreter_path,
            "-c",
            (
                "import importlib.metadata as m; "
                "m.version('docassemble-assemblyline'); "
                "m.version('docassemble-altoolbox')"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return completed.returncode == 0


def _assemblyline_available(interpreter) -> bool:
    return _assemblyline_available_for_path(str(interpreter))


def _module_file(interpreter, module_name) -> Path:
    completed = subprocess.run(
        [
            str(interpreter),
            "-c",
            (
                "import importlib.util as u, sys; "
                f"print(u.find_spec('{module_name}').origin)"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return Path(completed.stdout.strip())


def _document_xml(path):
    with ZipFile(path) as archive:
        return archive.read("word/document.xml").decode("utf-8")


def _assert_helper_output(path):
    xml = _document_xml(path)
    for expected in (
        "$1,234.50",
        "██████",
        "two",
        "Hello",
        "declared:x",
        "08/26/2026",
    ):
        assert expected in xml


@pytest.mark.parametrize("source_policy", ["copy", "symlink"])
def test_runner_preserves_ancestor_configuration_for_isolated_policies(
    family_python, tmp_path, source_policy
):
    """The isolated runner resolves the original project's ancestor layers.

    A copied or symlinked workspace must discover the same ancestor/project
    configuration, and resolve the same effective values and fingerprint, as a
    one-shot invocation on the original project.
    """
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    project = tmp_path / "original"
    package = project / "docassemble" / "regression"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (questions / "main.yml").write_text(
        "---\nmandatory: True\nquestion: Start\nfields:\n  - Start: start\n"
    )
    (tmp_path / "simulator.toml").write_text('timezone = "UTC"\n', encoding="utf-8")
    (project / "simulator.toml").write_text(
        'timezone = "America/Chicago"\n', encoding="utf-8"
    )

    expected = _run(interpreter, project, "config", "--offline")
    assert expected["ok"], (label, expected)
    assert expected["result"]["effective"]["timezone"] == "America/Chicago", (
        label,
        expected,
    )

    from docassemble_simulator import SimulatorRunner

    with SimulatorRunner(
        project,
        interview="docassemble.regression:data/questions/main.yml",
        python=interpreter,
        source_policy=source_policy,
        offline=True,
        timeout=60,
    ) as runner:
        config_response = runner.request("config")
        ping = runner.request("ping")

    assert config_response.ok, (label, source_policy, config_response)
    assert ping.ok, (label, source_policy, ping)
    assert config_response.result["effective"] == expected["result"]["effective"], (
        label,
        source_policy,
        config_response.result["effective"],
    )
    assert (
        config_response.result["config_fingerprint"]
        == expected["result"]["config_fingerprint"]
    ), (label, source_policy)
    assert (
        ping.result["scope"]["config_fingerprint"]
        == expected["result"]["config_fingerprint"]
    ), (label, source_policy)


def test_persistent_worker_and_runner_contract_across_families(
    family_python, real_workspace
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    session_root = root / f"worker-session-{case.probe.value}"
    requests = [
        {"id": "start", "operation": "start"},
        {
            "id": "print",
            "operation": "exec",
            "code": "print('authored worker output')",
            "assemble": False,
        },
        {"id": "status", "operation": "status"},
        {"id": "shutdown", "operation": "shutdown"},
    ]
    completed = subprocess.run(
        [
            str(interpreter),
            "-m",
            "docassemble_simulator",
            "--root",
            str(root),
            "--offline",
            "--interview",
            "main.yml",
            "run",
            "--session-root",
            str(session_root),
            "--timeout",
            "30",
        ],
        input="".join(json.dumps(request) + "\n" for request in requests),
        capture_output=True,
        text=True,
        check=False,
        env=_environment(),
        timeout=180,
    )
    assert completed.returncode == 0, (
        label + "\\n" + completed.stdout + completed.stderr
    )
    frames = [json.loads(line) for line in completed.stdout.splitlines()]
    assert [frame["id"] for frame in frames] == [request["id"] for request in requests]
    assert all(frame["ok"] for frame in frames), label
    assert "authored worker output" in completed.stderr, label

    from docassemble_simulator import SimulatorRunner

    with SimulatorRunner(
        root,
        interview="main.yml",
        python=interpreter,
        isolate=False,
        offline=True,
        timeout=30,
    ) as runner:
        started = runner.start()
        assert started.ok, (label, started)
        assert runner.status().ok, label


class _DeferredStderrJourney(WorkerJourney):
    """A worker journey whose stderr drain thread starts behind a gate.

    Nothing synchronizes the drain thread with the protocol, so a received
    response does not prove its diagnostic has been consumed. Closing the gate
    makes that interleaving deterministic: until the test opens it, no
    diagnostic can be in ``stderr_text()``, and only the bounded
    ``wait_for_stderr()`` accessor can observe output the drain has not read
    yet.
    """

    def __init__(self, *args, **kwargs):
        # The drain thread starts inside the parent constructor, so the gate
        # must exist before it can be consulted.
        self.stderr_gate = threading.Event()
        super().__init__(*args, **kwargs)

    def _drain_stderr(self) -> None:
        self.stderr_gate.wait(timeout=60)
        super()._drain_stderr()


def test_worker_journey_stderr_wait_survives_a_deferred_drain(
    family_python, real_workspace
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    journey = _DeferredStderrJourney(interpreter, root, family=case.probe)
    journey.allow_stderr("late worker diagnostic")
    try:
        assert journey.start()["ok"], label
        executed = journey.execute("print('late worker diagnostic')", assemble=False)
        assert executed["ok"], (label, executed)
        # The premise: the response is in hand and the diagnostic is not.
        assert "late worker diagnostic" not in journey.stderr_text(), label
        journey.stderr_gate.set()
        assert "late worker diagnostic" in journey.wait_for_stderr(
            "late worker diagnostic"
        ), label
    finally:
        journey.stderr_gate.set()
        journey.close()


def test_worker_journey_close_flags_unexpected_stderr(family_python, real_workspace):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    journey = WorkerJourney(interpreter, root, family=case.probe)
    try:
        assert journey.start()["ok"], label
        executed = journey.execute("print('unexpected worker output')", assemble=False)
        assert executed["ok"], (label, executed)
        with pytest.raises(AssertionError, match="unexpected worker stderr"):
            journey.close()
        # A closed journey stays closed, so the fixture's cleanup cannot
        # repeat the failure after the test has observed it.
        journey.close()
    finally:
        journey.close()


# The one known teardown abort as the runtime writes it, including the
# ``what()`` text libc++abi appends to its own prefix.
def _fake_worker_interpreter(
    tmp_path, *, diagnostics=(), death_signal="ABRT", acknowledge=True
):
    """An executable stand-in for the worker interpreter.

    The harness owns the worker command line, so the only way to drive its exit
    classification without provisioning docassemble is a script that speaks
    just enough of the protocol: it answers the harness's shutdown request,
    writes ``diagnostics`` to stderr, and then dies by ``death_signal``. With
    ``acknowledge=False`` it dies before answering, which is the crash shape
    the teardown exemption must never excuse.
    """
    script = tmp_path / "fake-worker-interpreter"
    writes = "".join(
        f"      printf '%s\\n' {shlex.quote(line)} >&2\n" for line in diagnostics
    )
    answer = (
        '      printf \'%s\\n\' \'{"id":"shutdown","ok":true,'
        '"result":{"kind":"shutdown"}}\'\n'
        if acknowledge
        else ""
    )
    script.write_text(
        "#!/bin/sh\n"
        "while IFS= read -r line; do\n"
        '  case "$line" in\n'
        "    *shutdown*)\n"
        f"{answer}{writes}"
        f"      kill -{death_signal} $$\n"
        "      ;;\n"
        "  esac\n"
        "done\n"
    )
    script.chmod(0o755)
    return script


@pytest.mark.parametrize("drain", ["stderr", "stdout"])
def test_worker_journey_close_rejects_live_drain_thread(tmp_path, monkeypatch, drain):
    interpreter = _fake_worker_interpreter(tmp_path, death_signal="TERM")
    journey = WorkerJourney(interpreter, tmp_path)
    thread = getattr(journey, f"_{drain}_thread")
    # Keep real join/EOF behavior, but simulate a drain that outlived its join.
    monkeypatch.setattr(thread, "is_alive", lambda: True)
    try:
        with pytest.raises(AssertionError, match=f"drains still alive.*{drain}"):
            journey.close()
    finally:
        for stream in (
            journey.process.stdin,
            journey.process.stdout,
            journey.process.stderr,
        ):
            if stream is not None:
                stream.close()


@pytest.mark.parametrize("family", [LEGACY, MODERN])
def test_worker_journey_exempts_the_known_teardown_abort(tmp_path, family):
    """The exact teardown signature after an acknowledged shutdown warns."""
    interpreter = _fake_worker_interpreter(
        tmp_path, diagnostics=(_KNOWN_TEARDOWN_ABORT,)
    )
    journey = WorkerJourney(interpreter, tmp_path, family=family)

    with pytest.warns(RuntimeWarning, match="aborted at exit"):
        journey.close()
    journey.close()  # a closed journey stays closed


@pytest.mark.parametrize(
    ("family", "diagnostics", "death_signal", "acknowledge", "expected"),
    [
        pytest.param(
            LEGACY, (_KNOWN_TEARDOWN_ABORT,), "TERM", True, "SIGTERM", id="other-signal"
        ),
        pytest.param(LEGACY, (), "ABRT", True, "SIGABRT", id="empty-stderr"),
        pytest.param(
            LEGACY,
            (_RUNTIME_ABORT,),
            "ABRT",
            True,
            "SIGABRT",
            id="libcxxabi-line-without-the-mutex-signature",
        ),
        pytest.param(
            LEGACY,
            ("UNEXPECTED FAILURE " + _KNOWN_TEARDOWN_ABORT,),
            "ABRT",
            True,
            "SIGABRT",
            id="contaminated-prefix",
        ),
        pytest.param(
            LEGACY,
            (_KNOWN_TEARDOWN_ABORT + " unrelated trailing text",),
            "ABRT",
            True,
            "SIGABRT",
            id="contaminated-suffix",
        ),
        pytest.param(
            LEGACY,
            ("unexpected " + _RUNTIME_ABORT + " noise " + _RUNTIME_ABORT_LOCK,),
            "ABRT",
            True,
            "SIGABRT",
            id="unrelated-line-with-both-substrings",
        ),
        pytest.param(
            LEGACY,
            (_KNOWN_TEARDOWN_ABORT, "unexpected extra diagnostic"),
            "ABRT",
            True,
            "SIGABRT",
            id="exact-signature-plus-unrelated-line",
        ),
        pytest.param(
            LEGACY,
            (_KNOWN_TEARDOWN_ABORT,),
            "ABRT",
            False,
            "SIGABRT",
            id="abort-before-the-shutdown-answer",
        ),
        pytest.param(
            UNKNOWN,
            (_KNOWN_TEARDOWN_ABORT,),
            "ABRT",
            True,
            "SIGABRT",
            id="undeclared-family",
        ),
    ],
)
def test_worker_journey_fails_a_death_it_cannot_excuse(
    tmp_path, family, diagnostics, death_signal, acknowledge, expected
):
    """Only the exact teardown abort may skip the exit guarantee."""
    interpreter = _fake_worker_interpreter(
        tmp_path,
        diagnostics=diagnostics,
        death_signal=death_signal,
        acknowledge=acknowledge,
    )
    journey = WorkerJourney(interpreter, tmp_path, family=family)

    with pytest.raises(AssertionError, match=expected):
        journey.close()


def test_catalog_duplicate_relationships_across_families(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    questions = root / "docassemble" / "regression" / "data" / "questions"
    (questions / "id-check-source.yml").write_text(
        "---\n"
        "id: cross-file-id\n"
        "question: Source block\n"
        "fields:\n"
        "  - Value: source_value\n"
        "---\n"
        "id: relationship-base\n"
        "question: Base block\n"
        "fields:\n"
        "  - Value: relationship_base\n"
        "---\n"
        "id: relationship-replacement\n"
        "supersedes: relationship-base\n"
        "question: Replacement block\n"
        "fields:\n"
        "  - Value: relationship_replacement\n"
        "---\n"
        "id: unrelated-id\n"
        "question: First unrelated block\n"
        "fields:\n"
        "  - Value: unrelated_first\n"
        "---\n"
        "id: unrelated-id\n"
        "supersedes: missing-target\n"
        "question: Second unrelated block\n"
        "fields:\n"
        "  - Value: unrelated_second\n"
        "---\n"
        "id: mixed-base\n"
        "question: Deliberate base block\n"
        "fields:\n"
        "  - Value: mixed_first\n"
        "---\n"
        "id: mixed-replacement\n"
        "supersedes: mixed-base\n"
        "question: Deliberate replacement block\n"
        "fields:\n"
        "  - Value: mixed_second\n"
        "---\n"
        "id: mixed-replacement\n"
        "question: Accidental third block\n"
        "fields:\n"
        "  - Value: mixed_third\n"
        "---\n"
        "id: unique-id\n"
        "question: Unique block\n"
        "fields:\n"
        "  - Value: unique_value\n"
    )
    target = questions / "id-check-target.yml"
    target.write_text(
        "---\n"
        "include:\n"
        "  - id-check-source.yml\n"
        "---\n"
        "id: cross-file-id\n"
        "question: Included duplicate block\n"
        "fields:\n"
        "  - Value: target_value\n"
    )

    journey = worker_journey(
        interpreter, root, interview="id-check-target.yml", family=case.probe
    )
    journey.allow_stderr("warning: reference in a supersedes")

    checked = journey.request("check")
    assert checked["ok"], label
    journey.wait_for_stderr("warning: reference in a supersedes")
    result = checked["result"]
    reports = result["duplicate_ids"]
    assert result["totals"]["duplicate_ids"] == 3, label
    assert {item["id"] for item in reports} == {
        "cross-file-id",
        "unrelated-id",
        "mixed-replacement",
        "relationship-replacement",
    }, label
    cross_file = next(item for item in reports if item["id"] == "cross-file-id")
    assert {
        block["source_file"].rsplit("/", 1)[-1] for block in cross_file["blocks"]
    } == {"id-check-source.yml", "id-check-target.yml"}, label
    relationship = next(
        item for item in reports if item["id"] == "relationship-replacement"
    )
    assert relationship["kind"] == "deliberate-override", label
    assert [block["id"] for block in relationship["blocks"]] == [
        "relationship-base",
        "relationship-replacement",
    ], label
    assert not any(item["id"] == "unique-id" for item in reports), label

    strict = journey.request("check", strict=True)
    assert not strict["ok"], (label, strict)
    assert strict["error"]["kind"] == "duplicate-id", label
    assert strict["error"]["details"]["totals"]["duplicate_ids"] == 3, label


def test_minimal_start_answer_contract_across_families(family_python, real_workspace):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace

    _assert_family_interpreter(case)

    checked = _run(interpreter, root, "check")
    assert checked["ok"], label
    assert checked["result"]["failures"] == 0, label

    download_checked = _run(interpreter, root, "check", "--interview", "download.yml")
    assert download_checked["ok"], label
    assert download_checked["result"]["failures"] == 0, label

    started = _run(interpreter, root, "start")
    assert started["ok"], label
    screen = started["result"]
    _assert_question_screen(screen, case)

    answered = _run(
        interpreter,
        root,
        "answer",
        "filing_date=2026-08-26",
        "caption=2026-08-26",
    )
    assert answered["ok"], label
    # The minimal interview has no further mandatory questions: answering the
    # Dates screen must reach interview completion on either family (issue #1,
    # story 3: same start command, same outcome shape).
    assert answered["result"]["kind"] == "finished", (label, answered["result"])


def test_resolution_explanation_is_runtime_ordered_and_read_only(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    journey = worker_journey(
        interpreter, root, interview="resolution.yml", family=case.probe
    )

    static = journey.request("why", variable="resolution_value")
    assert static["ok"], label
    assert static["result"]["session_state"] == "not saved", label
    assert static["result"]["candidates"][0]["winner"] is True, label
    assert static["result"]["candidates"][0]["language"] in {"en", "*"}, label

    started = journey.start()
    assert started["ok"], label
    assert started["result"]["kind"] == "question", started
    assert started["result"]["question_text"] == "Helper-backed candidate", label
    session = next((root / ".simulator" / "sessions").glob("*.pkl"))
    before = session.read_bytes()
    prepared = journey.request("why", variable="resolution_value")
    assert prepared["ok"], label
    report = prepared["result"]
    assert report["session_state"] == "saved", label
    assert report["winner"]["id"] == "resolution-helper", label
    by_id = {candidate["id"]: candidate for candidate in report["candidates"]}
    assert by_id["resolution-helper"]["live"] is True, label
    assert by_id["resolution-fallback"]["live"] is True, label
    assert report["conflict"] is True, label
    assert report["winner"]["provenance"]["source_file"], label
    strict = journey.request("why", variable="resolution_value", strict=True)
    assert not strict["ok"], (label, strict)
    assert strict["error"]["kind"] == "resolution-conflict", label
    assert session.read_bytes() == before, label


def test_unknown_resolution_overlap_is_conservative_across_families(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    journey = worker_journey(
        interpreter, root, interview="resolution-unknown.yml", family=case.probe
    )

    static = journey.request("why", variable="unresolved_resolution_value")
    assert static["ok"], label
    assert static["result"]["session_state"] == "not saved", label

    started = journey.start()
    assert started["ok"], label
    assert started["result"]["question_text"] == "Resolution seed", label
    session = next(
        path
        for path in (root / ".simulator" / "sessions").glob("*.pkl")
        if "resolution-unknown" in path.name
    )
    before = session.read_bytes()
    prepared = journey.request("why", variable="unresolved_resolution_value")
    assert prepared["ok"], label
    report = prepared["result"]
    assert report["conflict"] is True, label
    assert report.get("winner") is None, label
    assert {candidate["state"] for candidate in report["candidates"]} == {"unknown"}, (
        label
    )
    assert all(
        "NameError" in candidate["guard_error"] for candidate in report["candidates"]
    ), label
    strict = journey.request("why", variable="unresolved_resolution_value", strict=True)
    assert not strict["ok"], (label, strict)
    assert strict["error"]["kind"] == "resolution-conflict", label
    assert session.read_bytes() == before, label


def test_worker_catalog_requests_match_one_shot_payloads_across_families(
    family_python, real_workspace, worker_journey
):
    """Catalog requests return the one-shot ``--json`` payload from a warm worker."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    interview = "docassemble.regression:data/questions/generic.yml"
    session_root = root / "worker-catalog-sessions"
    journey = worker_journey(
        interpreter,
        root,
        family=case.probe,
        interview=interview,
        session_root=session_root,
    )

    for command in ("questions", "index", "check", "info", "config"):
        args = (
            ("--interview", interview)
            if command in {"questions", "index", "check"}
            else ()
        )
        expected = _run(interpreter, root, command, *args)
        response = journey.request(command)
        assert response["ok"] is True, (label, command, response)
        assert response["result"] == expected["result"], (label, command)
        # A catalog request never creates a Saved session.
        assert not list(session_root.glob("*.pkl")), (label, command)

    static = _run(interpreter, root, "why", "start", "--interview", interview)
    reason = journey.request("why", variable="start")
    assert reason["ok"] is True, (label, reason)
    assert reason["result"] == static["result"], (label, "why")
    assert not list(session_root.glob("*.pkl")), (label, "why")


def test_worker_why_with_a_saved_session_matches_the_one_shot_command(
    family_python, real_workspace, worker_journey
):
    """A saved-session ``why`` is the CLI report and leaves the session alone (#52)."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    interview = "resolution.yml"
    _assert_family_interpreter(case)

    started = _run(interpreter, root, "start", "--interview", interview)
    assert started["ok"], label
    assert started["result"]["kind"] == "question", (label, started)
    sessions = root / ".simulator" / "sessions"
    session = next(sessions.glob("*.pkl"))
    before = session.read_bytes()

    expected = _run(
        interpreter, root, "why", "resolution_value", "--interview", interview
    )
    assert expected["ok"], label
    assert expected["result"]["session_state"] == "saved", label

    journey = worker_journey(
        interpreter,
        root,
        family=case.probe,
        interview=interview,
        session_root=sessions,
    )
    response = journey.request("why", variable="resolution_value")

    assert response["ok"] is True, (label, response)
    assert response["result"] == expected["result"], (label, "why")
    assert session.read_bytes() == before, label


def test_worker_check_reports_a_compile_failure_across_families(
    family_python, real_workspace, worker_journey
):
    """A per-Interview compile failure is the typed catalog error, not a fault."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    broken = root / "docassemble" / "regression" / "data" / "questions" / "broken.yml"
    broken.write_text(
        '---\nquestion: "unterminated\nfields:\n  - Value: broken_value\n',
        encoding="utf-8",
    )
    interview = "docassemble.regression:data/questions/broken.yml"

    completed = subprocess.run(
        [
            str(interpreter),
            "-m",
            "docassemble_simulator",
            "--root",
            str(root),
            "--json",
            "check",
            "--interview",
            interview,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_environment(),
        timeout=120,
    )
    assert completed.returncode == 2, completed.stdout + completed.stderr
    expected = json.loads(completed.stdout)
    assert expected["error"]["kind"] == "compile", (label, expected)

    journey = worker_journey(interpreter, root, family=case.probe, interview=interview)
    response = journey.request("check")
    assert response["ok"] is False, (label, response)
    assert response["error"]["kind"] == "compile", (label, response)


def test_worker_catalog_inspection_sees_an_edit_between_requests(
    family_python, tmp_path, worker_journey
):
    """A warm worker's catalog request reflects an edit made outside an operation.

    The catalog requests compile through their own fresh catalog, so without the
    worker's source refresh they read the program the worker compiled before the
    edit: a stale listing, and a stale success where the current source no
    longer compiles. The broken-source envelope must still equal the one-shot
    command's, so the refresh's failed compile is reused rather than replaced.
    """
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    main = _reload_workspace(root)
    helper = root / "docassemble" / "reload" / "helpers.py"
    interview = "docassemble.reload:data/questions/main.yml"
    journey = worker_journey(interpreter, root, family=case.probe, interview=interview)
    journey.allow_stderr(interview)
    try:
        assert journey.start()["ok"], label
        before = journey.request("questions", var="new_value")
        assert before["ok"] is True, (label, before)
        assert before["result"]["blocks"] == [], (label, before)

        # Edit the interview YAML and an imported helper between two requests,
        # with no execution operation in between.
        main.write_text(RELOAD_INTERVIEW_EDITED, encoding="utf-8")
        helper.write_text(
            "def greeting(value):\n    return f'v2:{value}'\n", encoding="utf-8"
        )
        _mark_source_changed(main)
        _mark_source_changed(helper)

        after = journey.request("questions", var="new_value")
        assert after["ok"] is True, (label, after)
        assert [block["first_variable"] for block in after["result"]["blocks"]] == [
            "new_value"
        ], (label, after)

        # An edit that breaks compilation is the typed compile error, not a
        # stale success against the program compiled before the edit. The
        # worker's envelope is the one-shot command's, even though the refresh
        # already paid for the failing compile.
        main.write_text("---\nquestion: [unterminated\n", encoding="utf-8")
        _mark_source_changed(main)
        check = journey.request("check")
        assert check["ok"] is False, (label, check)
        assert check["error"]["kind"] == "compile", (label, check)
        cli_check = _run(
            interpreter,
            root,
            "check",
            "--interview",
            interview,
            expected_code=2,
        )
        assert check["error"] == cli_check["error"], (label, check)
    finally:
        journey.close()


def test_worker_default_interview_matches_the_one_shot_command(
    family_python, real_workspace, worker_journey
):
    """A worker started without ``--interview`` uses the project's default.

    The worker is scoped to one interview, so its catalog requests compare with
    ``sim <command> --interview <resolved default>``; a project-wide
    ``sim check`` (no selector) checks every interview instead. This pins the
    default selection path, which is otherwise only exercised with an explicit
    selector.
    """
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    default = _run(interpreter, root, "questions")["result"]["interview"]
    journey = worker_journey(interpreter, root, family=case.probe)
    try:
        response = journey.request("questions")
        assert response["ok"] is True, (label, response)
        assert response["scope"]["interview"] == default, (label, response)
        for command in ("questions", "index", "check"):
            expected = _run(interpreter, root, command, "--interview", default)
            response = journey.request(command)
            assert response["ok"] is True, (label, command, response)
            assert response["result"] == expected["result"], (label, command)
    finally:
        journey.close()


def test_seek_contract_across_families(family_python, real_workspace, worker_journey):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    journey = worker_journey(
        interpreter,
        root,
        family=case.probe,
        arguments=("--seek-diagnostics", "capture"),
    )

    assert journey.start()["ok"], label

    sought = journey.seek("filing_date", activate=True)
    assert sought["ok"], label
    screen = sought["result"]
    _assert_question_screen(screen, case)

    missing = journey.seek("no_such_variable_xyz", fresh=True)
    assert not missing["ok"], label
    assert missing["error"]["kind"] == "unresolved-variable", label
    assert "no_such_variable_xyz" in missing["error"]["message"], label
    diagnostics = missing.get("diagnostics") or []
    assert diagnostics, label
    assert all(entry["kind"] == "variable-seek" for entry in diagnostics), label


def test_terminal_choices_failure_names_the_real_referencing_block(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    failure_path = (
        root
        / "docassemble"
        / "regression"
        / "data"
        / "questions"
        / "choices-failure.yml"
    )
    failure_path.write_text(
        "---\n"
        "id: choices-failure\n"
        "mandatory: True\n"
        "question: Choose a value\n"
        "fields:\n"
        "  - Choice: choice\n"
        "    code: missing_choices\n"
    )

    failed = worker_journey(
        interpreter,
        root,
        family=case.probe,
        interview="choices-failure.yml",
        arguments=("--seek-diagnostics", "capture"),
    ).start()

    assert failed["error"]["kind"] == "unresolved-variable", label
    details = failed["error"]["details"]
    assert details["sought_variable"] == "missing_choices", label
    assert details["culprit"]["provenance"]["id"] == "choices-failure", label
    assert "missing_choices" in details["culprit"]["expression"], label
    culprit_diagnostics = [
        item
        for item in failed.get("diagnostics", [])
        if item.get("details", {}).get("culprit")
    ]
    assert culprit_diagnostics, label
    assert culprit_diagnostics[-1]["details"]["culprit"] == details["culprit"], label


def test_tolerated_review_reference_is_not_attributed_to_a_later_failure(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    failure_path = (
        root
        / "docassemble"
        / "regression"
        / "data"
        / "questions"
        / "tolerated-review.yml"
    )
    failure_path.write_text(
        "---\n"
        "id: tolerated-review\n"
        "mandatory: True\n"
        "question: Review\n"
        "review:\n"
        "  - label: Optional review item\n"
        "    field: missing_review\n"
        "continue button field: review_ok\n"
        "---\n"
        "id: actual-terminal\n"
        "mandatory: True\n"
        "question: Choose a value\n"
        "fields:\n"
        "  - Choice: choice\n"
        "    code: missing_terminal\n"
    )
    journey = worker_journey(
        interpreter,
        root,
        family=case.probe,
        interview="tolerated-review.yml",
        arguments=("--seek-diagnostics", "capture"),
    )

    started = journey.start()
    assert started["ok"], label
    assert started["result"]["question_name"] == "ID tolerated-review", label
    # The tolerated review reference is reported to stderr rather than
    # attributed to the later terminal failure. Receiving the response does not
    # prove the drain thread consumed that diagnostic yet, so wait for it.
    journey.allow_stderr("Exception in review block")
    assert "Exception in review block" in journey.wait_for_stderr(
        "Exception in review block"
    ), label

    failed = journey.answer(defaults=True)
    assert failed["error"]["kind"] == "unresolved-variable", label
    culprit = failed["error"]["details"]["culprit"]
    assert culprit["provenance"]["id"] == "actual-terminal", label
    assert culprit["sought_variable"] == "missing_terminal", label
    assert all(
        item.get("details", {}).get("culprit", {}).get("provenance", {}).get("id")
        != "tolerated-review"
        for item in failed.get("diagnostics", [])
        if item.get("details", {}).get("culprit")
    ), label


def test_nested_terminal_seek_names_the_last_real_referencing_block(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    failure_path = (
        root
        / "docassemble"
        / "regression"
        / "data"
        / "questions"
        / "nested-failure.yml"
    )
    failure_path.write_text(
        "---\n"
        "id: nested-source\n"
        "mandatory: True\n"
        "question: Choose a value\n"
        "fields:\n"
        "  - Choice: choice\n"
        "    code: missing_outer\n"
        "---\n"
        "id: nested-code\n"
        "code: |\n"
        "  missing_outer = missing_terminal\n"
    )

    failed = worker_journey(
        interpreter,
        root,
        family=case.probe,
        interview="nested-failure.yml",
        arguments=("--seek-diagnostics", "capture"),
    ).start()

    assert failed["error"]["kind"] == "unresolved-variable", label
    details = failed["error"]["details"]
    assert details["sought_variable"] == "missing_terminal", label
    assert details["culprit"]["provenance"]["id"] == "nested-code", label
    assert details["culprit"]["expression"] == "missing_outer = missing_terminal", label


def test_auto_seek_submits_browser_defaults_and_completes_across_families(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    journey = worker_journey(interpreter, root, family=case.probe)

    assert journey.start()["ok"], label
    auto = journey.seek("filing_date", auto=True)

    assert auto["ok"], (label, auto)
    assert auto["result"]["auto_submitted"], (label, auto)
    assert auto["result"]["auto_stop"] == {"reason": "interview completed"}, (
        label,
        auto,
    )
    assert auto["result"]["kind"] == "finished", (label, auto)


def test_auto_seek_rejection_is_transactional_and_can_be_answered_after_activation(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = _whole_screen_workspace(tmp_path)
    _assert_family_interpreter(case)
    journey = worker_journey(interpreter, root, family=case.probe)

    assert journey.start()["ok"], label
    rejected = journey.seek("person_name", auto=True, activate=True)
    assert rejected["ok"], (label, rejected)
    assert rejected["result"]["auto_submitted"] == [], (label, rejected)
    assert rejected["result"]["auto_stop"]["reason"] == "required fields missing", (
        label,
        rejected,
    )
    assert journey.evaluate("nickname")["error"]["kind"] == "execution", label

    answered = journey.answer(
        "person_name=Alice",
        'required_topics={"housing": true}',
    )
    assert answered["ok"], (label, answered)
    assert answered["result"]["question_name"] == "ID summary", label


def test_cyclic_namespace_reports_unresolved_variable(
    family_python, real_workspace, worker_journey
):
    """A dense object graph must not hide the original assembly failure.

    docassemble serializes the whole namespace while handling the failed
    assembly; without a bounded serializer, a few mutually-referencing
    DAObjects make that walk exponential and the command never returns.
    """
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)

    failed = worker_journey(
        interpreter,
        root,
        family=case.probe,
        interview="cyclic.yml",
        operation_timeout=60,
    ).start()
    assert not failed["ok"], label
    assert failed["error"]["kind"] == "unresolved-variable", label
    assert failed["error"]["details"]["sought_variable"] == "no_such_variable_xyz", (
        label
    )


def test_sessions_are_isolated_by_effective_config(
    real_python, real_workspace, worker_journey
):
    interpreter = real_python
    root = real_workspace
    default_config = root / ".config" / "simulator" / "config.toml"
    default_config.parent.mkdir(parents=True, exist_ok=True)
    default_config.write_text('[jinja-data.category]\nfamily = "Family"\n')
    override = root / "override.toml"
    override.write_text(
        '[jinja-data.category]\nfamily = "Family"\nmiscellaneous = "Miscellaneous"\n'
    )
    identical = root / "override-copy.toml"
    identical.write_text(override.read_text())

    assert _run(interpreter, root, "start")["ok"]
    sessions = root / ".simulator" / "sessions"
    assert len(list(sessions.glob("*.pkl"))) == 1

    journey = worker_journey(
        interpreter,
        root,
        family=MODERN,
        arguments=("--config", str(override)),
    )
    isolated = journey.status()
    assert not isolated["ok"]
    assert isolated["error"]["kind"] == "state"
    assert "different effective configuration" in isolated["error"]["message"]

    assert journey.start()["ok"]
    assert len(list(sessions.glob("*.pkl"))) == 2

    assert _run(interpreter, root, "status")["ok"]
    assert journey.status()["ok"]
    # Identical content from a different path is the same effective config.
    assert _run(interpreter, root, "status", "--config", str(identical))["ok"]

    assert journey.answer("filing_date=2026-08-26", "caption=2026-08-26")["ok"]
    artifact = root / "override.docx"
    assert journey.request(
        "render",
        template="date.docx",
        no_assemble=True,
        output=str(artifact),
    )["ok"]
    assert artifact.is_file()


def test_generic_object_answers_resolve_through_orig_sought(
    real_python, real_workspace, worker_journey
):
    interpreter = real_python
    root = real_workspace
    journey = worker_journey(interpreter, root, interview="generic.yml", family=MODERN)
    assert journey.start()["ok"]

    screen = journey.answer("start=go")["result"]
    assert screen["kind"] == "question"
    assert screen["sought"].endswith("x.date")
    assert screen["orig_sought"].endswith("rav.date")
    assert screen["fields"][0]["variable"] == "x.date"
    assert screen["fields"][0]["type"] == "date"

    answered = journey.answer("rav.date=2026-10-15")
    assert answered["ok"]
    resolved = journey.evaluate("type(rav.date).__name__")
    assert resolved["result"]["value"] == "'DADateTime'"

    assert journey.start()["ok"]
    assert journey.answer("start=go")["ok"]
    assert journey.answer("x.date=2026-10-16")["ok"]
    placeholder = journey.evaluate("rav.date.day")
    assert placeholder["result"]["value"] == "16"


def test_seek_defines_missing_roots_without_persisting(
    real_python, real_workspace, worker_journey
):
    interpreter = real_python
    root = real_workspace
    journey = worker_journey(interpreter, root, interview="generic.yml", family=MODERN)
    assert journey.start()["ok"]
    session = next((root / ".simulator" / "sessions").glob("*.pkl"))
    before = session.read_bytes()

    sought = journey.seek("rav.date")["result"]
    assert sought["kind"] == "question"
    assert sought["sought"].endswith("x.date")
    assert sought["orig_sought"].endswith("rav.date")
    assert session.read_bytes() == before

    fresh = journey.seek("rav.date", fresh=True)["result"]
    assert fresh["kind"] == "question"
    assert fresh["orig_sought"].endswith("rav.date")

    assert journey.seek("rav.date", activate=True)["ok"]
    persisted = journey.evaluate("type(rav).__name__")
    assert persisted["result"]["value"] == "'DAObject'"

    nested = worker_journey(
        interpreter, root, interview="generic-nested.yml", family=MODERN
    )
    assert nested.start()["ok"]
    chained = nested.seek("rav.cos.date")["result"]
    assert chained["kind"] == "question"
    assert chained["sought"].endswith("x.date")
    assert chained["orig_sought"].endswith("rav.cos.date")

    code_journey = worker_journey(
        interpreter, root, interview="generic-code-root.yml", family=MODERN
    )
    assert code_journey.start()["ok"]
    code_root = code_journey.seek("T.miscellaneous.rav.date")["result"]
    assert code_root["kind"] == "question"
    assert code_root["sought"].endswith("x.date")
    assert code_root["orig_sought"].endswith("T.miscellaneous.rav.date")


def test_generic_object_nested_target_resolves_through_seek(
    real_python, real_workspace, worker_journey
):
    interpreter = real_python
    root = real_workspace
    journey = worker_journey(
        interpreter, root, interview="generic-nested.yml", family=MODERN
    )
    assert journey.start()["ok"]
    assert journey.execute(
        "from docassemble.base.util import DAObject\n"
        "rav = DAObject()\n"
        "rav.cos = DAObject()",
        assemble=False,
    )["ok"]

    screen = journey.seek("rav.cos.date", activate=True)["result"]
    assert screen["kind"] == "question"
    assert screen["sought"].endswith("x.date")
    assert screen["orig_sought"].endswith("rav.cos.date")

    answered = journey.answer("rav.cos.date=2026-10-16")
    assert answered["ok"]
    resolved = journey.evaluate("type(rav.cos.date).__name__")
    assert resolved["result"]["value"] == "'DADateTime'"


def test_foreground_background_action_contract_across_families(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)

    checked = _run(interpreter, root, "check", "--interview", "background.yml")
    assert checked["ok"], label
    assert checked["result"]["failures"] == 0, label

    journey = worker_journey(
        interpreter, root, interview="background.yml", family=case.probe
    )
    started = journey.start()
    assert started["ok"], label
    assert started["result"]["kind"] == "question", label

    answered = journey.answer("user_name=Ada")
    assert answered["ok"], label
    assert "hi:Ada" in answered["result"].get("subquestion_text", ""), label

    evaluated = journey.evaluate("greeting")
    assert evaluated["ok"], label
    assert evaluated["result"]["value"] == "'hi:Ada'", label


def test_real_runtime_rehydrates_helpers_for_every_render_source(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    snapshot = root / "state.snapshot"
    fresh = root / "fresh.docx"
    fixture = root / "fixture.docx"
    from_snapshot = root / "snapshot.docx"
    saved = root / "saved.docx"
    journey = worker_journey(interpreter, root, family=case.probe)

    assert journey.request(
        "render",
        template="helpers.docx",
        source="fresh",
        no_assemble=True,
        save_snapshot=str(snapshot),
        output=str(fresh),
    )["ok"], label
    assert not list((root / ".simulator" / "sessions").glob("*.pkl")), label
    assert journey.request(
        "render",
        template="helpers.docx",
        source="fixture",
        path=str(root / "fixture.py"),
        output=str(fixture),
    )["ok"], label
    assert journey.request(
        "render",
        template="helpers.docx",
        source="snapshot",
        path=str(snapshot),
        no_assemble=True,
        output=str(from_snapshot),
    )["ok"], label
    assert journey.start()["ok"], label
    assert journey.request(
        "render",
        template="helpers.docx",
        no_assemble=True,
        output=str(saved),
    )["ok"], label

    for artifact in (fresh, fixture, from_snapshot, saved):
        _assert_helper_output(artifact)


def test_persistent_worker_render_matches_the_one_shot_command(
    family_python, real_workspace, worker_journey
):
    """A worker render is the one-shot render, byte for byte, on every family."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)

    journey = worker_journey(interpreter, root, interview="main.yml", family=case.probe)

    def compare(template, cli_flags, worker_fields, target):
        """Render the same scenario both ways into one path and compare.

        Writing both runs to the same target makes the reported artifact path
        part of the comparison, so the worker result must equal the
        ``sim render --json`` result exactly, and the second run's document
        must equal the first's. ``diagnostics`` and ``attachments`` are
        compared too, so the forwarded envelope matches the one-shot command.
        The document comparison is scoped to ``word/document.xml``: the full
        DOCX archive bytes are not deterministic because the zip members carry
        per-render timestamps, while the rendered XML is.
        """
        payload = _run(
            interpreter,
            root,
            "render",
            "--interview",
            "main.yml",
            template,
            *cli_flags,
            "--output",
            str(target),
        )
        document = _document_xml(target)
        response = journey.request(
            "render", template=template, output=str(target), **worker_fields
        )
        assert response["ok"], (label, response)
        assert response["result"] == payload["result"], label
        assert response.get("diagnostics") == payload.get("diagnostics"), (
            label,
            response.get("diagnostics"),
            payload.get("diagnostics"),
        )
        assert response.get("attachments") == payload.get("attachments"), (
            label,
            response.get("attachments"),
            payload.get("attachments"),
        )
        assert _document_xml(target) == document, label
        return response

    fresh = root / "fresh.docx"
    compare(
        "helpers.docx",
        ["--fresh", "--no-assemble"],
        {"source": "fresh", "no_assemble": True},
        fresh,
    )

    # An assembling fresh render exercises the non-empty diagnostics shape
    # (the mandatory question it reaches), so the parity assertion above is
    # not vacuous.
    assembled = compare(
        "helpers.docx",
        ["--fresh"],
        {"source": "fresh"},
        root / "assembled.docx",
    )
    assert assembled.get("diagnostics"), label

    fixture_source = root / "fixture.py"
    compare(
        "helpers.docx",
        ["--fixture", str(fixture_source)],
        {"source": "fixture", "path": str(fixture_source)},
        root / "fixture.docx",
    )

    # save_snapshot through the worker must produce a snapshot the one-shot
    # command can read, and the snapshot source must render identically.
    snapshot = root / "worker.snapshot"
    worker_snapshot = journey.request(
        "render",
        template="helpers.docx",
        source="fresh",
        no_assemble=True,
        save_snapshot=str(snapshot),
        output=str(root / "snapshot-output.docx"),
    )
    assert worker_snapshot["ok"], (label, worker_snapshot)
    assert snapshot.is_file(), label
    compare(
        "helpers.docx",
        ["--snapshot", str(snapshot), "--no-assemble"],
        {"source": "snapshot", "path": str(snapshot), "no_assemble": True},
        root / "snapshot.docx",
    )

    assert journey.start()["ok"], label
    assert journey.answer("filing_date=2026-08-26", "caption=2026-08-26")["ok"], label
    compare(
        "date.docx",
        ["--no-assemble"],
        {"no_assemble": True},
        root / "saved.docx",
    )


def _write_docx_paragraph(interpreter, path, text):
    """Rewrite a DOCX template to a single rendered-paragraph body."""
    code = (
        "import sys\n"
        "from docx import Document\n"
        "document = Document()\n"
        "document.add_paragraph(sys.argv[2])\n"
        "document.save(sys.argv[1])\n"
    )
    completed = subprocess.run(
        [str(interpreter), "-c", code, str(path), text],
        capture_output=True,
        text=True,
        check=False,
        env=_environment(),
        timeout=60,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr


def test_worker_render_sees_a_template_edit_between_renders(
    family_python, real_workspace, worker_journey
):
    """A template edit is read at render time, not cached behind the worker."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    template = root / "docassemble" / "regression" / "data" / "templates" / "date.docx"

    journey = worker_journey(interpreter, root, interview="main.yml", family=case.probe)
    assert journey.start()["ok"], label
    assert journey.answer("filing_date=2026-08-26", "caption=2026-08-26")["ok"], label

    first = root / "before-edit.docx"
    before = journey.request(
        "render", template="date.docx", output=str(first), no_assemble=True
    )
    assert before["ok"], (label, before)
    assert "EDITED" not in _document_xml(first), label

    # Rewrite the template in place; the next render on the same worker must
    # read the edited file rather than a cached copy.
    _write_docx_paragraph(
        interpreter,
        template,
        "EDITED {{ filing_date.format('MM/dd/yyyy') }}|{{ caption }}",
    )

    second = root / "after-edit.docx"
    after = journey.request(
        "render", template="date.docx", output=str(second), no_assemble=True
    )
    assert after["ok"], (label, after)
    assert "EDITED" in _document_xml(second), (label, after)


def test_worker_journey_file_serves_a_render_request(
    real_python, real_workspace, tmp_path
):
    """The ``--journey`` file path serves a render frame like stdin does."""
    interpreter = real_python
    root = real_workspace
    artifact = tmp_path / "journey.docx"
    journey_file = tmp_path / "journey.json"
    journey_file.write_text(
        json.dumps(
            [
                {
                    "id": "render",
                    "operation": "render",
                    "template": "helpers.docx",
                    "source": "fresh",
                    "no_assemble": True,
                    "output": str(artifact),
                },
                {"id": "stop", "operation": "shutdown"},
            ]
        ),
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            str(interpreter),
            "-m",
            "docassemble_simulator",
            "--root",
            str(root),
            "--interview",
            "main.yml",
            "run",
            "--session-root",
            str(tmp_path / "sessions"),
            "--journey",
            str(journey_file),
            "--timeout",
            "60",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_environment(),
        timeout=180,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    frames = [json.loads(line) for line in completed.stdout.splitlines()]
    assert [frame["id"] for frame in frames] == ["render", "stop"]
    assert frames[0]["ok"], completed.stdout + completed.stderr
    assert frames[0]["result"]["artifact"] == str(artifact)
    _assert_helper_output(artifact)


@pytest.mark.corpus
def test_demo_corpus_runner_canary(real_python, tmp_path):
    fixture_root = Path(
        os.environ.get(
            "DASIMULATOR_DEMO_FIXTURES",
            Path(__file__).resolve().parents[2]
            / "docassemble-yaml"
            / "lsp"
            / "tests"
            / "fixtures",
        )
    )
    if not fixture_root.is_dir():
        pytest.skip("demo corpus checkout is not available")
    repository = Path(__file__).resolve().parents[1]
    output = tmp_path / "demo-corpus"
    completed = subprocess.run(
        [
            str(real_python),
            "-m",
            "docassemble_simulator.demo_corpus",
            "--fixtures",
            str(fixture_root),
            "--python",
            str(real_python),
            "--compile",
            "--start",
            "--prepare-runtime-data",
            "--jobs",
            os.environ.get("DASIMULATOR_CORPUS_JOBS", "1"),
            "--nltk-cache-dir",
            os.environ.get("DASIMULATOR_NLTK_CACHE_DIR", str(tmp_path / "nltk-cache")),
            "--match",
            r"^(yesno|fields|attachment-simple|objects-from-file|age_in_years|sections(-horizontal|-auto-open)?|path-and-mimetype|device(-ip)?|relationships)\.yml$",
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=repository,
        env=_environment(),
        timeout=180,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    summary = json.loads((output / "summary.json").read_text())
    assert summary["total"] == 24
    assert summary["unexpected"] == 0


@pytest.mark.corpus
def test_demo_package_compiles_with_all_includes(real_python):
    package_root = (
        Path(
            os.environ.get(
                "DASIMULATOR_DEMO_FIXTURES",
                Path(__file__).resolve().parents[2]
                / "docassemble-yaml"
                / "lsp"
                / "tests"
                / "fixtures",
            )
        )
        / "demo_package"
    )
    if not package_root.is_dir():
        pytest.skip("demo package fixture is not available")

    payload = _run(real_python, package_root, "check")

    assert payload["ok"]
    assert payload["result"]["checked"] == 3
    assert payload["result"]["failures"] == 0


def test_generated_attachment_has_durable_local_uri_and_manifest(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    journey = worker_journey(
        interpreter, real_workspace, interview="download.yml", family=case.probe
    )
    payload = journey.start()

    assert payload["ok"], label
    assert 'href="None"' not in payload["result"]["subquestion_text"], label
    assert 'href="file://' in payload["result"]["subquestion_text"], label
    assert ".pdf" not in payload["result"]["subquestion_text"].lower(), label
    assert len(payload["attachments"]) == 1, label
    attachment = payload["attachments"][0]
    assert attachment["filename"].lower() == "local_document.docx", label
    assert Path(attachment["path"]).is_file(), label
    assert attachment["uri"] == Path(attachment["path"]).resolve().as_uri(), label
    assert not list((real_workspace / ".simulator" / "files").glob("*.pdf")), label
    index = real_workspace / ".simulator" / "files" / "index.json"
    assert index.is_file(), label

    refreshed = journey.refresh()
    assert refreshed["ok"], label
    assert refreshed["attachments"][0]["uri"] == attachment["uri"], label


def test_assemblyline_bundle_pdf_requests_skip_to_docx(
    family_python, real_workspace, worker_journey
):
    """A PDF bundle request produces DOCX artifacts instead of stalling.

    The interview asks AssemblyLine's ``create_downloads`` background event for
    a PDF bundle.  The simulator has no PDF converter, so the bundle must
    complete with the real DOCX renderings, a DOCX ZIP, and a DOCX merge; no
    ``.pdf`` artifact and no unresolved ``....pdf`` seek may appear.
    """
    case = family_python
    label, interpreter = case.label, case.interpreter
    if not _assemblyline_available(interpreter):
        pytest.skip(f"AssemblyLine is not provisioned for {label}")
    _assert_family_interpreter(case)
    root = real_workspace
    journey = worker_journey(
        interpreter, root, interview="al-bundle.yml", family=case.probe
    )

    started = journey.start()
    assert started["ok"], label
    answered = journey.answer("bundle_user_name=Simulator")
    assert answered["ok"], label
    assert answered["result"]["kind"] == "question", label
    assert any(
        item["kind"] == "pdf-skip" for item in answered.get("diagnostics", [])
    ), label

    ready = journey.evaluate("test_bundle.generate_downloads_task.ready()")
    assert ready["result"]["value"] == "True", label
    failed = journey.evaluate("test_bundle.generate_downloads_task.failed()")
    assert failed["result"]["value"] == "False", label

    done = journey.answer("bundle_task_ready=True")
    assert done["ok"], label
    html = done["result"]["subquestion_text"]
    assert "file://" in html, label
    assert ".docx" in html, label
    assert ".zip" in html, label
    assert ".pdf" not in html.lower(), label
    published = {item["extension"] for item in done["attachments"]}
    assert "docx" in published, label
    files = sorted(path.suffix for path in (root / ".simulator" / "files").glob("*"))
    assert ".pdf" not in files, label
    assert ".docx" in files and ".zip" in files, label


def test_checkbox_group_submission_defines_unselected_choices(
    family_python, real_workspace, worker_journey
):
    """A browser posts every checkbox choice, so an omitted one is False (#54).

    The next question's text indexes the unselected choice directly. Without
    the browser-shaped completion docassemble seeks the missing key, re-asks
    the checkbox screen, and never reaches the second question.
    """
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    questions = root / "docassemble" / "regression" / "data" / "questions"
    (questions / "checkbox-group.yml").write_text(
        "---\n"
        "question: Topics\n"
        "fields:\n"
        "  - label: no label\n"
        "    field: topics\n"
        "    datatype: checkboxes\n"
        "    choices:\n"
        "      - Housing: housing\n"
        "      - Benefits: benefits\n"
        "---\n"
        "mandatory: True\n"
        "question: ${ 'benefits is false' if topics['benefits'] is False else 'wrong' }\n"
    )
    journey = worker_journey(
        interpreter, root, interview="checkbox-group.yml", family=case.probe
    )

    started = journey.start()
    assert started["ok"], label
    assert started["result"]["question_text"] == "Topics", (label, started)

    answered = journey.answer('topics={"housing":true}')
    assert answered["ok"], (label, answered)
    assert answered["result"]["question_text"] == "benefits is false", (
        label,
        answered["result"],
    )


def test_review_continue_button_field_is_answerable(
    family_python, real_workspace, worker_journey
):
    """A review's continue button is the browser's ``True`` submission (#55)."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    questions = root / "docassemble" / "regression" / "data" / "questions"
    (questions / "review-continue.yml").write_text(
        "---\n"
        "id: intro\n"
        "mandatory: True\n"
        "question: Your name\n"
        "fields:\n"
        "  - Name: user_name\n"
        "---\n"
        "id: structured review\n"
        "mandatory: True\n"
        "question: Review\n"
        "review:\n"
        "  - label: Name\n"
        "    field: user_name\n"
        "continue button field: review_ok\n"
        "---\n"
        "mandatory: True\n"
        "question: Done\n"
        "subquestion: |\n"
        "  Reached the next screen.\n"
    )
    journey = worker_journey(
        interpreter, root, interview="review-continue.yml", family=case.probe
    )

    started = journey.start()
    assert started["ok"], label
    assert started["result"]["question_name"] == "ID intro", (label, started)

    review = journey.answer("user_name=Alice")
    assert review["ok"], (label, review)
    assert review["result"]["question_type"] == "review", (label, review)
    continue_fields = [
        field
        for field in review["result"]["fields"]
        if field.get("variable") == "review_ok"
    ]
    assert continue_fields == [
        {
            "variable": "review_ok",
            "type": "settrue",
            "visible": True,
            "required": False,
            "example": "review_ok=True",
        }
    ], (label, review["result"]["fields"])

    done = journey.answer("review_ok=True")
    assert done["ok"], (label, done)
    assert done["result"]["question_text"] == "Done", (label, done["result"])

    # ``--defaults`` presses Continue like the browser's button would.
    restarted = journey.start()
    assert restarted["ok"], label
    answered = journey.answer("user_name=Alice")
    assert answered["ok"], (label, answered)
    defaults = journey.answer(defaults=True)
    assert defaults["ok"], (label, defaults)
    assert defaults["result"]["question_text"] == "Done", (label, defaults["result"])


def test_fields_continue_button_submits_framework_consent(
    family_python, real_workspace, worker_journey
):
    """Whole-screen submission presses Continue; partial input does not (#59)."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    questions = root / "docassemble" / "regression" / "data" / "questions"
    (questions / "consent-continue.yml").write_text(
        "---\n"
        "mandatory: True\n"
        "code: |\n"
        "  consent_ok\n"
        "---\n"
        "id: framework consent\n"
        "question: Consent\n"
        "fields:\n"
        "  - note: Please agree before continuing.\n"
        "  - I agree: consent\n"
        "    datatype: yesno\n"
        "    default: True\n"
        "continue button field: consent_ok\n"
        "validation code: |\n"
        "  if not consent:\n"
        "    validation_error('You must agree.')\n"
        "---\n"
        "mandatory: True\n"
        "question: Done\n"
    )
    journey = worker_journey(
        interpreter, root, interview="consent-continue.yml", family=case.probe
    )

    started = journey.start()
    assert started["ok"], (label, started)
    assert started["result"]["fields"][-1] == {
        "variable": "consent_ok",
        "type": "settrue",
        "visible": True,
        "required": False,
        "example": "consent_ok=True",
    }, (label, started)

    partial = journey.answer("consent=true", partial=True)
    assert partial["ok"], (label, partial)
    assert partial["result"]["question_text"] == "Consent", (label, partial)
    undefined = journey.evaluate("'consent_ok' in locals()")
    assert undefined["ok"], (label, undefined)
    assert undefined["result"]["value"] == "False", (label, undefined)
    explicit = journey.answer("consent_ok=true")
    assert explicit["ok"], (label, explicit)
    assert explicit["result"]["question_text"] == "Done", (label, explicit)

    assert journey.start()["ok"], label
    ordinary = journey.answer("consent=true")
    assert ordinary["ok"], (label, ordinary)
    assert ordinary["result"]["question_text"] == "Done", (label, ordinary)

    assert journey.start()["ok"], label
    defaults = journey.answer(defaults=True)
    assert defaults["ok"], (label, defaults)
    assert defaults["result"]["question_text"] == "Done", (label, defaults)


def test_real_date_answer_formats_and_rejections_roll_back(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = real_workspace
    journey = worker_journey(interpreter, root, family=case.probe)
    assert journey.start()["ok"], label
    session = next((root / ".simulator" / "sessions").glob("*.pkl"))
    before = session.read_bytes()

    rejected = journey.answer("filing_date=2026-02-30", "caption=changed")
    assert not rejected["ok"], (label, rejected)
    assert rejected["error"]["kind"] == "answer-input", label
    assert session.read_bytes() == before, label

    accepted = journey.answer("filing_date=2026-08-26", "caption=2026-08-26")
    assert accepted["ok"], label
    assert (
        journey.evaluate("type(filing_date).__name__")["result"]["value"]
        == "'DADateTime'"
    ), label
    assert (
        journey.evaluate("filing_date.format('MM/dd/yyyy')")["result"]["value"]
        == "'08/26/2026'"
    ), label
    assert journey.evaluate("type(caption).__name__")["result"]["value"] == "'str'", (
        label
    )

    artifact = root / "date.docx"
    assert journey.request(
        "render",
        template="date.docx",
        no_assemble=True,
        output=str(artifact),
    )["ok"], label
    xml = _document_xml(artifact)
    assert "08/26/2026" in xml, label
    assert "2026-08-26" in xml, label

    assert journey.start()["ok"], label
    assert journey.answer("filing_date='2026-08-26'", code=True)["ok"], label
    assert (
        journey.evaluate("type(filing_date).__name__")["result"]["value"] == "'str'"
    ), label


def test_assemblyline_birthdate_metadata_compiles_and_starts(
    family_python, assemblyline_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    if not _assemblyline_available(interpreter):
        pytest.skip(f"AssemblyLine is not provisioned for {label}")
    root = assemblyline_workspace
    _assert_family_interpreter(case)
    journey = worker_journey(
        interpreter, root, interview="birthdate.yml", family=case.probe
    )

    checked = journey.request("check")
    assert checked["ok"], label
    assert checked["result"]["failures"] == 0, label

    questions = journey.request("questions")
    assert questions["ok"], label
    variables = [
        block["variables"]
        for block in questions["result"]["blocks"]
        if block["variables"]
    ]
    assert ["simulator_probe_birthdate"] in variables, label

    indexed = journey.request("index")
    assert indexed["ok"], label
    assert "simulator_probe_birthdate" in indexed["result"]["index"], label

    sessions = root / ".simulator" / "sessions"
    assert not sessions.exists() or not list(sessions.glob("*.pkl")), label

    started = journey.start()
    assert started["ok"], label
    screen = started["result"]
    assert screen["kind"] == "question", label
    assert screen["fields"][0]["type"] == "BirthDate", label
    assert screen["fields"][0]["variable"] == "simulator_probe_birthdate", label

    info = journey.request("info")
    report = info["result"]["runtime_compatibility"]
    assert report["assemblyline_installed"] is True, label
    assert report["tested_matrix"], label
    assert report["probe"]["capability"] == compatibility.PROBE_CAPABILITY, label


def test_assemblyline_backed_target_and_baseline_compile(
    family_python, assemblyline_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    if not _assemblyline_available(interpreter):
        pytest.skip(f"AssemblyLine is not provisioned for {label}")
    root = assemblyline_workspace
    journey = worker_journey(interpreter, root, interview="main.yml", family=case.probe)

    target = journey.request("check")
    assert target["ok"], label
    assert target["result"]["failures"] == 0, label
    # The include must actually contribute the baseline questions; a bare
    # target file alone would compile with a handful of blocks.
    assert target["result"]["results"][0]["blocks"] > 100, label

    # Default configuration must not miss the PostgreSQL-backed AssemblyLine
    # session metadata write: a fresh start reaches the target screen with no
    # database configured at all.
    started = journey.start()
    assert started["ok"], label
    screen = started["result"]
    assert screen["kind"] == "question", label
    assert screen["question_text"] == "AssemblyLine-backed target start", label

    baseline = _run(
        interpreter,
        root,
        "check",
        "--interview",
        "docassemble.AssemblyLine:data/questions/assembly_line.yml",
    )
    assert baseline["ok"], label
    assert baseline["result"]["failures"] == 0, label


def test_compatibility_checks_do_not_mutate_packages_or_sessions(
    family_python, assemblyline_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    if not _assemblyline_available(interpreter):
        pytest.skip(f"AssemblyLine is not provisioned for {label}")
    root = assemblyline_workspace
    repository = Path(__file__).resolve().parents[1]
    lock_before = (repository / "uv.lock").read_bytes()
    toolbox_file = _module_file(interpreter, "docassemble.ALToolbox.ThreePartsDate")
    toolbox_before = toolbox_file.read_bytes()

    journey = worker_journey(
        interpreter, root, interview="birthdate.yml", family=case.probe
    )
    for operation in ("check", "questions", "index"):
        assert journey.request(operation)["ok"], label

    assert (repository / "uv.lock").read_bytes() == lock_before, label
    assert toolbox_file.read_bytes() == toolbox_before, label
    sessions = root / ".simulator" / "sessions"
    assert not sessions.exists() or not list(sessions.glob("*.pkl")), label


def test_missing_assemblyline_include_is_a_structured_compile_failure(
    family_python, assemblyline_workspace
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = assemblyline_workspace

    payload = _run(
        interpreter,
        root,
        "check",
        "--interview",
        "missing-include.yml",
        expected_code=2,
    )

    assert payload["ok"] is False, label
    assert payload["error"]["kind"] == "compile", label
    assert "does-not-exist.yml" in json.dumps(payload["error"]), label
    sessions = root / ".simulator" / "sessions"
    assert not sessions.exists() or not list(sessions.glob("*.pkl")), label


def test_incompatible_assemblyline_pair_fails_structurally(
    family_python, incompatible_assemblyline_workspace
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    if not _assemblyline_available(interpreter):
        pytest.skip(f"AssemblyLine is not provisioned for {label}")
    root = incompatible_assemblyline_workspace

    checked = _run(
        interpreter,
        root,
        "check",
        "--interview",
        "birthdate.yml",
        expected_code=2,
    )
    assert checked["ok"] is False, label
    assert checked["error"]["kind"] == "runtime-compatibility", label
    details = checked["error"]["details"]
    assert details["failing_capability"] == compatibility.PROBE_CAPABILITY, label
    assert "alMonthLabel" in details["underlying_error"], label
    assert details["recovery"], label
    sessions = root / ".simulator" / "sessions"
    assert not sessions.exists() or not list(sessions.glob("*.pkl")), label

    started = _run(
        interpreter,
        root,
        "start",
        "--interview",
        "birthdate.yml",
        expected_code=2,
    )
    assert started["error"]["kind"] == "runtime-compatibility", label
    assert not sessions.exists() or not list(sessions.glob("*.pkl")), label

    human = _run_human(
        interpreter,
        root,
        "check",
        "--interview",
        "birthdate.yml",
        expected_code=2,
    )
    assert "runtime compatibility failure" in human, label
    assert "failing_capability:" in human, label
    assert details["docassemble_assemblyline"] in human, label
    assert "recovery:" in human, label


WHOLE_SCREEN_FIXTURE = (
    "---\n"
    "id: info\n"
    "mandatory: True\n"
    "question: |\n"
    "  Screen\n"
    "fields:\n"
    "  - Required name: person_name\n"
    "  - Optional nickname: nickname\n"
    "    required: False\n"
    "  - Optional date: extra_date\n"
    "    datatype: date\n"
    "    required: False\n"
    "  - Optional count: count\n"
    "    datatype: integer\n"
    "    min: 18\n"
    "    max: 100\n"
    "    required: False\n"
    "  - Optional ratio: ratio\n"
    "    datatype: number\n"
    "    required: False\n"
    "  - Agree: agree\n"
    "    datatype: yesno\n"
    "    required: False\n"
    "  - Declined: declined\n"
    "    datatype: noyes\n"
    "    required: False\n"
    "  - Refer: refer\n"
    "    datatype: yesnoradio\n"
    "    required: False\n"
    "  - Topics: topics\n"
    "    datatype: checkboxes\n"
    "    required: False\n"
    "    choices:\n"
    "      - Housing: housing\n"
    "      - Benefits: benefits\n"
    "  - Required topics: required_topics\n"
    "    datatype: checkboxes\n"
    "    choices:\n"
    "      - Housing: housing\n"
    "      - Benefits: benefits\n"
    "  - Maybe: maybe\n"
    "    datatype: yesnomaybe\n"
    "    required: False\n"
    "  - Three: three\n"
    "    datatype: threestate\n"
    "    required: False\n"
    "  - Empty topics: empty_topics\n"
    "    datatype: checkboxes\n"
    "    required: False\n"
    "    choices: []\n"
    "  - Upload: upload\n"
    "    datatype: file\n"
    "    required: False\n"
    "  - Bad default: bad_default\n"
    "    datatype: date\n"
    "    required: False\n"
    "    default: not-a-date\n"
    "  - Signature: signature_value\n"
    "    datatype: signature\n"
    "    required: True\n"
    "  - Hidden: hidden_value\n"
    "    required: True\n"
    "    show if:\n"
    "      code: |\n"
    "        False\n"
    "validation code: |\n"
    "  if defined('count'):\n"
    "    validated_inputs = (count, ratio, nickname)\n"
    "---\n"
    "id: summary\n"
    "mandatory: True\n"
    "question: |\n"
    "  Summary\n"
    "subquestion: |\n"
    "  ${ person_name } / ${ nickname } / ${ extra_date } / ${ ratio } /\n"
    "  ${ agree } / ${ declined } / ${ refer } / ${ topics } /\n"
    "  [${ signature_value }]\n"
)


def _whole_screen_workspace(tmp_path):
    package = tmp_path / "docassemble" / "screenanswer"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (questions / "main.yml").write_text(WHOLE_SCREEN_FIXTURE)
    return tmp_path


def test_answer_submits_the_whole_screen_across_families(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = _whole_screen_workspace(tmp_path)
    journey = worker_journey(interpreter, root, family=case.probe)

    def value(expression):
        response = journey.evaluate(expression)
        assert response["ok"], (label, expression, response)
        return response["result"]["value"]

    started = journey.start()
    assert started["ok"] and started["result"]["question_name"] == "ID info", label

    missing = journey.answer("extra_date=2026-01-01")
    assert missing["error"]["kind"] == "validation", (label, missing)
    assert any(
        "person_name" in item for item in missing["error"]["details"]["errors"]
    ), label
    still_open = journey.status()
    assert still_open["result"]["question_name"] == "ID info", label

    off_screen = journey.answer("person_name=Alice", "off_screen=1")
    assert off_screen["error"]["kind"] == "answer-input", (label, off_screen)
    assert any(
        "off_screen" in item for item in off_screen["error"]["details"]["errors"]
    ), label
    assert off_screen["error"]["details"]["missing_required"] == ["required_topics"], (
        label
    )

    parse_failure = journey.answer("extra_date=not-a-date")
    assert parse_failure["error"]["kind"] == "answer-input", (label, parse_failure)
    assert parse_failure["error"]["details"]["missing_required"] == [
        "person_name",
        "required_topics",
    ], label

    # "None of the above" answers a required checkbox group with every actual
    # choice false. Requiredness is not a minimum-positive-selection rule.
    no_selection = journey.answer(
        "person_name=Alice",
        'required_topics={"housing": false, "benefits": false}',
    )
    assert no_selection["ok"], (label, no_selection)
    assert no_selection["result"]["question_name"] == "ID summary", label
    assert value("required_topics.elements") == (
        "{'housing': False, 'benefits': False}"
    ), label

    assert journey.start()["ok"], label
    accepted = journey.answer(
        "person_name=Alice",
        'required_topics={"housing": true}',
    )
    assert accepted["ok"], label
    # Optional fields were submitted as browser blanks, so the flow reaches the
    # summary instead of re-seeking the same screen.
    assert accepted["result"]["question_name"] == "ID summary", (label, accepted)
    # Untouched inputs keep the value the browser would post: an empty string
    # for text and dates, and zero for an empty integer.
    assert value("nickname") == "''", label
    assert value("extra_date") == "''", label
    assert value("count") == "0", label
    assert value("ratio") == "0.0", label
    # Checkbox-style booleans take their unchecked value; noyes is True.
    assert value("agree is False") == "True", label
    assert value("declined is True") == "True", label
    assert value("refer is None") == "True", label
    # An untouched checkbox group is a DADict with every choice false.
    assert value("type(topics).__name__") == "'DADict'", label
    assert value("len(topics)") == "2", label
    assert value("list(topics.true_values())") == "[]", label
    # Gatherable objects repr inside the runtime context instead of failing.
    topics_repr = value("topics")
    assert "housing" in topics_repr, label
    assert "unrepr-able" not in topics_repr, label
    # Radio/maybe/threestate selections and empty checkbox lists are None, an
    # untouched file is None, and an unparseable default falls back to the
    # datatype's blank.
    for variable in ("maybe", "three", "empty_topics", "upload"):
        assert value(f"{variable} is None") == "True", (label, variable)
    assert value("bad_default") == "''", label
    # Signatures are never required; they become DAEmpty so documents render,
    # and hidden fields are neither assigned nor required.
    assert value("type(signature_value).__name__") == "'DAEmpty'", label
    assert value("str(signature_value)") == "''", label
    hidden = journey.evaluate("hidden_value")
    assert hidden["error"]["kind"] == "execution", label

    # An explicitly empty submission for a required field is rejected.
    assert journey.start()["ok"], label
    empty_required = journey.answer("person_name=")
    assert empty_required["error"]["kind"] == "validation", (label, empty_required)
    assert any(
        "person_name" in item and "is empty" in item
        for item in empty_required["error"]["details"]["errors"]
    ), label

    # Explicitly empty submissions follow the same per-datatype conversion.
    assert journey.start()["ok"], label
    emptied = journey.answer(
        "person_name=Alice",
        'required_topics={"housing": true}',
        "count=",
        "ratio=",
        "agree=",
    )
    assert emptied["ok"], label
    assert value("count") == "0", label
    assert value("ratio") == "0.0", label
    assert value("agree is None") == "True", label

    assert journey.start()["ok"], label
    answers = ("person_name=Alice", 'required_topics={"housing": true}')
    rejected = journey.answer(*answers, "count=0")
    assert rejected["error"]["kind"] == "validation", rejected
    cleared = journey.answer(*answers, "count=null", "ratio=None", "nickname=null")
    assert cleared["ok"], cleared
    assert value("validated_inputs") == "(0, 0.0, '')", label


OBJECT_NAMESPACE_FIXTURE = (
    "---\n"
    "modules:\n"
    "  - docassemble.regression.namespace_aware\n"
    "---\n"
    "objects:\n"
    "  - alice: DAObject\n"
    "  - bob: DAObject\n"
    "  - carol: DAObject\n"
    "---\n"
    "id: shortlist setup\n"
    "mandatory: True\n"
    "code: |\n"
    "  namespace_marker = True\n"
    "  alice.name = 'Alice'\n"
    "  bob.name = 'Bob'\n"
    "  carol.name = 'Carol'\n"
    "  if not defined('shortlist'):\n"
    "      shortlist = NamespaceAwareList('shortlist', auto_gather=False)\n"
    "      shortlist.append(bob)\n"
    "      shortlist.append(carol)\n"
    "---\n"
    "id: shortlist choice\n"
    "mandatory: True\n"
    "question: |\n"
    "  Who belongs on the shortlist?\n"
    "fields:\n"
    "  - Shortlist: shortlist\n"
    "    datatype: object_checkboxes\n"
    "    choices: |\n"
    "      [alice, carol]\n"
)


@pytest.mark.parametrize(
    "options, minimum",
    [
        ("", False),
        ("    none of the above: Nothing applies\n", False),
        ("    none of the above: False\n", False),
        ("    minlength: 1\n", True),
        ("    none of the above: False\n    minlength: 1\n", True),
    ],
    ids=["default-none", "custom-none", "no-none", "minimum", "no-none-minimum"],
)
@pytest.mark.parametrize("datatype", ["checkboxes", "object_checkboxes"])
def test_required_group_empty_answers_follow_browser_rules(
    family_python, tmp_path, worker_journey, options, minimum, datatype
):
    case = family_python
    package = tmp_path / "docassemble" / "emptyanswers"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    object_group = datatype == "object_checkboxes"
    choices = (
        "    choices: '[alice, bob]'\n"
        if object_group
        else "    choices:\n      - Alice: alice\n      - Bob: bob\n"
    )
    (questions / "main.yml").write_text(
        "---\nobjects:\n  - alice: DAObject\n  - bob: DAObject\n"
        "---\nmandatory: True\ncode: |\n  alice.name = 'Alice'\n  bob.name = 'Bob'\n"
        "---\nid: choices\nmandatory: True\nquestion: Who?\nfields:\n"
        f"  - People: people\n    datatype: {datatype}\n"
        + choices
        + options
        + "  - Note: note\n    required: False\n"
        + "---\nid: done\nmandatory: True\nquestion: Done\n"
    )
    journey = worker_journey(case.interpreter, tmp_path, family=case.probe)
    for raw in ("[]",) if object_group else ("{}", '{"alice": false, "bob": false}'):
        started = journey.start()
        assert started["ok"], (case.label, started)
        offered = started["result"]["fields"][0]["choices"]
        # An omitted answer is not an explicit "none" answer.
        missing = journey.answer("note=hello")
        assert missing["error"]["kind"] == "validation", (case.label, missing)

        answered = journey.answer(f"people={raw}")
        if minimum:
            assert answered["error"]["kind"] == "validation", (case.label, answered)
            assert journey.status()["result"]["question_name"] == "ID choices"
            undefined = journey.evaluate("defined('people')")
            assert undefined["result"]["value"] == "False", (case.label, undefined)
            choice = offered[0]["value"]
            positive = json.dumps([choice] if object_group else {choice: True})
            answered = journey.answer(f"people={positive}")
        assert answered["ok"], (case.label, answered)
        assert answered["result"]["question_name"] == "ID done", (case.label, answered)
        if not minimum:
            expression = "people.elements" if object_group else "people.true_values()"
            stored = journey.evaluate(expression)
            assert stored["result"]["value"] == "[]", (case.label, stored)


OBJECT_NAMESPACE_HELPER = (
    "from docassemble.base.functions import get_user_dict\n"
    "from docassemble.base.util import DAList\n"
    "\n"
    "\n"
    "class NamespaceAwareList(DAList):\n"
    '    """A list whose mutations resolve the interview, like walkup references."""\n'
    "\n"
    "    def init(self, *args, **kwargs):\n"
    "        super().init(*args, **kwargs)\n"
    "        self.auto_gather = False\n"
    "\n"
    "    def _require_namespace(self, operation):\n"
    "        if 'namespace_marker' not in get_user_dict():\n"
    "            raise RuntimeError(\n"
    "                'the interview namespace is unavailable to ' + operation\n"
    "            )\n"
    "\n"
    "    def append(self, item):\n"
    "        self._require_namespace('append')\n"
    "        super().append(item)\n"
    "\n"
    "    def remove(self, item):\n"
    "        self._require_namespace('remove')\n"
    "        super().remove(item)\n"
    "\n"
    "    def clear(self):\n"
    "        self._require_namespace('clear')\n"
    "        super().clear()\n"
)


def _object_namespace_workspace(tmp_path, question_fixture=OBJECT_NAMESPACE_FIXTURE):
    package = tmp_path / "docassemble" / "regression"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (package / "namespace_aware.py").write_text(OBJECT_NAMESPACE_HELPER)
    (questions / "main.yml").write_text(question_fixture)
    return tmp_path


def test_object_checkboxes_answer_applies_inside_the_interview_namespace(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = _object_namespace_workspace(tmp_path)
    journey = worker_journey(interpreter, root, family=case.probe)

    started = journey.start()
    assert started["ok"], (label, started)
    assert started["result"]["question_name"] == "ID shortlist choice", (label, started)
    choices = started["result"]["fields"][0]["choices"]
    assert len(choices) == 2, (label, started)
    alice = choices[0]["value"]

    accepted = journey.answer(f"shortlist={json.dumps([alice])}")

    assert accepted["ok"], (label, accepted)
    assert accepted["result"]["kind"] == "finished", (label, accepted)
    # Bob has no checkbox on the screen, so he survives. Carol is rendered and
    # unticked, so she is removed. Alice is ticked and appended.
    assert (
        journey.evaluate("[item.name for item in shortlist.elements]")["result"][
            "value"
        ]
        == "['Bob', 'Alice']"
    ), label
    assert journey.evaluate("shortlist.gathered")["result"]["value"] == "True", label


EMPTY_CHOICE_OBJECT_FIXTURE = (
    "---\n"
    "id: empty shortlist\n"
    "mandatory: True\n"
    "question: |\n"
    "  Anything to note?\n"
    "fields:\n"
    "  - Note: memo\n"
    "    datatype: text\n"
    "  - Shortlist: shortlist\n"
    "    datatype: object_checkboxes\n"
    "    choices: |\n"
    "      []\n"
)


EMPTY_CHOICE_NAMESPACE_FIXTURE = (
    "---\n"
    "modules:\n"
    "  - docassemble.regression.namespace_aware\n"
    "---\n"
    "id: empty namespace shortlist setup\n"
    "mandatory: True\n"
    "code: |\n"
    "  namespace_marker = True\n"
    "  if not defined('shortlist'):\n"
    "      shortlist = NamespaceAwareList('shortlist', auto_gather=False)\n"
    "---\n"
    "id: empty namespace shortlist\n"
    "mandatory: True\n"
    "question: |\n"
    "  Anything to note?\n"
    "fields:\n"
    "  - Note: memo\n"
    "    datatype: text\n"
    "    required: False\n"
    "  - Shortlist: shortlist\n"
    "    datatype: object_checkboxes\n"
    "    required: False\n"
    "    choices: |\n"
    "      []\n"
)


def _plain_question_workspace(tmp_path, fixture):
    package = tmp_path / "docassemble" / "regression"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (questions / "main.yml").write_text(fixture)
    return tmp_path


def test_required_empty_choice_object_group_is_cleared_and_gathered(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = _plain_question_workspace(tmp_path, EMPTY_CHOICE_OBJECT_FIXTURE)
    journey = worker_journey(interpreter, root, family=case.probe)

    started = journey.start()
    assert started["ok"], (label, started)
    assert started["result"]["question_name"] == "ID empty shortlist", (label, started)

    accepted = journey.answer("memo=hello")

    assert accepted["ok"], (label, accepted)
    # The group is required (the YAML sets no ``required: False``) and rendered
    # no choices, so the answer path clears and gathers it instead of failing
    # the required gate on a selection it could never receive.
    assert journey.evaluate("len(shortlist)")["result"]["value"] == "0", label
    assert journey.evaluate("shortlist.gathered")["result"]["value"] == "True", label


def test_empty_choice_object_group_clears_inside_the_interview_namespace(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = _object_namespace_workspace(tmp_path, EMPTY_CHOICE_NAMESPACE_FIXTURE)
    journey = worker_journey(interpreter, root, family=case.probe)

    started = journey.start()
    assert started["ok"], (label, started)
    assert started["result"]["question_name"] == "ID empty namespace shortlist", (
        label,
        started,
    )

    accepted = journey.answer("memo=hello", "shortlist=[]")

    assert accepted["ok"], (label, accepted)
    # The list existed before the screen and refuses mutations from outside the
    # interview namespace, so clearing it proves the exec'd path.
    assert journey.evaluate("len(shortlist)")["result"]["value"] == "0", label
    assert journey.evaluate("shortlist.gathered")["result"]["value"] == "True", label


def test_partial_answer_keeps_the_permissive_mode_across_families(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = _whole_screen_workspace(tmp_path)
    journey = worker_journey(interpreter, root, family=case.probe)
    assert journey.start()["ok"], label

    permissive = journey.answer("extra_date=2026-01-01", partial=True)

    assert permissive["ok"], label
    assert permissive["result"]["question_name"] == "ID info", (label, permissive)
    assert any("person_name" in item for item in permissive["result"]["warnings"]), (
        label
    )
    undefined = journey.evaluate("nickname")
    assert undefined["error"]["kind"] == "execution", label


def _worker_fixture(root: Path) -> str:
    package = root / "docassemble" / "worker_probe"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (questions / "main.yml").write_text(
        "---\n"
        "mandatory: True\n"
        "code: |\n"
        '  print("AUTHORED-WORKER-OUTPUT")\n'
        "  worker_value\n"
        "---\n"
        "question: Worker value\n"
        "field: worker_value\n",
        encoding="utf-8",
    )
    return "docassemble.worker_probe:data/questions/main.yml"


def test_worker_protocol_keeps_real_interview_output_separate(family_python, tmp_path):
    identity = _worker_fixture(tmp_path)
    journey = tmp_path / "journey.json"
    journey.write_text(
        json.dumps(
            [
                {"id": "one", "operation": "start"},
                {"id": "two", "operation": "status"},
            ]
        ),
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            str(family_python.interpreter),
            "-m",
            "docassemble_simulator",
            "--root",
            str(tmp_path),
            "--interview",
            identity,
            "--offline",
            "run",
            "--journey",
            str(journey),
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_environment(),
        timeout=120,
    )

    assert completed.returncode == 0, completed.stderr
    responses = [json.loads(line) for line in completed.stdout.splitlines()]
    assert [response["id"] for response in responses] == ["one", "two"]
    assert all(response["ok"] for response in responses)
    assert "AUTHORED-WORKER-OUTPUT" in completed.stderr


def test_real_worker_timeout_keeps_the_previous_saved_session(family_python, tmp_path):
    package = tmp_path / "docassemble" / "worker_timeout"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (questions / "main.yml").write_text(
        "---\n"
        "mandatory: True\n"
        "code: |\n"
        "  counter = 1\n"
        "  done\n"
        "---\n"
        "question: Done\n"
        "field: done\n",
        encoding="utf-8",
    )

    from docassemble_simulator.runner import SimulatorRunner

    with SimulatorRunner(
        tmp_path,
        interview="docassemble.worker_timeout:data/questions/main.yml",
        python=family_python.interpreter,
        offline=True,
        seek_diagnostics="off",
        timeout=30,
    ) as runner:
        started = runner.start()
        assert started.ok, started
        timed_out = runner.request(
            "exec",
            code="counter = 2\nimport time\ntime.sleep(1)",
            assemble=False,
            timeout=0.05,
        )
        assert not timed_out.ok
        assert timed_out.error["kind"] == "timeout"
        assert timed_out.error["details"]["operation"] == "exec"
        assert timed_out.error["details"]["timeout"] == 0.05

        counter = runner.evaluate("counter")
        assert counter.ok, counter
        assert counter.result["value"] == "1"


def test_worker_timeout_is_typed_for_background_action(family_python, tmp_path):
    package = tmp_path / "docassemble" / "background_timeout"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (questions / "main.yml").write_text(
        "---\n"
        "mandatory: True\n"
        "code: |\n"
        "  task = background_action('pause')\n"
        "  task.get()\n"
        "---\n"
        "event: pause\n"
        "code: |\n"
        "  import time\n"
        "  time.sleep(1)\n"
        "  background_response('done')\n",
        encoding="utf-8",
    )

    from docassemble_simulator.runner import SimulatorRunner

    with SimulatorRunner(
        tmp_path,
        interview="docassemble.background_timeout:data/questions/main.yml",
        python=family_python.interpreter,
        offline=True,
        seek_diagnostics="off",
        timeout=30,
    ) as runner:
        timed_out = runner.request("start", timeout=0.05)
        assert not timed_out.ok
        assert timed_out.error["kind"] == "timeout"
        assert timed_out.error["details"]["operation"] == "start"


def _reload_workspace(tmp_path):
    """A two-screen interview whose second screen imports a helper module."""
    package = tmp_path / "docassemble" / "reload"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "helpers.py").write_text(
        "def greeting(value):\n    return f'v1:{value}'\n", encoding="utf-8"
    )
    main = questions / "main.yml"
    main.write_text(
        "---\n"
        "modules:\n"
        "  - docassemble.reload.helpers\n"
        "---\n"
        "mandatory: True\n"
        "question: First screen\n"
        "fields:\n"
        "  - Name: user_name\n"
        "---\n"
        "mandatory: True\n"
        "question: Second screen\n"
        "subquestion: |\n"
        "  ${ greeting(user_name) }\n"
        "fields:\n"
        "  - Color: favorite_color\n",
        encoding="utf-8",
    )
    return main


RELOAD_INTERVIEW_EDITED = (
    "---\n"
    "modules:\n"
    "  - docassemble.reload.helpers\n"
    "---\n"
    "mandatory: True\n"
    "question: First screen\n"
    "fields:\n"
    "  - Name: user_name\n"
    "---\n"
    "mandatory: True\n"
    "question: Renamed second screen\n"
    "subquestion: |\n"
    "  ${ greeting(user_name) }\n"
    "fields:\n"
    "  - Color: favorite_color\n"
    "---\n"
    "mandatory: True\n"
    "question: Third screen\n"
    "fields:\n"
    "  - Fresh: new_value\n"
)
"""The reload workspace's interview plus a screen the pre-edit program lacks."""


def _reload_session_files(tmp_path):
    sessions = tmp_path / ".simulator" / "sessions"
    return sorted(sessions.glob("*.pkl")) if sessions.is_dir() else []


def _mark_source_changed(path):
    """Give the edit an unmistakable timestamp independent of clock resolution."""
    edited = time.time() + 5
    os.utime(path, (edited, edited))


def test_worker_reloads_edited_interview_and_helper_without_restart(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    main = _reload_workspace(root)

    journey = worker_journey(
        interpreter,
        root,
        interview="docassemble.reload:data/questions/main.yml",
        family=case.probe,
    )
    try:
        started = journey.start()
        assert started["ok"], (label, started)
        assert started["result"]["question_text"] == "First screen", (label, started)

        answered = journey.answer("user_name=Ada")
        assert answered["ok"], (label, answered)
        assert answered["result"]["question_text"] == "Second screen", (label, answered)
        assert "v1:Ada" in answered["result"].get("subquestion_text", ""), (
            label,
            answered,
        )
        assert len(_reload_session_files(root)) == 1, label

        # Edit both the interview (rename the screen) and the helper it imports,
        # then drive another operation on the same running worker.
        main.write_text(
            "---\n"
            "modules:\n"
            "  - docassemble.reload.helpers\n"
            "---\n"
            "mandatory: True\n"
            "question: First screen\n"
            "fields:\n"
            "  - Name: user_name\n"
            "---\n"
            "mandatory: True\n"
            "question: Renamed second screen\n"
            "subquestion: |\n"
            "  ${ greeting(user_name) }\n"
            "fields:\n"
            "  - Color: favorite_color\n",
            encoding="utf-8",
        )
        (root / "docassemble" / "reload" / "helpers.py").write_text(
            "def greeting(value):\n    return f'v2:{value}'\n", encoding="utf-8"
        )
        _mark_source_changed(main)

        reloaded = journey.refresh()
        assert reloaded["ok"], (label, reloaded)
        assert reloaded["result"]["question_text"] == "Renamed second screen", (
            label,
            reloaded,
        )
        # The helper module was evicted from sys.modules, so the recompiled
        # program renders the edited helper.
        assert "v2:Ada" in reloaded["result"].get("subquestion_text", ""), (
            label,
            reloaded,
        )
        # The Saved session survived the reload: the answered value is intact.
        preserved = journey.evaluate("user_name")
        assert preserved["ok"], (label, preserved)
        assert preserved["result"]["value"] == "'Ada'", (label, preserved)
        assert len(_reload_session_files(root)) == 1, label

        # Repeated operations on the (now unchanged) program stay warm and do
        # not replace the saved session.
        again = journey.refresh()
        assert again["ok"], (label, again)
        assert again["result"]["question_text"] == "Renamed second screen", (
            label,
            again,
        )

        # reset remains the explicit way to clear the Saved session.
        reset = journey.request("reset")
        assert reset["ok"], (label, reset)
        assert _reload_session_files(root) == [], label
    finally:
        journey.close()


def test_worker_reload_of_invalid_interview_keeps_saved_session(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    main = _reload_workspace(root)

    journey = worker_journey(
        interpreter,
        root,
        interview="docassemble.reload:data/questions/main.yml",
        family=case.probe,
    )
    # The expected compile failure is reported on stderr by the runtime.
    journey.allow_stderr("docassemble.reload:data/questions/main.yml")
    try:
        assert journey.start()["ok"], label
        answered = journey.answer("user_name=Ada")
        assert answered["ok"], (label, answered)
        before = _reload_session_files(root)
        assert len(before) == 1, label

        # An invalid source must surface the typed compile error and leave the
        # Saved session untouched.
        main.write_text("---\nquestion: [unterminated\n", encoding="utf-8")
        _mark_source_changed(main)

        failed = journey.refresh()
        assert failed["ok"] is False, (label, failed)
        assert failed["error"]["kind"] == "compile", (label, failed)
        assert _reload_session_files(root) == before, label

        # status reads the durable outcome without compiling, so it still works.
        status = journey.status()
        assert status["ok"], (label, status)
        assert status["result"]["question_text"] == "Second screen", (label, status)
    finally:
        journey.close()


def test_worker_reloads_module_only_edit_without_restart(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    _reload_workspace(root)
    helper = root / "docassemble" / "reload" / "helpers.py"

    journey = worker_journey(
        interpreter,
        root,
        interview="docassemble.reload:data/questions/main.yml",
        family=case.probe,
    )
    try:
        started = journey.start()
        assert started["ok"], (label, started)
        answered = journey.answer("user_name=Ada")
        assert answered["ok"], (label, answered)
        assert answered["result"]["question_text"] == "Second screen", (label, answered)
        assert "v1:Ada" in answered["result"].get("subquestion_text", ""), (
            label,
            answered,
        )

        # Edit only the helper module; the interview YAML is unchanged.
        helper.write_text(
            "def greeting(value):\n    return f'v2:{value}'\n", encoding="utf-8"
        )
        _mark_source_changed(helper)

        reloaded = journey.refresh()
        assert reloaded["ok"], (label, reloaded)
        assert reloaded["result"]["question_text"] == "Second screen", (label, reloaded)
        assert "v2:Ada" in reloaded["result"].get("subquestion_text", ""), (
            label,
            reloaded,
        )
        # The Saved session still holds the answered value.
        preserved = journey.evaluate("user_name")
        assert preserved["ok"], (label, preserved)
        assert preserved["result"]["value"] == "'Ada'", (label, preserved)
    finally:
        journey.close()


def _included_reload_workspace(tmp_path):
    """A main interview whose second screen lives in an included YAML."""
    package = tmp_path / "docassemble" / "reload"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    main = questions / "main.yml"
    main.write_text(
        "---\n"
        "mandatory: True\n"
        "question: First screen\n"
        "fields:\n"
        "  - Name: user_name\n"
        "---\n"
        "include:\n"
        "  - screens.yml\n",
        encoding="utf-8",
    )
    screens = questions / "screens.yml"
    screens.write_text(
        "---\n"
        "mandatory: True\n"
        "question: Second screen\n"
        "fields:\n"
        "  - Color: favorite_color\n",
        encoding="utf-8",
    )
    return main, screens


def test_worker_reloads_edited_included_yaml_without_restart(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    _main, screens = _included_reload_workspace(root)

    journey = worker_journey(
        interpreter,
        root,
        interview="docassemble.reload:data/questions/main.yml",
        family=case.probe,
    )
    try:
        assert journey.start()["ok"], label
        answered = journey.answer("user_name=Ada")
        assert answered["ok"], (label, answered)
        assert answered["result"]["question_text"] == "Second screen", (
            label,
            answered,
        )

        # The edited screen is in an included YAML the selected source never
        # names; the worker must still invalidate and serve the new program.
        screens.write_text(
            "---\n"
            "mandatory: True\n"
            "question: Renamed included screen\n"
            "fields:\n"
            "  - Color: favorite_color\n",
            encoding="utf-8",
        )
        _mark_source_changed(screens)

        reloaded = journey.refresh()
        assert reloaded["ok"], (label, reloaded)
        assert reloaded["result"]["question_text"] == "Renamed included screen", (
            label,
            reloaded,
        )
    finally:
        journey.close()


def test_worker_reload_of_missing_included_yaml_is_a_compile_error(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    _main, screens = _included_reload_workspace(root)

    journey = worker_journey(
        interpreter,
        root,
        interview="docassemble.reload:data/questions/main.yml",
        family=case.probe,
    )
    journey.allow_stderr("docassemble.reload:data/questions/main.yml")
    journey.allow_stderr("screens.yml")
    try:
        started = journey.start()
        assert started["ok"], (label, started)
        answered = journey.answer("user_name=Ada")
        assert answered["ok"], (label, answered)
        before = _reload_session_files(root)
        assert len(before) == 1, label

        # A missing included source behaves like a missing main source: the
        # reload surfaces the typed compile error and leaves the session alone.
        screens.unlink()
        failed = journey.refresh()
        assert failed["ok"] is False, (label, failed)
        assert failed["error"]["kind"] == "compile", (label, failed)
        assert _reload_session_files(root) == before, label
    finally:
        journey.close()


def test_worker_reloads_same_second_helper_edit_from_fresh_bytecode(
    family_python, tmp_path, worker_journey
):
    """A same-size, same-integer-second helper edit must not serve old bytecode."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    _reload_workspace(root)
    helper = root / "docassemble" / "reload" / "helpers.py"

    # Both edits land in the same integer second; only the fraction differs, so
    # the reload is detected while CPython's timestamp ``.pyc`` still validates.
    base = int(time.time()) + 0.2
    os.utime(helper, (base, base))

    journey = worker_journey(
        interpreter,
        root,
        interview="docassemble.reload:data/questions/main.yml",
        family=case.probe,
    )
    try:
        started = journey.start()
        assert started["ok"], (label, started)
        answered = journey.answer("user_name=Ada")
        assert answered["ok"], (label, answered)
        assert "v1:Ada" in answered["result"].get("subquestion_text", ""), (
            label,
            answered,
        )

        helper.write_text(
            "def greeting(value):\n    return f'v2:{value}'\n", encoding="utf-8"
        )
        edited = base + 0.4
        assert int(edited) == int(base), label
        os.utime(helper, (edited, edited))

        reloaded = journey.refresh()
        assert reloaded["ok"], (label, reloaded)
        assert "v2:Ada" in reloaded["result"].get("subquestion_text", ""), (
            label,
            reloaded,
        )
    finally:
        journey.close()


CATALOG_WARM_HARNESS = """\
import json
import sys
from pathlib import Path

from docassemble_simulator._runtime import SimulatorRuntime
from docassemble_simulator.bootstrap import bootstrap
from docassemble_simulator.execution import InterviewExecution, Refresh, Start
from docassemble_simulator.preflight import ensure_importable

root = Path(sys.argv[1]).resolve()
identity = sys.argv[2]
session_directory = Path(sys.argv[3]).resolve()
with SimulatorRuntime().activate(root):
    ensure_importable(root, offline=True)
    bootstrap()
    execution = InterviewExecution(
        root,
        identity,
        session_directory=session_directory,
        cache_interview=True,
    )
    key = execution._identity
    started = execution.run(Start())
    compiled_first = execution._catalog._compiled.get(key)
    refreshed = execution.run(Refresh())
    compiled_second = execution._catalog._compiled.get(key)
    print(json.dumps({
        "start_ok": started.ok,
        "refresh_ok": refreshed.ok,
        "compiled": compiled_first is not None,
        "same_object": compiled_first is compiled_second,
    }))
"""


def test_catalog_reuses_the_compiled_interview_across_operations(
    family_python, tmp_path
):
    """Two operations on an unchanged interview reuse the compiled object."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    _reload_workspace(root)

    completed = subprocess.run(
        [
            str(interpreter),
            "-c",
            CATALOG_WARM_HARNESS,
            str(root),
            "docassemble.reload:data/questions/main.yml",
            str(tmp_path / "warm-sessions"),
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_environment(),
        timeout=180,
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    observed = json.loads(completed.stdout.strip())
    assert observed["start_ok"], (label, observed)
    assert observed["refresh_ok"], (label, observed)
    assert observed["compiled"] is True, (label, observed)
    assert observed["same_object"] is True, (label, observed)


def _nested_reload_workspace(tmp_path):
    """A cross-package interview whose includes need real path resolution.

    ``main.yml`` (package ``reload``) includes an abbreviated colon identity
    ``docassemble.other:screens.yml`` and a nested cross-package file
    ``docassemble.other:data/questions/section.yml``, whose own relative
    include ``screens2.yml`` resolves against ``other``'s questions directory.
    """
    for package in ("reload", "other"):
        directory = tmp_path / "docassemble" / package
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "__init__.py").write_text("", encoding="utf-8")
    main = tmp_path / "docassemble" / "reload" / "data" / "questions" / "main.yml"
    main.parent.mkdir(parents=True, exist_ok=True)
    main.write_text(
        "---\n"
        "mandatory: True\n"
        "question: First screen\n"
        "fields:\n"
        "  - Name: user_name\n"
        "---\n"
        "include:\n"
        "  - docassemble.other:screens.yml\n"
        "  - docassemble.other:data/questions/section.yml\n",
        encoding="utf-8",
    )
    other = tmp_path / "docassemble" / "other" / "data" / "questions"
    other.mkdir(parents=True, exist_ok=True)
    abbreviated = other / "screens.yml"
    abbreviated.write_text(
        "---\n"
        "mandatory: True\n"
        "question: Abbreviated screen\n"
        "fields:\n"
        "  - Abbrev: abbrev_value\n",
        encoding="utf-8",
    )
    section = other / "section.yml"
    section.write_text(
        "---\n"
        "include:\n"
        "  - screens2.yml\n"
        "---\n"
        "mandatory: True\n"
        "question: Section screen\n"
        "fields:\n"
        "  - Section: section_value\n",
        encoding="utf-8",
    )
    nested = other / "screens2.yml"
    nested.write_text(
        "---\n"
        "mandatory: True\n"
        "question: Nested sibling screen\n"
        "fields:\n"
        "  - Nested: nested_value\n",
        encoding="utf-8",
    )
    return {
        "main": main,
        "abbreviated": abbreviated,
        "section": section,
        "nested": nested,
    }


WATCH_HARNESS = """\
import json
import os
import sys
from pathlib import Path

from docassemble_simulator._runtime import SimulatorRuntime
from docassemble_simulator.bootstrap import bootstrap
from docassemble_simulator.execution import InterviewExecution, Refresh, Start
from docassemble_simulator.preflight import ensure_importable

root = Path(sys.argv[1]).resolve()
identity = sys.argv[2]
session_directory = Path(sys.argv[3]).resolve()
target = Path(sys.argv[4]).resolve()
with SimulatorRuntime().activate(root):
    ensure_importable(root, offline=True)
    bootstrap()
    execution = InterviewExecution(
        root,
        identity,
        session_directory=session_directory,
        cache_interview=True,
    )
    key = execution._identity
    started = execution.run(Start())
    compiled_first = execution._catalog._compiled.get(key)
    # Edit the target in place with a distinct mtime, then drive one more
    # operation so the reload check runs.
    target.write_text(target.read_text(encoding="utf-8") + "\\n", encoding="utf-8")
    stamp = os.stat(target).st_mtime + 10
    os.utime(target, (stamp, stamp))
    refreshed = execution.run(Refresh())
    compiled_second = execution._catalog._compiled.get(key)
    print(json.dumps({
        "start_ok": started.ok,
        "refresh_ok": refreshed.ok,
        "compiled": compiled_first is not None,
        "reloaded": compiled_second is not compiled_first,
    }))
"""


def _run_watch_harness(interpreter, root, target, session_directory):
    completed = subprocess.run(
        [
            str(interpreter),
            "-c",
            WATCH_HARNESS,
            str(root),
            "docassemble.reload:data/questions/main.yml",
            str(session_directory),
            str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
        env=_environment(),
        timeout=180,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return json.loads(completed.stdout.strip())


def test_watch_set_covers_abbreviated_colon_include(family_python, tmp_path):
    """An abbreviated ``pkg:file`` include is watched at its real path."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    paths = _nested_reload_workspace(root)

    observed = _run_watch_harness(
        interpreter, root, paths["abbreviated"], tmp_path / "abbrev-sessions"
    )

    assert observed["start_ok"] and observed["refresh_ok"], (label, observed)
    assert observed["compiled"] is True, (label, observed)
    assert observed["reloaded"] is True, (label, observed)


def test_watch_set_covers_cross_package_nested_sibling(family_python, tmp_path):
    """A relative include is watched against its own owning source's dir."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    paths = _nested_reload_workspace(root)

    observed = _run_watch_harness(
        interpreter, root, paths["nested"], tmp_path / "nested-sessions"
    )

    assert observed["start_ok"] and observed["refresh_ok"], (label, observed)
    assert observed["compiled"] is True, (label, observed)
    assert observed["reloaded"] is True, (label, observed)


def test_watch_set_ignores_yaml_outside_workspace(family_python, tmp_path):
    """A YAML outside the resolved workspace root is not watched."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    _nested_reload_workspace(root)
    outside = tmp_path.parent / (tmp_path.name + "-outside-yaml")
    outside_questions = outside / "docassemble" / "pkg" / "data" / "questions"
    outside_questions.mkdir(parents=True)
    outside_yaml = outside_questions / "extra.yml"
    outside_yaml.write_text(
        "---\nquestion: Outside\nfields:\n  - X: x_value\n", encoding="utf-8"
    )

    observed = _run_watch_harness(
        interpreter, root, outside_yaml, tmp_path / "outside-sessions"
    )

    assert observed["start_ok"] and observed["refresh_ok"], (label, observed)
    assert observed["compiled"] is True, (label, observed)
    assert observed["reloaded"] is False, (label, observed)


def _scan_reload_workspace(tmp_path):
    """An interview whose include-only routing and features files are watched.

    ``routing.yml`` contains only an ``include:`` directive and ``features.yml``
    only a ``features:`` document, so neither contributes a compiled question
    and only the questions-tree scan can watch them.
    """
    package = tmp_path / "docassemble" / "reload"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    main = questions / "main.yml"
    main.write_text(
        "---\n"
        "mandatory: True\n"
        "question: First screen\n"
        "fields:\n"
        "  - Name: user_name\n"
        "---\n"
        "include:\n"
        "  - routing.yml\n"
        "  - features.yml\n",
        encoding="utf-8",
    )
    routing = questions / "routing.yml"
    routing.write_text("---\ninclude:\n  - a.yml\n", encoding="utf-8")
    screen_a = questions / "a.yml"
    screen_a.write_text(
        "---\nmandatory: True\nquestion: Screen A\nfields:\n  - A: a_value\n",
        encoding="utf-8",
    )
    screen_b = questions / "b.yml"
    screen_b.write_text(
        "---\nmandatory: True\nquestion: Screen B\nfields:\n  - B: b_value\n",
        encoding="utf-8",
    )
    features = questions / "features.yml"
    features.write_text("---\nfeatures:\n  progress bar: true\n", encoding="utf-8")
    return {
        "main": main,
        "routing": routing,
        "screen_a": screen_a,
        "screen_b": screen_b,
        "features": features,
    }


def test_worker_reloads_include_only_routing_change(
    family_python, tmp_path, worker_journey
):
    """An include-only routing file's changed target serves the new screen."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    paths = _scan_reload_workspace(root)

    journey = worker_journey(
        interpreter,
        root,
        interview="docassemble.reload:data/questions/main.yml",
        family=case.probe,
    )
    try:
        assert journey.start()["ok"], label
        answered = journey.answer("user_name=Ada")
        assert answered["ok"], (label, answered)
        assert answered["result"]["question_text"] == "Screen A", (label, answered)

        # routing.yml has no compiled question; only the questions-tree scan
        # watches it, and its new include must be served after a reload.
        paths["routing"].write_text("---\ninclude:\n  - b.yml\n", encoding="utf-8")
        _mark_source_changed(paths["routing"])

        reloaded = journey.refresh()
        assert reloaded["ok"], (label, reloaded)
        assert reloaded["result"]["question_text"] == "Screen B", (label, reloaded)
    finally:
        journey.close()


def test_watch_set_covers_features_only_document(family_python, tmp_path):
    """A features-only document edit reloads through the questions-tree scan."""
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    root = tmp_path
    paths = _scan_reload_workspace(root)

    observed = _run_watch_harness(
        interpreter, root, paths["features"], tmp_path / "features-sessions"
    )

    assert observed["start_ok"] and observed["refresh_ok"], (label, observed)
    assert observed["compiled"] is True, (label, observed)
    assert observed["reloaded"] is True, (label, observed)


def _clean_table_row_payload(value):
    if isinstance(value, dict):
        return {
            key: _clean_table_row_payload(item)
            for key, item in value.items()
            if item is not None
        }
    if isinstance(value, list):
        return [_clean_table_row_payload(item) for item in value]
    if isinstance(value, str):
        # Only delimiter rows: preserve text, cell content and alignment.
        return re.sub(
            r"(?m)^((?=[^\n]*\|)[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*"
            r"(?:\|[ \t]*:?-{3,}:?[ \t]*)*\|?[ \t]*)$",
            lambda match: re.sub(r"-+", "---", match.group()),
            value,
        )
    return value


@pytest.mark.parametrize("auto", [False, True])
def test_activated_seek_preserves_native_action_interview_identity(
    family_python, real_workspace, monkeypatch, auto
):
    from docassemble_simulator import SimulatorRunner

    for key, value in _environment().items():
        monkeypatch.setenv(key, value)
    questions = real_workspace / "docassemble" / "regression" / "data" / "questions"
    (questions / "seek_actions.yml").write_text("""---
include:
  - seek_action_target.yml
---
mandatory: True
question: Home
fields:
  - Name: home_name
""")
    (questions / "seek_action_target.yml").write_text("""---
question: Sought screen
fields:
  - Required answer: target
  - note: |
      ${ action_button_html(url_action('mark', value=1), label='Direct action') }
      ${ action_button_html(url_ask([{'action': 'mark', 'arguments': {'value': 2}}]), label='Ordered action') }
---
event: mark
code: |
  last_action = action_arguments()['value']
""")
    with SimulatorRunner(
        real_workspace,
        interview="seek_actions.yml",
        python=family_python.interpreter,
        isolate=False,
        offline=True,
        timeout=60,
    ) as runner:
        started = runner.start()
        assert started.ok, started.error
        for index in range(2):
            sought = runner.request("seek", variable="target", activate=True, auto=auto)
            assert sought.ok, sought.error
            saved = runner.status().result
            actions = saved["actions"]
            assert [a.get("unsupported") for a in actions] == [None, None]
            assert saved["interview"] == started.result["interview"]
            assert (
                saved["interview"]
                == "docassemble.regression:data/questions/seek_actions.yml"
            )
            pressed = runner.action(actions[index]["id"])
            assert pressed.ok, pressed.error
            assert runner.evaluate("last_action").result["value"] == str(index + 1)


def test_markdown_screen_actions_and_browser_visibility_across_families(
    family_python, real_workspace, monkeypatch
):
    from docassemble_simulator import SimulatorRunner

    for key, value in _environment().items():
        monkeypatch.setenv(key, value)
    questions = real_workspace / "docassemble" / "regression" / "data" / "questions"
    (questions / "markdown_actions.yml").write_text("""---
mandatory: True
code: |
  show_action = False
  hide_action = True
---
mandatory: True
question: |
  [Question action](${ url_action('note_event', value='question') })
subquestion: |
  [Subquestion action][sub-action]

  [sub-action]: ${ url_action('note_event', value='subquestion') }

  `[Not a link](${ url_action('note_event', value='code') })`
fields:
  - note: |
      [Note **action**](${ url_action('note_event', value='trust') })
  - note: |
      [Hidden action](${ url_action('note_event', value='hidden') })
    show if: show_action
  - note: |
      [Hidden action](${ url_action('note_event', value='hidden') })
    hide if: hide_action
  - html: |
      [Raw HTML is not Markdown](${ url_action('note_event', value='raw') })
---
event: note_event
code: |
  last_action = action_arguments()['value']
""")
    with SimulatorRunner(
        real_workspace,
        interview="markdown_actions.yml",
        python=family_python.interpreter,
        isolate=False,
        offline=True,
        timeout=60,
    ) as runner:
        started = runner.start()
        assert started.ok, started.error
        actions = started.result["actions"]
        assert [a["label"] for a in actions] == [
            "Question action",
            "Subquestion action",
            "Note action",
        ]
        assert runner.action(actions[-1]["id"]).ok
        assert runner.evaluate("last_action").result["value"] == "'trust'"


@pytest.mark.parametrize("visible", [True, False, None])
def test_generated_note_actions_preserve_browser_visibility(
    family_python, real_workspace, monkeypatch, visible
):
    from docassemble_simulator import SimulatorRunner

    for key, value in _environment().items():
        monkeypatch.setenv(key, value)
    questions = real_workspace / "docassemble" / "regression" / "data" / "questions"
    initial = f"flag = {visible!r}" if visible is not None else "pass"
    (questions / "generated_actions.yml").write_text(
        """---
mandatory: True
code: |
  INITIAL_VALUE
---
id: generated controls
mandatory: True
question: Generated controls
fields:
  - code: |
      [
        {'note': action_button_html(url_action('note_event'), label='Generated show'), 'show if': 'flag'},
        {'note': action_button_html(url_action('note_event'), label='Generated hide'), 'hide if': 'flag'},
      ]
---
event: note_event
code: |
  pressed = True
""".replace("INITIAL_VALUE", initial)
    )
    with SimulatorRunner(
        real_workspace,
        interview="generated_actions.yml",
        python=family_python.interpreter,
        isolate=False,
        offline=True,
        timeout=60,
    ) as runner:
        started = runner.start()
        assert started.ok, started.error
        actions = started.result["actions"]
        if visible is None:
            assert actions == []
        else:
            assert [a["label"] for a in actions] == [
                "Generated show" if visible else "Generated hide"
            ]
            changed = runner.execute(f"flag = {not visible!r}")
            assert changed.ok, changed.error
            assert [a["label"] for a in changed.result["actions"]] == [
                "Generated hide" if visible else "Generated show"
            ]
            assert not runner.action(actions[0]["id"]).ok
            assert runner.status().result == changed.result


def test_note_action_sequence_creates_selectable_trust_and_replays(
    family_python, real_workspace, monkeypatch, tmp_path
):
    from docassemble_simulator import SimulatorRunner
    from docassemble_simulator.trace import load_trace

    for key, value in _environment().items():
        monkeypatch.setenv(key, value)
    interpreter = family_python.interpreter
    root = real_workspace
    questions = root / "docassemble" / "regression" / "data" / "questions"
    (questions / "screen_actions.yml").write_text("""---
objects:
  - people: DAList.using(object_type=DAObject, complete_attribute='complete', auto_gather=False, elements=[])
---
code: |
  for person in people.elements:
    person.complete
  people.gathered = True
---
mandatory: True
question: Choose a trust
fields:
  - Trust: selected_trust
    datatype: object_radio
    choices: |
      [item for item in people.elements if item.entity == 'trust']
  - note: |
      ${ action_button_html(url_ask([{'action': 'people.new_item_parameters', 'arguments': {'new_item_entity': 'trust'}}, {'action': '_da_list_add', 'arguments': {'list': 'people'}}]), label='Add trust') }
  - html: |
      ${ action_button_html(url_action('broken_action'), label='Broken action') }
  - note: |
      ${ action_button_html(url_action('hidden_action'), label='Hidden action') }
    show if:
      code: 'False'
---
mandatory: True
question: Selection complete
---
event: x.new_item_parameters
generic object: DAList
code: |
  for key, value in action_arguments().items():
    setattr(x, key, value)
---
code: |
  people[i].entity = people.new_item_entity
  del people.new_item_entity
---
question: Trust name
fields:
  - Name: people[i].name
---
question: Trust details
fields:
  - Description: people[i].description
---
code: |
  people[i].complete = bool(people[i].entity and people[i].name and people[i].description)
---
event: broken_action
code: |
  people.broken = True
  raise ValueError('authored action failed')
""")
    cli_started = _run(
        interpreter, root, "--offline", "--interview", "screen_actions.yml", "start"
    )
    cli_added = _run(
        interpreter,
        root,
        "--offline",
        "--interview",
        "screen_actions.yml",
        "action",
        cli_started["result"]["actions"][0]["id"],
    )
    assert cli_added["result"]["question_text"] == "Trust name"
    trace = tmp_path / "actions.trace.jsonl"
    with SimulatorRunner(
        root,
        interview="screen_actions.yml",
        python=interpreter,
        isolate=False,
        offline=True,
        timeout=60,
    ) as runner:
        started = runner.request("start", record=str(trace))
        assert started.ok, started.error
        actions = started.result["actions"]
        assert [a["label"] for a in actions] == ["Add trust", "Broken action"]
        assert actions[0]["payload"]["action"] == "_da_force_ask"
        assert not runner.action("missing").ok
        assert runner.status().result == started.result
        failed = runner.action(actions[1]["id"])
        assert not failed.ok
        assert "authored action failed" in failed.error["message"]
        assert runner.status().result == started.result
        assert runner.evaluate("hasattr(people, 'broken')").result["value"] == "False"
        added = runner.request("action", action_id=actions[0]["id"], record=str(trace))
        assert added.ok, added.error
        assert added.result["question_text"] == "Trust name"
        assert runner.evaluate("people[0].entity").result["value"] == "'trust'"
        assert not runner.action(actions[0]["id"]).ok
        named = runner.request(
            "answer", assignments={"people[0].name": "Family Trust"}, record=str(trace)
        )
        assert named.ok, named.error
        assert named.result["question_text"] == "Trust details"
        described = runner.request(
            "answer",
            assignments={"people[0].description": "Test trust"},
            record=str(trace),
        )
        assert described.ok, described.error
        assert described.result["question_text"] == "Choose a trust"
        choices = described.result["fields"][0]["choices"]
        assert choices[0]["label"] == "Family Trust"
        selected = runner.request(
            "answer",
            assignments={"selected_trust": choices[0]["value"]},
            record=str(trace),
        )
        assert selected.ok, selected.error
        assert selected.result["question_text"] == "Selection complete"
        assert runner.evaluate("selected_trust.entity").result["value"] == "'trust'"
        replay = runner.request("trace-replay", golden=str(trace))
        assert replay.ok, replay.payload
        legacy_trace = tmp_path / "legacy-actions.trace.jsonl"
        legacy_lines = trace.read_text(encoding="utf-8").splitlines()
        legacy_id = "58c6ad05a22b87cb6ea4"
        assert legacy_id != actions[0]["id"]
        start_record = json.loads(legacy_lines[1])
        start_record["screen"]["actions"][0]["id"] = legacy_id
        action_record = json.loads(legacy_lines[2])
        action_record["target"] = legacy_id
        legacy_lines[1] = json.dumps(start_record)
        legacy_lines[2] = json.dumps(action_record)
        legacy_trace.write_text("\n".join(legacy_lines) + "\n", encoding="utf-8")
        legacy_replay = runner.request("trace-replay", golden=str(legacy_trace))
        assert legacy_replay.ok, legacy_replay.payload
        assert legacy_replay.result["clean"] is True
    entries = load_trace(trace).entries
    assert entries[1].intent == "action"
    assert entries[1].target == actions[0]["id"]


def test_table_row_actions_across_families(family_python, real_workspace, monkeypatch):
    """Rendered table buttons and template add links share transactional transport."""
    for key, value in _environment().items():
        monkeypatch.setenv(key, value)

    _assert_family_interpreter(family_python)
    interpreter = family_python.interpreter
    root = real_workspace
    questions = root / "docassemble" / "regression" / "data" / "questions"
    # Very short headers can produce invalid <3-hyphen delimiters in the modern
    # native renderer; use a longer header rather than relaxing payload parity.
    (questions / "row_actions.yml").write_text(
        """---
objects:
  - people: DAList.using(object_type=DAObject, auto_gather=False)
---
code: |
  people.gathered = True
---
mandatory: True
question: Review people
subquestion: |
  ${ people_table }

  ${ people.add_action() }
continue button field: reviewed
---
table: people_table
rows: people
columns:
  - Person name: row_item.name
edit:
  - name
delete buttons: True
---
question: New person
fields:
  - Name: people[i].name
---
code: |
  people[i].complete = people[i].name
"""
    )
    from docassemble_simulator import SimulatorRunner

    started = _run(interpreter, root, "--interview", "row_actions.yml", "start")
    assert started["result"]["row_actions"] == [{"kind": "add", "target": "people"}]
    added = _run(
        interpreter,
        root,
        "--interview",
        "row_actions.yml",
        "row-action",
        "add",
        "people",
    )
    assert added["result"]["question_text"] == "New person"
    answered = _run(
        interpreter,
        root,
        "--interview",
        "row_actions.yml",
        "answer",
        "people[0].name=Ada",
    )
    assert {"kind": "delete", "target": "people", "row": 0} in answered["result"][
        "row_actions"
    ]
    deleted = _run(
        interpreter,
        root,
        "--interview",
        "row_actions.yml",
        "row-action",
        "delete",
        "people",
        "--row",
        "0",
    )
    assert deleted["result"]["row_actions"] == [{"kind": "add", "target": "people"}]

    with SimulatorRunner(
        root,
        interview="row_actions.yml",
        python=interpreter,
        isolate=False,
        offline=True,
        timeout=30,
    ) as runner:
        assert _clean_table_row_payload(
            runner.start().result
        ) == _clean_table_row_payload(started["result"])
        assert _clean_table_row_payload(
            runner.row_action("add", "people").result
        ) == _clean_table_row_payload(added["result"])
        # Native Markdown table-separator widths vary between processes;
        # that pre-existing rendering behavior is outside row-action parity.
        assert _clean_table_row_payload(
            runner.answer({"people[0].name": "Ada"}).result
        ) == _clean_table_row_payload(answered["result"])
        assert _clean_table_row_payload(
            runner.row_action("delete", "people", row=0).result
        ) == _clean_table_row_payload(deleted["result"])
        assert runner.evaluate("len(people.elements)").result["value"] == "0"
        before = runner.status().result
        rejected = runner.row_action("delete", "people", row=0)
        assert not rejected.ok
        assert rejected.error["kind"] == "answer-input"
        assert runner.status().result == before


SUBMISSION_SHOW_IF_FIXTURE = """\
---
mandatory: True
code: |
  chain_screen
  finished
---
id: show-if-chain
question: Same-screen show-if chain
fields:
  - A: a
    datatype: yesnoradio
  - B: b
    datatype: yesnoradio
    show if:
      code: not defined('a') or a
  - C: c
    required: True
    show if:
      code: not defined('a') or (a and b)
continue button field: chain_screen
---
id: chain-finished
event: finished
question: Finished
"""


def test_answer_submission_time_show_if_chain_across_families(
    family_python, tmp_path, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    _assert_family_interpreter(case)
    package = tmp_path / "docassemble" / "screenanswer"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (questions / "main.yml").write_text(SUBMISSION_SHOW_IF_FIXTURE)
    journey = worker_journey(interpreter, tmp_path, family=case.probe)

    started = journey.start()
    assert started["ok"], (label, started)
    assert all(field["visible"] for field in started["result"]["fields"]), label
    rejected = journey.answer("a=True")
    assert rejected["error"]["kind"] == "validation", (label, rejected)
    assert rejected["error"]["details"]["missing_required"] == ["b"], label
    assert journey.status()["result"]["question_name"] == "ID show-if-chain", label

    accepted = journey.answer("a=False")
    assert accepted["ok"], (label, accepted)
    assert accepted["result"]["question_name"] == "ID chain-finished", (label, accepted)
    undefined = journey.evaluate("not defined('b') and not defined('c')")
    assert undefined["ok"] and undefined["result"]["value"] == "True", (
        label,
        undefined,
    )


@pytest.mark.parametrize("datatype", ["ThreePartsDate", "BirthDate"])
def test_custom_datatype_plain_answer_across_families(
    family_python, real_workspace, worker_journey, datatype
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    root = real_workspace
    _assert_family_interpreter(case)
    questions = root / "docassemble" / "regression" / "data" / "questions"
    (questions / "custom-date.yml").write_text(
        "---\nmodules:\n  - docassemble.ALToolbox.ThreePartsDate\n"
        "---\nmandatory: True\ncode: |\n  custom_date\n"
        "---\nid: custom-date\nquestion: Date\nfields:\n"
        f"  - Date: custom_date\n    datatype: {datatype}\n"
        "validation code: |\n"
        "  if custom_date > as_datetime('2025-01-01'):\n"
        "    validation_error('Date must be in the past', field='custom_date')\n"
        "---\nmandatory: True\nquestion: Date accepted\n"
        "subquestion: ${ custom_date.format('yyyy-MM-dd') }\n"
    )
    journey = worker_journey(
        interpreter, root, interview="custom-date.yml", family=case.probe
    )
    started = journey.start()
    assert started["ok"], label
    rejected = journey.answer("custom_date=not-a-date")
    assert not rejected["ok"], label
    assert rejected["error"]["kind"] == "validation", label
    assert "custom_date" in json.dumps(rejected["error"]), label
    assert "validation code crashed" not in json.dumps(rejected["error"]), label
    accepted = journey.answer("custom_date=01/02/2020")
    assert accepted["ok"], label
    assert accepted["result"]["question_text"] == "Date accepted", label
    assert "2020-01-02" in accepted["result"]["subquestion_text"], label


def test_generic_fields_code_address_describes_and_accepts_sub_fields(
    family_python, real_workspace, worker_journey
):
    case = family_python
    label, interpreter = case.label, case.interpreter
    if not _assemblyline_available(interpreter):
        pytest.skip(f"AssemblyLine is not provisioned for {label}")
    _assert_family_interpreter(case)
    root = real_workspace
    questions = root / "docassemble" / "regression" / "data" / "questions"
    (questions / "fields-code-address.yml").write_text(
        "---\nmodules:\n  - docassemble.base.util\n  - docassemble.AssemblyLine.al_general\n"
        "---\nobjects:\n  - home: ALAddress\n"
        "---\nmandatory: True\ncode: |\n"
        "  home.address_label = 'Street address'\n  home.unit_label = 'Unit'\n"
        "  home.city_label = 'City'\n  home.state_label = 'State'\n"
        "  home.zip_label = 'ZIP'\n  home.county_label = 'County'\n"
        "  home.address\n  address_done\n"
        "---\nid: generic address\ngeneric object: ALAddress\n"
        "sets: [x.address, x.unit, x.city, x.state, x.zip, x.county]\n"
        "question: Address\nfields:\n"
        "  - code: x.address_fields(country_code='US', default_state='MA', show_county=True)\n"
        "---\nquestion: Done\nfield: address_done\n"
    )
    journey = worker_journey(
        interpreter, root, interview="fields-code-address.yml", family=case.probe
    )
    started = journey.start()
    assert started["ok"], (label, started)
    screen = started["result"]
    assert screen["dynamic_fields"] is False, (label, screen)
    fields = {f["variable"]: f for f in screen["fields"]}
    assert set(fields) == {
        "home.address",
        "home.unit",
        "home.city",
        "home.state",
        "home.zip",
        "home.county",
    }, (label, fields)
    assert all(f["visible"] is True for f in fields.values()), (label, fields)
    assert {v for v, f in fields.items() if f["required"]} == {
        "home.address",
        "home.city",
        "home.state",
    }, (label, fields)
    assert fields["home.state"]["default"] == "MA", (label, fields)
    assert "MA" in {c.get("value") for c in fields["home.state"]["choices"]}, (
        label,
        fields,
    )
    answered = journey.answer(
        "home.address=123 Main St",
        "home.unit=2",
        "home.city=Boston",
        "home.state=MA",
        "home.zip=02108",
        "home.county=Suffolk",
    )
    assert answered["ok"], (label, answered)
    assert answered["result"]["fields"][0]["variable"] == "address_done", (
        label,
        answered,
    )


def test_browser_constraints_and_authored_validation_across_families(
    family_python, real_workspace, worker_journey
):
    case = family_python
    _assert_family_interpreter(case)
    root = real_workspace
    question = (
        root / "docassemble" / "regression" / "data" / "questions" / "constraints.yml"
    )
    question.write_text(
        "---\nmandatory: True\ncode: |\n  amount\n  label\n---\n"
        "id: constraints\nquestion: Browser constrained\nfields:\n"
        "  - Amount: amount\n    datatype: number\n    min: 2\n    max: 10\n    step: 2\n"
        "  - Label: label\n    minlength: 2\n    maxlength: 4\n"
        "validation code: |\n  if label == 'NO':\n    validation_error('Authored rejection')\n"
        "---\nmandatory: True\nquestion: Done\n"
    )
    journey = worker_journey(
        case.interpreter, root, interview="constraints.yml", family=case.probe
    )

    started = journey.start()
    assert started["ok"], (case.label, started)
    fields = started["result"]["fields"]
    assert fields[0]["constraints"] == {"min": 2, "max": 10, "step": 2}, case.label
    assert fields[1]["constraints"] == {"minlength": 2, "maxlength": 4}, case.label
    for amount, label, constraint in [
        (1, "AB", "min"),
        (11, "AB", "max"),
        (3, "AB", "step"),
        (2, "A", "minlength"),
        (2, "ABCDE", "maxlength"),
    ]:
        for options in ({}, {"no_validate": True}):
            rejected = journey.answer(f"amount={amount}", f"label={label}", **options)
            assert not rejected["ok"], (case.label, rejected)
            assert rejected["error"]["kind"] == "validation", (case.label, rejected)
            variable = "label" if "length" in constraint else "amount"
            assert any(
                variable in error and constraint in error
                for error in rejected["error"]["details"]["errors"]
            ), rejected
    authored = journey.answer("amount=2", "label=NO")
    assert not authored["ok"], (case.label, authored)
    assert authored["error"]["details"]["errors"] == ["Authored rejection"], authored
    assert journey.answer("amount=2", "label=NO", no_validate=True)["ok"]
    for amount, label in [(2, "AB"), (10, "ABCD")]:
        assert journey.start()["ok"]
        assert journey.answer(f"amount={amount}", f"label={label}")["ok"]
    # No authored range/length check: permissive partial submission exposes the
    # interview gap that the browser-shaped path above prevents.
    assert journey.start()["ok"]
    assert journey.answer("amount=11", "label=ABCDE", partial=True)["ok"]


def test_compile_warning_is_attributed_once_across_worker_operations(
    family_python, real_workspace, worker_journey
):
    case = family_python
    _assert_family_interpreter(case)
    root = real_workspace
    source = (
        root
        / "docassemble"
        / "regression"
        / "data"
        / "questions"
        / "compile_warning.yml"
    )
    source.write_text(
        "---\nmandatory: True\ncode: |\n  value\n"
        "---\nid: warning-field\nquestion: Value\nfields:\n  - Value: value\n"
        'validation code: |\n  pattern = "\\q"\n'
    )
    interview = "docassemble.regression:data/questions/compile_warning.yml"
    journey = worker_journey(
        case.interpreter, root, family=case.probe, interview=interview
    )
    first = journey.start()
    second = journey.request("refresh")
    assert first["ok"] and second["ok"], (case.label, first, second)
    diagnostics = first.get("diagnostics", []) + second.get("diagnostics", [])
    warnings = [item for item in diagnostics if item["kind"] == "compile-warning"]
    assert len(warnings) == 1, (case.label, diagnostics)
    details = warnings[0]["details"]
    assert details["interview"] == interview
    assert details["source_file"] == interview
    assert details["line"] > 0
    assert details["question"] == "ID warning-field"
    assert details["compile_filename"].startswith("<validation code")
    journey.close()
    assert "SyntaxWarning" not in journey.stderr_text()
    assert "invalid escape sequence" not in journey.stderr_text()


NESTED_ROW_ACTIONS_FIXTURE = """\
---
modules:
  - docassemble.AssemblyLine.al_general
---
objects:
  - children: ALPeopleList.using(auto_gather=False)
---
mandatory: True
code: |
  initialized_rows
  reviewed
---
code: |
  parent = children.appendObject()
  parent.name.first = "Ada"
  parent.initializeAttribute("grandchildren", ALPeopleList, auto_gather=False)
  parent.grandchildren.gathered = True
  children.gathered = True
  initialized_rows = True
---
question: Review family
subquestion: |
  ${ children_table }

  ${ children[0].grandchildren_table }

  ${ children[0].grandchildren.add_action() }
continue button field: reviewed
---
table: children_table
rows: children
columns:
  - Name: row_item.name.first
edit:
  - name.first
---
generic object: ALIndividual
table: x.grandchildren_table
rows: x.grandchildren
columns:
  - Name: row_item.name.first
edit:
  - name.first
---
question: Edit child
fields:
  - First name: children[i].name.first
---
generic object: ALIndividual
question: Edit grandchild
fields:
  - First name: x.name.first
---
code: |
  children[i].complete = children[i].name.first
---
generic object: ALIndividual
code: |
  x.complete = x.name.first
---
generic object: ALIndividual
code: |
  x.grandchildren.gathered = True
"""


def test_edit_and_nested_row_actions_across_families(
    family_python, real_workspace, monkeypatch
):
    """Native table edit and nested ALPeopleList add/edit use either transport."""
    from docassemble_simulator import SimulatorRunner

    for key, value in _environment().items():
        monkeypatch.setenv(key, value)
    _assert_family_interpreter(family_python)
    interpreter = family_python.interpreter
    root = real_workspace
    questions = root / "docassemble" / "regression" / "data" / "questions"
    (questions / "nested_row_actions.yml").write_text(NESTED_ROW_ACTIONS_FIXTURE)

    def run(*arguments, **options):
        return _run(
            interpreter,
            root,
            "--interview",
            "nested_row_actions.yml",
            *arguments,
            **options,
        )

    started = run("start")["result"]
    assert started["row_actions"] == [
        {"kind": "edit", "target": "children", "row": 0},
        {"kind": "delete", "target": "children", "row": 0},
        {"kind": "add", "target": "children[0].grandchildren"},
    ]
    child_edit = run("row-action", "edit", "children", "--row", "0")["result"]
    assert child_edit["question_text"] == "Edit child"
    assert child_edit["orig_sought"] == "children[0].name.first"

    def screen_facts(screen):
        return {
            key: screen.get(key)
            for key in (
                "kind",
                "question_text",
                "sought",
                "orig_sought",
                "fields",
                "row_actions",
            )
        }

    with SimulatorRunner(
        root,
        interview="nested_row_actions.yml",
        python=interpreter,
        isolate=False,
        offline=True,
        timeout=30,
    ) as runner:
        runner_started = runner.start()
        assert runner_started.ok
        assert runner_started.result["row_actions"] == started["row_actions"]
        runner_edit = runner.row_action("edit", "children", row=0).result
        assert screen_facts(runner_edit) == screen_facts(child_edit)
        pending = runner.evaluate(
            "[(item['action'], item['arguments']) for item in _internal['event_stack']['dasimulator']]"
        ).result["value"]
        rejected_answer = runner.answer({"children[0].name.first": ""})
        assert not rejected_answer.ok
        assert rejected_answer.error["kind"] == "validation"
        assert (
            runner.evaluate(
                "[(item['action'], item['arguments']) for item in _internal['event_stack']['dasimulator']]"
            ).result["value"]
            == pending
        )
        assert runner.status().result == runner_edit
        assert (
            runner.answer({"children[0].name.first": "Grace"}).result["question_text"]
            == "Review family"
        )
        added = runner.row_action("add", "children[0].grandchildren").result
        assert added["question_text"] == "Edit grandchild"
        assert added["orig_sought"] == "children[0].grandchildren[0].name.first"
        reviewed = runner.answer({"children[0].grandchildren[0].name.first": "Lin"})
        assert reviewed.ok
        assert {
            "kind": "edit",
            "target": "children[0].grandchildren",
            "row": 0,
        } in reviewed.result["row_actions"]
        edited = runner.row_action("edit", "children[0].grandchildren", row=0).result
        assert edited["question_text"] == "Edit grandchild"
        assert edited["orig_sought"] == "children[0].grandchildren[0].name.first"
        assert runner.answer({"children[0].grandchildren[0].name.first": "Lee"}).ok
        before = runner.status().result
        rejected_row = runner.row_action("edit", "children[0].grandchildren", row=1)
        assert not rejected_row.ok
        assert rejected_row.error["kind"] == "answer-input"
        assert runner.status().result == before
        assert (
            runner.evaluate("children[0].grandchildren[0].name.first").result["value"]
            == "'Lee'"
        )


USER_INFO_AND_REDIS_SCAN_FIXTURE = """\
---
mandatory: True
code: |
  r = DARedis("r")
  scanned_keys = []
  cursor = 0
  while True:
    cursor, batch = r.scan(cursor=cursor, match="session:*", count=100)
    scanned_keys.extend(batch)
    if cursor == 0:
      break
  empty_hash = r.hgetall("session:missing")
  u = user_info()
  user_profile = {
    "first_name": u.first_name,
    "last_name": u.last_name,
    "name": u.name(),
    "id": u.id,
    "email": u.email,
    "login_method": u.login_method,
    "phone_number": u.phone_number,
    "country": u.country,
    "subdivision_first": u.subdivision_first,
    "subdivision_second": u.subdivision_second,
    "subdivision_third": u.subdivision_third,
    "organization": u.organization,
    "language": u.language,
    "timezone": u.timezone,
    "privileges": list(u.privileges),
  }
  welcome_screen
---
id: welcome screen
question: |
  Welcome, ${ user_info().first_name }.
subquestion: |
  Timezone: ${ user_info().timezone }
continue button field: welcome_screen
"""


def test_user_info_profile_and_daredis_scan_in_real_runtime(
    family_python, real_workspace, monkeypatch
):
    """DARedis.scan/hgetall and every authenticated user_info() field work natively."""
    from docassemble_simulator import SimulatorRunner

    for key, value in _environment().items():
        monkeypatch.setenv(key, value)
    _assert_family_interpreter(family_python)
    interpreter = family_python.interpreter
    root = real_workspace
    config_dir = root / ".config" / "simulator"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "config.toml").write_text(
        'timezone = "America/Chicago"\ncountry = "CA"\nlanguage = "fr"\n',
        encoding="utf-8",
    )
    questions = root / "docassemble" / "regression" / "data" / "questions"
    (questions / "user_info_and_redis.yml").write_text(
        USER_INFO_AND_REDIS_SCAN_FIXTURE, encoding="utf-8"
    )

    with SimulatorRunner(
        root,
        interview="user_info_and_redis.yml",
        python=interpreter,
        isolate=False,
        offline=True,
        timeout=30,
    ) as runner:
        started = runner.start()
        assert started.ok, started.payload
        assert started.result["question_text"] == "Welcome, Agent."
        assert started.result["subquestion_text"] == "Timezone: America/Chicago"
        assert runner.evaluate("scanned_keys").result["value"] == "[]"
        assert runner.evaluate("empty_hash").result["value"] == "{}"
        profile = runner.evaluate("user_profile").result["value"]
        assert "'first_name': 'Agent'" in profile
        assert "'last_name': ''" in profile
        assert "'name': 'Agent'" in profile
        assert "'email': 'agent@localhost'" in profile
        assert "'login_method': 'local'" in profile
        assert "'phone_number': None" in profile
        assert "'country': 'CA'" in profile
        assert "'subdivision_first': None" in profile
        assert "'subdivision_second': None" in profile
        assert "'subdivision_third': None" in profile
        assert "'organization': None" in profile
        assert "'language': 'fr'" in profile
        assert "'timezone': 'America/Chicago'" in profile
        assert "'privileges': ['user']" in profile


def test_unstashed_legacy_restricted_action_is_rejected_with_warning_in_real_runtime(
    family_python, real_workspace, worker_journey
):
    """Hand-crafted un-stashed _da_* URLs are rejected and warned on docassemble 1.10.25+."""
    import base64
    from urllib.parse import urlencode

    case = family_python
    _assert_family_interpreter(case)
    interpreter = case.interpreter
    has_stash_action = subprocess.run(
        [
            str(interpreter),
            "-c",
            "import docassemble.base.functions as f; raise SystemExit(0 if hasattr(f, 'stash_action') else 1)",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if has_stash_action.returncode != 0:
        pytest.skip("docassemble runtime precedes 1.10.25 stash_action enforcement")
    root = real_workspace
    raw_token = (
        base64.b64encode(
            json.dumps(
                {"action": "_da_list_add", "arguments": {"list": "people"}}
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    legacy_href = "/dasimulator/flex_interview?" + urlencode({"action": raw_token})
    questions = root / "docassemble" / "regression" / "data" / "questions"
    (questions / "legacy_action.yml").write_text(
        "---\n"
        "objects:\n"
        "  - people: DAList.using(object_type=DAObject, auto_gather=False)\n"
        "---\n"
        "code: |\n"
        "  people.gathered = True\n"
        "---\n"
        "mandatory: True\n"
        "question: Legacy action link\n"
        "subquestion: |\n"
        f'  <a href="{legacy_href}">Legacy add</a>\n'
        "continue button field: done\n",
        encoding="utf-8",
    )

    journey = worker_journey(
        interpreter, root, interview="legacy_action.yml", family=case.probe
    )
    started = journey.start()
    assert started["ok"], (case.label, started)
    screen = started["result"]
    assert screen["row_actions"] == [], (case.label, screen)
    assert len(screen["actions"]) == 1, (case.label, screen)
    action = screen["actions"][0]
    assert "payload" not in action, (case.label, action)
    assert "docassemble 1.10.25+" in action["unsupported"], (case.label, action)
    assert any(
        item["kind"] == "legacy-action" and item["details"]["action"] == "_da_list_add"
        for item in started.get("diagnostics", [])
    ), (case.label, started)

    rejected = journey.request("action", action_id=action["id"])
    assert not rejected["ok"], (case.label, rejected)
    assert rejected["error"]["kind"] == "answer-input", (case.label, rejected)
    assert "docassemble 1.10.25+" in rejected["error"]["message"], (
        case.label,
        rejected,
    )
