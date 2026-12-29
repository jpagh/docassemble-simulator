"""Submission acceptance through typed execution operations on both runtimes (#67)."""

from __future__ import annotations

import atexit
import json
import queue
import subprocess
import textwrap
import threading
from pathlib import Path

import pytest
from test_real_runtime import (  # noqa: F401 - fixtures registered by import
    RuntimeFamily,
    _environment,
    family_python,
    real_python,
)

pytestmark = pytest.mark.real_runtime

_SCENARIO_DAEMON = """\
import contextlib
import importlib
import io
import json
import sys
import tempfile
import traceback
from pathlib import Path

protocol_out = sys.stdout
startup_out = io.StringIO()
startup_err = io.StringIO()

with contextlib.redirect_stdout(startup_out), contextlib.redirect_stderr(startup_err):
    try:
        from docassemble_simulator._runtime import SimulatorRuntime
        from docassemble_simulator.bootstrap import bootstrap
        from docassemble_simulator.execution import (
            Answer,
            Evaluate,
            InterviewExecution,
            ReplayAutomatic,
            Seek,
            Start,
            Status,
        )
        from docassemble_simulator.preflight import ensure_importable
        from docassemble_simulator.trace import (
            TraceEntry,
            replay_expectation,
            screen_content,
            screen_identity,
        )

        with tempfile.TemporaryDirectory(prefix="dasimulator-acceptance-boot-") as boot_dir:
            bootstrap(config_path=Path(boot_dir) / ".simulator" / "config-effective.yml")

        import docassemble
        from docassemble.base import interview_cache

        ready_payload = {
            "ready": True,
            "stdout": startup_out.getvalue(),
            "stderr": startup_err.getvalue(),
        }
    except BaseException:
        ready_payload = {
            "ready": False,
            "stdout": startup_out.getvalue(),
            "stderr": startup_err.getvalue(),
            "traceback": traceback.format_exc(),
        }

protocol_out.write(json.dumps(ready_payload) + "\\n")
protocol_out.flush()
if not ready_payload["ready"]:
    raise SystemExit(1)


def _clear_acceptance_state():
    interview_cache.cache.clear()
    for name in [
        mod
        for mod in list(sys.modules)
        if mod == "docassemble.acceptance" or mod.startswith("docassemble.acceptance.")
    ]:
        sys.modules.pop(name, None)
    if hasattr(docassemble, "acceptance"):
        delattr(docassemble, "acceptance")
    importlib.invalidate_caches()


for raw_line in sys.stdin:
    if not raw_line.strip():
        continue
    request = json.loads(raw_line)
    if request.get("shutdown"):
        break
    root = Path(request["root"]).resolve()
    scenario = request["scenario"]
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    saved_path = sys.path[:]
    ok = True
    tb = ""
    try:
        _clear_acceptance_state()
        sys.path.insert(0, str(root))
        importlib.invalidate_caches()
        with (
            contextlib.redirect_stdout(out_buf),
            contextlib.redirect_stderr(err_buf),
            SimulatorRuntime().activate(root),
        ):
            execution = InterviewExecution(
                root, "docassemble.acceptance:data/questions/main.yml"
            )

            def value(expression):
                observed = execution.run(Evaluate(expression))
                assert observed.ok, observed
                return observed.result["value"]

            def select_operation(mode, *, answer, seek, replay):
                # One lookup keeps the three parametrized dispatches identical.
                return {"answer": answer, "seek": seek, "replay": replay}[mode]

            def expectation(screen, *, ok=True, error_kind=None, seq=1):
                # Replay facts come from the trace-owned serializer; the entry's
                # operation label is never part of a replay expectation.
                return replay_expectation(
                    TraceEntry(
                        seq=seq,
                        operation="answer",
                        phase=None,
                        submitted={},
                        ok=ok,
                        screen=screen,
                        identity=screen_identity(screen),
                        content=screen_content(screen),
                        error=None if error_kind is None else {"kind": error_kind},
                    )
                )

            namespace = {
                "__name__": "__main__",
                "json": json,
                "sys": sys,
                "Path": Path,
                "SimulatorRuntime": SimulatorRuntime,
                "bootstrap": bootstrap,
                "Answer": Answer,
                "Evaluate": Evaluate,
                "InterviewExecution": InterviewExecution,
                "ReplayAutomatic": ReplayAutomatic,
                "Seek": Seek,
                "Start": Start,
                "Status": Status,
                "ensure_importable": ensure_importable,
                "TraceEntry": TraceEntry,
                "replay_expectation": replay_expectation,
                "screen_content": screen_content,
                "screen_identity": screen_identity,
                "root": root,
                "execution": execution,
                "value": value,
                "select_operation": select_operation,
                "expectation": expectation,
            }
            exec(compile(scenario, "<acceptance-scenario>", "exec"), namespace)
    except BaseException:
        ok = False
        tb = traceback.format_exc()
    finally:
        sys.path[:] = saved_path
        _clear_acceptance_state()

    protocol_out.write(
        json.dumps(
            {
                "ok": ok,
                "stdout": out_buf.getvalue(),
                "stderr": err_buf.getvalue(),
                "traceback": tb,
            }
        )
        + "\\n"
    )
    protocol_out.flush()
"""


_RUNNER_EOF = object()


class _PersistentScenarioRunner:
    """Amortize docassemble bootstrap across acceptance scenarios in one worker."""

    def __init__(self, interpreter: Path):
        self.interpreter = Path(interpreter)
        self._responses: queue.Queue = queue.Queue()
        self._stderr: list[str] = []
        self._stderr_lock = threading.Lock()
        self._closed = False
        self.process = subprocess.Popen(
            [str(self.interpreter), "-c", _SCENARIO_DAEMON],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=_environment(),
        )
        self._stdout_thread = threading.Thread(
            target=self._drain_stdout, name="acceptance-runner-stdout", daemon=True
        )
        self._stderr_thread = threading.Thread(
            target=self._drain_stderr, name="acceptance-runner-stderr", daemon=True
        )
        self._stdout_thread.start()
        self._stderr_thread.start()

        ready = self._read_frame(timeout=120.0)
        if not ready.get("ready"):
            self.close()
            raise RuntimeError(
                "acceptance runner failed to bootstrap:\n"
                + ready.get("stdout", "")
                + ready.get("stderr", "")
                + ready.get("traceback", "")
            )
        startup_err = ready.get("stderr", "")
        if startup_err:
            self.close()
            raise RuntimeError(f"unexpected stderr during bootstrap:\n{startup_err}")

    def _drain_stdout(self) -> None:
        assert self.process.stdout is not None
        try:
            for line in self.process.stdout:
                self._responses.put(line)
        finally:
            self._responses.put(_RUNNER_EOF)

    def _drain_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            with self._stderr_lock:
                self._stderr.append(line)

    def _consume_stderr(self) -> str:
        with self._stderr_lock:
            text = "".join(self._stderr)
            self._stderr.clear()
            return text

    def _read_frame(self, *, timeout: float) -> dict:
        try:
            item = self._responses.get(timeout=timeout)
        except queue.Empty as error:
            self.close()
            raise TimeoutError(
                f"acceptance scenario timed out after {timeout}s\n"
                + self._consume_stderr()
            ) from error
        if item is _RUNNER_EOF:
            self.close()
            raise RuntimeError(
                "acceptance runner exited unexpectedly\n" + self._consume_stderr()
            )
        return json.loads(item)

    def run(self, root: Path, scenario: str, *, timeout: float = 120.0) -> dict:
        if self._closed or self.process.poll() is not None:
            raise RuntimeError("acceptance runner is not running")
        assert self.process.stdin is not None
        self.process.stdin.write(
            json.dumps({"root": str(root), "scenario": scenario}) + "\n"
        )
        self.process.stdin.flush()
        response = self._read_frame(timeout=timeout)
        raw_stderr = self._consume_stderr()
        if raw_stderr:
            response["stderr"] = response.get("stderr", "") + raw_stderr
        return response

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.process.stdin is not None and self.process.poll() is None:
                self.process.stdin.write('{"shutdown": true}\n')
                self.process.stdin.flush()
                self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
        self._stdout_thread.join(timeout=2)
        self._stderr_thread.join(timeout=2)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


_SCENARIO_RUNNERS: dict[str, _PersistentScenarioRunner] = {}


def _close_scenario_runners() -> None:
    for runner in list(_SCENARIO_RUNNERS.values()):
        runner.close()
    _SCENARIO_RUNNERS.clear()


atexit.register(_close_scenario_runners)


def _runner_for(interpreter: Path) -> _PersistentScenarioRunner:
    key = str(Path(interpreter).resolve())
    runner = _SCENARIO_RUNNERS.get(key)
    if runner is None or runner._closed or runner.process.poll() is not None:
        if runner is not None:
            runner.close()
        runner = _PersistentScenarioRunner(interpreter)
        _SCENARIO_RUNNERS[key] = runner
    return runner


#: Shared fixture prefix: an ``entry`` code block plus the ``id: submission``
#: screen that most acceptance scenarios answer first.
SUBMISSION_FIXTURE = """\
---
mandatory: True
code: |
  entry
---
id: submission
"""


def _submission_interview(body: str) -> str:
    """Prefix the shared submission fixture onto a dedented interview body."""
    return SUBMISSION_FIXTURE + textwrap.dedent(body)


def _execute(family: RuntimeFamily, root: Path, interview: str, scenario: str) -> None:
    package = root / "docassemble" / "acceptance"
    questions = package / "data" / "questions"
    questions.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (questions / "main.yml").write_text(textwrap.dedent(interview))
    key = str(Path(family.interpreter).resolve())
    runner = _runner_for(family.interpreter)
    try:
        response = runner.run(root, textwrap.dedent(scenario))
    except (TimeoutError, RuntimeError):
        _SCENARIO_RUNNERS.pop(key, None)
        raise
    assert response["ok"], (
        response.get("stdout", "")
        + response.get("stderr", "")
        + response.get("traceback", "")
    )
    assert response.get("stderr", "") == "", response.get("stderr", "")


@pytest.mark.parametrize("datatype", ["integer", "number", "text", "yesnoradio"])
def test_required_explicit_blank_answer_and_replay_override(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
    datatype,
):
    """Replay carries the same explicit-blank intent as ordinary Answer.

    Observed matrix for the raw submitted value of a visible required field:

    - ``''`` on an integer/number field is rejected by ordinary ``Answer`` as
      an explicit empty required value, and a replay override now rejects it
      too instead of coercing it to ``0``/``0.0`` before the required gate.
    - The literal ``None`` (submitted as ``'None'``) rejects in both modes.
    - Empty text and empty yesnoradio reject in both modes.
    - An explicit ``'0'``/``'0.0'`` is accepted in both modes.

    The aligned behavior resolves the #67 "possible acceptance defect": a
    replay can no longer commit a required numeric field a browser could not
    submit.
    """
    _execute(
        family_python,
        tmp_path,
        _submission_interview(f"""
        question: Required input
        fields:
          - Entry: entry
            datatype: {datatype}
        validation code: |
          validation_ran = True
        ---
        mandatory: True
        question: Accepted
        """),
        f"""
        numeric = {datatype in ("integer", "number")!r}
        for raw in ('', 'None'):
            # A raw empty submission is explicit-blank intent in both modes,
            # so a required numeric field no longer coerces to zero; literal
            # None stays None.
            started = execution.run(Start())
            assert started.ok, started
            before = execution.run(Status()).result
            rejected = execution.run(Answer((('entry', raw),)))
            assert not rejected.ok and rejected.error.kind == 'validation', rejected
            assert rejected.error.details['missing_required'] == ['entry'], rejected
            assert 'is empty' in rejected.error.details['errors'][0], rejected
            assert execution.run(Status()).result == before
            assert value("('entry' in globals(), 'validation_ran' in globals())") == '(False, False)'

            replay = execution.run(ReplayAutomatic(
                'entry', submissions=((('entry', raw),),), activate=True,
                expectations=(expectation(started.result, ok=False, error_kind='validation'),),
            ))
            assert replay.ok, replay
            assert 'replay_divergence' not in replay.result, replay
            assert replay.result['auto_trace'][0]['ok'] is False, replay
            assert replay.result['auto_stop']['reason'] == 'required fields missing', replay
            assert replay.result['auto_stop']['submitted'] is False, replay
            assert replay.result['auto_stop']['missing_required'] == ['entry'], replay
            assert value("('entry' in globals(), 'validation_ran' in globals())") == '(False, False)'

        if numeric:
            # The explicit zero a browser could post still passes the gate.
            explicit = {("0" if datatype == "integer" else "0.0")!r}
            started = execution.run(Start())
            assert started.ok, started
            accepted = execution.run(Answer((('entry', explicit),)))
            assert accepted.ok, accepted
            assert value('entry') == {("0" if datatype == "integer" else "0.0")!r}
            assert value("'validation_ran' in globals()") == 'True'

            started = execution.run(Start())
            assert started.ok, started
            replay = execution.run(ReplayAutomatic(
                'entry', submissions=((('entry', explicit),),), activate=True,
                expectations=(expectation(started.result),),
            ))
            assert replay.ok, replay
            assert 'replay_divergence' not in replay.result, replay
            assert replay.result['auto_trace'][0]['ok'] is True, replay
            assert value('entry') == {("0" if datatype == "integer" else "0.0")!r}
            assert value("'validation_ran' in globals()") == 'True'
            assert execution.run(Status()).result['question_text'] == 'Accepted'
        """,
    )


@pytest.mark.parametrize("mode", ["answer", "seek", "replay"])
def test_submission_settles_defaults_and_visibility_before_validation(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
    mode,
):
    _execute(
        family_python,
        tmp_path,
        _submission_interview("""
        question: Settling defaults
        fields:
          - Earlier default: removed_default
            default: remove me
            maxlength: 2
            show if:
              code: globals().get('show_old', True)
          - Hide earlier default: show_old
            datatype: yesno
            default: False
          - Reveal later default: show_more
            datatype: yesno
            default: True
          - Entry: entry
            default: prefilled
            show if: show_more
          - Optional: optional
            required: False
          - Hidden required: hidden_required
            show if: show_old
        validation code: |
          validated_values = (entry, optional, defined('removed_default'), defined('hidden_required'))
        ---
        mandatory: True
        question: Accepted
        """),
        f"""
        mode = {mode!r}
        for assignments in ((), (('entry', 'explicit'), ('show_more', 'False'))):
            if mode == 'seek' and assignments:
                continue  # Seek has no assignment override mode.
            started = execution.run(Start())
            assert started.ok, started
            accepted = execution.run(select_operation(
                mode,
                answer=Answer(assignments, defaults=True),
                seek=Seek('entry', auto=True, activate=True),
                replay=ReplayAutomatic('entry', submissions=(assignments,), activate=True,
                    expectations=(expectation(started.result),)),
            ))
            assert accepted.ok, accepted
            assert 'replay_divergence' not in accepted.result, accepted
            assert execution.run(Status()).result['question_text'] == 'Accepted'
            expected_entry = 'explicit' if assignments else 'prefilled'
            assert value('validated_values') == repr((expected_entry, '', False, False))
            # An explicit value survives even when its controller hides it.
            assert value('entry') == repr(expected_entry)
            assert value("(show_old, show_more)") == repr((False, not bool(assignments)))
        """,
    )


@pytest.mark.parametrize("mode", ["answer", "seek", "replay"])
def test_submission_rejects_unstable_default_visibility_without_saving(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
    mode,
):
    _execute(
        family_python,
        tmp_path,
        _submission_interview("""
        question: Unstable default
        fields:
          - Entry: entry
            datatype: yesno
            default: False
            show if:
              code: globals().get('entry', True)
        validation code: |
          validation_ran = True
        """),
        f"""
        started = execution.run(Start())
        assert started.ok, started
        before = execution.run(Status()).result
        rejected = execution.run(select_operation(
            {mode!r},
            answer=Answer((), defaults=True),
            seek=Seek('entry', auto=True, activate=True),
            replay=ReplayAutomatic('entry', submissions=((),), activate=True,
                expectations=(expectation(started.result),)),
        ))
        assert not rejected.ok and rejected.error.kind == 'validation', rejected
        assert rejected.error.message == 'rendered defaults have unstable visibility', rejected
        assert execution.run(Status()).result == before
        assert value("('entry' in globals(), 'validation_ran' in globals())") == '(False, False)'
        """,
    )


def test_early_input_rejection_uses_assignments_and_defaults_but_not_blanks_or_validation(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
):
    _execute(
        family_python,
        tmp_path,
        _submission_interview(f"""
        question: Early guidance
        fields:
          - Entry: entry
          - Filing date: filing_date
            datatype: date
            default: '2026-01-15'
          - Optional date: optional_date
            datatype: date
            required: False
          - Optional controller: gate
            datatype: yesno
            required: False
          - Dependent: dependent
            show if:
              code: globals().get('gate', True)
          - Hidden by assignment: hidden_required
            show if:
              code: globals().get('entry') != 'Ada'
        validation code: |
          with open({str(tmp_path / "authored-validation")!r}, 'w') as marker:
            marker.write('ran')
          validation_error('Authored rejection')
        """),
        """
        started = execution.run(Start())
        assert started.ok, started
        before = execution.run(Status()).result
        assignments = (('entry', 'Ada'), ('enrty', 'typo'), ('optional_date', 'bad-date'))
        rejected = execution.run(Answer(assignments))
        assert not rejected.ok and rejected.error.kind == 'answer-input', rejected
        details = rejected.error.details
        assert [item['disposition'] for item in details['assignments']] == [
            'applied', 'unknown field', 'parse error',
        ], details
        # A synthesized gate=False would incorrectly hide this missing field.
        assert details['missing_required'] == ['dependent'], details
        assert details['closest_matches'] == {'enrty': 'entry'}, details
        assert 'filing_date' in details['active_fields'], details
        assert not (root / 'authored-validation').exists()
        assert execution.run(Status()).result == before
        assert value("any(name in globals() for name in ('entry', 'filing_date', 'gate', 'optional_date'))") == 'False'

        # Replay reports dispositions but intentionally has no ordinary-answer
        # missing-required guidance on assignment rejection.
        replay = execution.run(ReplayAutomatic(
            'entry', submissions=(assignments,), activate=True,
            expectations=(expectation(started.result, ok=False, error_kind='answer-input'),),
        ))
        assert replay.ok and 'replay_divergence' not in replay.result, replay
        stop = replay.result['auto_stop']
        assert stop['reason'] == 'answer failed' and stop['submitted'] is False, stop
        assert [item['disposition'] for item in stop['assignments']] == [
            'applied', 'unknown field', 'parse error',
        ], stop
        assert 'missing_required' not in stop
        assert not (root / 'authored-validation').exists()
        assert value("any(name in globals() for name in ('entry', 'filing_date', 'gate', 'optional_date'))") == 'False'
        assert execution.run(Status()).result['question_name'] == 'ID submission'
        """,
    )


@pytest.mark.parametrize("mode", ["answer", "seek", "replay"])
@pytest.mark.parametrize("gate", ["required", "constraint", "authored", "accepted"])
def test_submission_checks_required_then_constraints_then_authored_validation(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
    mode,
    gate,
):
    entry_default = "" if gate == "required" else f"    default: {gate}\n"
    amount_default = 1 if gate in {"required", "constraint"} else 2
    interview = _submission_interview(
        "question: Ordered gates\nfields:\n"
        "  - Entry: entry\n"
        + entry_default
        + "  - Amount: amount\n    datatype: integer\n    min: 2\n"
        f"    default: {amount_default}\n"
        "  - Optional: optional\n    required: False\n"
        "validation code: |\n"
        f"  with open({str(tmp_path / 'authored-validation')!r}, 'w') as marker:\n"
        "    marker.write('ran')\n"
        "  validation_observed = (entry, amount, optional)\n"
        "  if entry != 'accepted':\n"
        "    validation_error('Authored rejection')\n"
        "---\nmandatory: True\nquestion: Accepted\n"
    )
    _execute(
        family_python,
        tmp_path,
        interview,
        f"""
        mode, gate = {mode!r}, {gate!r}
        started = execution.run(Start())
        assert started.ok, started
        before = execution.run(Status()).result
        outcome = execution.run(select_operation(
            mode,
            answer=Answer((), defaults=True),
            seek=Seek('entry', auto=True, activate=True),
            replay=ReplayAutomatic('entry', submissions=((),), activate=True,
                expectations=(expectation(started.result, ok=gate == 'accepted',
                    error_kind=None if gate == 'accepted' else 'validation'),)),
        ))
        assert (root / 'authored-validation').exists() is (gate in ('authored', 'accepted'))
        if gate == 'accepted':
            assert outcome.ok, outcome
            assert 'replay_divergence' not in outcome.result, outcome
            assert value('validation_observed') == "('accepted', 2, '')"
            assert execution.run(Status()).result['question_text'] == 'Accepted'
        else:
            if mode == 'answer':
                assert not outcome.ok and outcome.error.kind == 'validation', outcome
                details = outcome.error.details
                assert execution.run(Status()).result == before
            else:
                assert outcome.ok and 'replay_divergence' not in outcome.result, outcome
                assert outcome.result['auto_submitted'] == [], outcome
                details = outcome.result['auto_stop']
                assert details['submitted'] is False, details
                assert details['reason'] == (
                    'required fields missing' if gate == 'required' else 'validation failed'
                ), details
            expected_errors = {{
                'required': ["required field 'entry' is undefined (required while visible at submission)"],
                'constraint': ["field 'amount' violates min constraint (2)"],
                'authored': ['Authored rejection'],
            }}
            assert details['errors'] == expected_errors[gate], details
            assert value("any(name in globals() for name in ('entry', 'amount', 'optional', 'validation_observed'))") == 'False'
            assert execution.run(Status()).result['question_name'] == 'ID submission'
        """,
    )


def test_answer_partial_strict_and_no_validate_keep_distinct_acceptance_rules(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
):
    _execute(
        family_python,
        tmp_path,
        _submission_interview("""
        question: Mode differences
        fields:
          - Entry: entry
          - Amount: amount
            datatype: integer
            default: 2
            min: 2
            required: False
          - Optional: optional
            required: False
        validation code: |
          validation_ran = True
          if defined('entry') and entry == 'bad':
            validation_error('Authored rejection')
        ---
        mandatory: True
        question: Accepted
        """),
        """
        assert execution.run(Start()).ok
        before = execution.run(Status()).result
        strict = execution.run(Answer((('amount', '1'),), partial=True, strict=True))
        assert not strict.ok and strict.error.kind == 'validation', strict
        assert strict.error.details['errors'] == [
            "required field 'entry' is undefined (required while visible at submission)"
        ], strict
        assert strict.error.details['warnings'] == [], strict
        assert execution.run(Status()).result == before
        assert value("('amount' in globals(), 'validation_ran' in globals())") == '(False, False)'

        partial = execution.run(Answer((('amount', '1'),), partial=True))
        assert partial.ok, partial
        assert partial.result['warnings'] == strict.error.details['errors'], partial
        assert value("(amount, 'optional' in globals(), validation_ran)") == '(1, False, True)'
        assert execution.run(Status()).result['question_name'] == 'ID submission'

        assert execution.run(Start()).ok
        partial_unvalidated = execution.run(Answer(
            (('amount', '1'),), partial=True, strict=True, validate=False,
        ))
        assert partial_unvalidated.ok and 'warnings' not in partial_unvalidated.result, partial_unvalidated
        assert value("(amount, 'optional' in globals(), 'validation_ran' in globals())") == '(1, False, False)'

        assert execution.run(Start()).ok
        missing = execution.run(Answer((), defaults=True, validate=False))
        assert not missing.ok and missing.error.details['missing_required'] == ['entry'], missing
        constrained = execution.run(Answer((('entry', 'bad'), ('amount', '1')), validate=False))
        assert not constrained.ok and constrained.error.details['errors'] == [
            "field 'amount' violates min constraint (2)"
        ], constrained
        authored = execution.run(Answer((('entry', 'bad'),)))
        assert not authored.ok and authored.error.details['errors'] == ['Authored rejection'], authored
        accepted = execution.run(Answer((('entry', 'bad'),), validate=False))
        assert accepted.ok, accepted
        assert value("(entry, amount, optional, 'validation_ran' in globals())") == "('bad', 2, '', False)"
        """,
    )


@pytest.mark.parametrize("datatype", ["object_checkboxes", "object_multiselect"])
def test_replay_object_group_updates_only_rendered_choices(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
    datatype,
):
    _execute(
        family_python,
        tmp_path,
        f"""
        ---
        objects:
          - alice: DAObject
          - bob: DAObject
          - carol: DAObject
        ---
        mandatory: True
        code: |
          if not defined('initialized'):
            alice.name = 'Alice'
            bob.name = 'Bob'
            carol.name = 'Carol'
            shortlist = DAList('shortlist', auto_gather=False)
            shortlist.append(bob)
            shortlist.append(carol)
            initialized = True
          entry
        ---
        id: submission
        question: Shortlist
        fields:
          - Entry: entry
            default: done
          - Shortlist: shortlist
            datatype: {datatype}
            choices: |
              [alice, carol]
        ---
        mandatory: True
        question: Accepted
        """,
        """
        started = execution.run(Start())
        assert started.ok, started
        assert value('[person.name for person in shortlist.elements]') == "['Bob', 'Carol']"
        choices = started.result['fields'][1]['choices']
        alice_choice = next(choice['value'] for choice in choices if choice['label'] == 'Alice')
        assignments = (('shortlist', json.dumps([alice_choice])),)
        accepted = execution.run(ReplayAutomatic(
            'entry', submissions=(assignments,), activate=True,
            expectations=(expectation(started.result),),
        ))
        assert accepted.ok and 'replay_divergence' not in accepted.result, accepted
        members = value('[person.name for person in shortlist.elements]')
        assert members == "['Bob', 'Alice']", (members, choices, accepted)
        assert value('shortlist.gathered') == 'True'
        assert execution.run(Status()).result['question_text'] == 'Accepted'

        # Unknown object choices reject the entire attempted selection/default.
        started = execution.run(Start())
        rejected = execution.run(ReplayAutomatic(
            'entry', submissions=((('shortlist', '["not-a-choice"]'),),), activate=True,
            expectations=(expectation(started.result, ok=False, error_kind='answer-input'),),
        ))
        assert rejected.ok and 'replay_divergence' not in rejected.result, rejected
        stop = rejected.result['auto_stop']
        assert stop['reason'] == 'answer failed', stop
        assert 'unknown object choice' in stop['errors'][0], stop
        assert value('[person.name for person in shortlist.elements]') == "['Bob', 'Carol']"
        assert value("'entry' in globals()") == 'False'
        """,
    )


@pytest.mark.parametrize("datatype", ["object_checkboxes", "object_multiselect"])
def test_automatic_submission_gathers_required_object_groups_without_choices(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
    datatype,
):
    _execute(
        family_python,
        tmp_path,
        _submission_interview(f"""
        question: No choices
        fields:
          - Entry: entry
            default: done
          - Shortlist: shortlist
            datatype: {datatype}
            choices: |
              []
        ---
        mandatory: True
        question: Accepted
        """),
        """
        for mode in ('seek', 'replay'):
            started = execution.run(Start())
            assert started.ok, started
            operation = (
                Seek('entry', auto=True, activate=True) if mode == 'seek' else
                ReplayAutomatic('entry', submissions=((),), activate=True,
                    expectations=(expectation(started.result),))
            )
            accepted = execution.run(operation)
            assert accepted.ok and 'replay_divergence' not in accepted.result, accepted
            assert value('(len(shortlist.elements), shortlist.gathered)') == '(0, True)'
            assert execution.run(Status()).result['question_text'] == 'Accepted'
        """,
    )


@pytest.mark.parametrize("mode", ["seek", "replay"])
@pytest.mark.parametrize("fresh", [False, True])
def test_seek_and_replay_working_state_and_activation(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
    mode,
    fresh,
):
    _execute(
        family_python,
        tmp_path,
        """
        ---
        initial: True
        code: |
          if 'origin' not in globals():
            origin = 'fresh'
        ---
        mandatory: True
        question: Saved screen
        fields:
          - Value: saved_value
        ---
        question: Target ${ origin }
        fields:
          - Value: target
        """,
        f"""
        from docassemble_simulator.execution import Execute

        operation_type = Seek if {mode!r} == 'seek' else ReplayAutomatic
        for activate in (False, True):
            missing = execution.run(operation_type('target', activate=activate))
            assert not missing.ok and missing.error.kind == 'state', missing
            assert missing.error.message == 'no saved session; run `start` first'
            assert not execution.scope.session.exists()

        for activate in (False, True):
            # A fresh operation works without an existing Saved session.
            initialized = execution.run(operation_type('target', fresh=True))
            assert initialized.ok, initialized
            assert initialized.result['question_text'] == 'Target fresh', initialized
            assert not execution.scope.session.exists()

            assert execution.run(Start()).ok
            assert execution.run(Execute("origin = 'loaded'", assemble=False)).ok
            before = execution.scope.session.read_bytes()
            outcome = execution.run(operation_type(
                'target', fresh={fresh!r}, activate=activate,
            ))
            assert outcome.ok, outcome
            assert outcome.result['question_text'] == {"Target fresh" if fresh else "Target loaded"!r}, outcome
            if activate:
                assert execution.scope.session.read_bytes() != before
                assert execution.run(Status()).result == outcome.result
                assert value('origin') == {repr("fresh" if fresh else "loaded")!r}
            else:
                assert execution.scope.session.read_bytes() == before
                assert value('origin') == "'loaded'"
            execution.reset()
        """,
    )


def test_replay_commits_all_accepted_steps_only_when_activated(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
):
    _execute(
        family_python,
        tmp_path,
        """
        ---
        id: saved
        mandatory: True
        question: Saved screen
        fields:
          - Value: saved_value
        ---
        id: first
        mandatory: True
        question: First automatic screen
        fields:
          - Value: first_value
            default: first
        ---
        id: second
        mandatory: True
        question: Second automatic screen
        fields:
          - Value: second_value
            default: second
        ---
        mandatory: True
        code: |
          target_value = first_value + second_value
        ---
        mandatory: True
        question: Done
        """,
        """
        assert execution.run(Start()).ok
        before = execution.run(Status()).result
        recorded = execution.run(Seek('target_value', auto=True))
        assert recorded.ok, recorded
        steps = recorded.result['auto_trace']
        assert [step['screen']['question_name'] for step in steps] == ['ID first', 'ID second'], recorded
        assert all(step['ok'] for step in steps), recorded
        expectations = tuple(expectation(step['screen'], seq=index + 1) for index, step in enumerate(steps))
        trailing = expectation(recorded.result, seq=3)
        assert execution.run(Status()).result == before
        assert value("any(name in globals() for name in ('first_value', 'second_value', 'target_value'))") == 'False'

        for activate in (False, True):
            # The first default is accepted before the second override rejects.
            # Even an activated walk cannot save that accepted prefix when its
            # expected acceptance changes to a required-field rejection.
            rejected = execution.run(ReplayAutomatic(
                'target_value', submissions=((), (('second_value', ''),)),
                activate=activate, expectations=expectations, trailing=trailing,
            ))
            assert rejected.ok, rejected
            divergence = rejected.result['replay_divergence']
            assert (divergence['phase'], divergence['seq']) == ('after-submission', 2), rejected
            assert divergence['observation']['error']['kind'] == 'validation', rejected
            assert [step['ok'] for step in rejected.result['auto_trace']] == [True, False], rejected
            assert execution.run(Status()).result == before
            assert value("any(name in globals() for name in ('first_value', 'second_value', 'target_value'))") == 'False'

        for activate in (False, True):
            accepted = execution.run(ReplayAutomatic(
                'target_value', submissions=((), ()), activate=activate,
                expectations=expectations, trailing=trailing,
            ))
            assert accepted.ok and 'replay_divergence' not in accepted.result, accepted
            assert [step['ok'] for step in accepted.result['auto_trace']] == [True, True], accepted
            if activate:
                assert execution.run(Status()).result == accepted.result
                assert value('(first_value, second_value, target_value)') == "('first', 'second', 'firstsecond')"
            else:
                assert execution.run(Status()).result == before
                assert value("any(name in globals() for name in ('first_value', 'second_value', 'target_value'))") == 'False'
        """,
    )


def test_rejected_answer_preserves_accepted_saved_session(
    family_python,  # noqa: F811 - fixture registered by import
    tmp_path,
):
    """An accepted screen survives a rejected answer on the following screen."""
    _execute(
        family_python,
        tmp_path,
        _submission_interview("""
        question: First screen
        fields:
          - Entry: entry
            default: first
        ---
        mandatory: True
        question: Second screen
        fields:
          - Required: second_value
        ---
        mandatory: True
        question: Done
        """),
        """
        assert execution.run(Start()).ok
        accepted = execution.run(Answer((), defaults=True))
        assert accepted.ok, accepted
        before = execution.run(Status()).result
        assert before['question_text'] == 'Second screen', before
        assert value('entry') == "'first'"

        rejected = execution.run(Answer((('second_value', ''),)))
        assert not rejected.ok and rejected.error.kind == 'validation', rejected
        assert rejected.error.details['missing_required'] == ['second_value'], rejected
        assert execution.run(Status()).result == before
        assert value('entry') == "'first'"
        assert value("'second_value' in globals()") == 'False'
        """,
    )
