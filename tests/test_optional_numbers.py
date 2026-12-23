"""Browser blanks and entered zeros through real screen submissions."""

import pytest
from test_submission_acceptance import (  # noqa: F401 - fixtures registered by import
    _execute,
    _submission_interview,
    family_python,
    real_python,
)

pytestmark = pytest.mark.real_runtime


@pytest.mark.parametrize("condition", ["js show if", "js enable if"])
def test_newly_required_number_rejects_quoted_blank(
    family_python,  # noqa: F811
    tmp_path,
    condition,
):
    _execute(
        family_python,
        tmp_path,
        _submission_interview(f"""
        question: Conditional number
        fields:
          - Include: entry
            datatype: yesno
          - Amount: amount
            datatype: integer
            {condition}: val('entry')
        ---
        mandatory: True
        question: Accepted
        """),
        """
        started = execution.run(Start())
        assert started.ok and not started.result['fields'][1]['required'], started
        rejected = execution.run(Answer((('entry', 'True'), ('amount', '""'))))
        assert not rejected.ok and rejected.error.kind == 'validation', rejected
        assert rejected.error.details['missing_required'] == ['amount'], rejected
        assert execution.run(Status()).result == started.result
        accepted = execution.run(Answer((('entry', 'True'), ('amount', '0'))))
        assert accepted.ok, accepted
        assert value('amount') == '0'
        """,
    )


def test_optional_numeric_blanks_skip_rendered_constraints(
    family_python,  # noqa: F811
    tmp_path,
):
    _execute(
        family_python,
        tmp_path,
        _submission_interview("""
        question: Optional amounts
        fields:
          - Ready: entry
            datatype: yesno
          - Count: count
            datatype: integer
            required: False
            minlength: 2
          - Number: amount
            datatype: number
            required: False
            max: -1
          - Ratio: ratio
            datatype: float
            required: False
            max: -1
          - Price: price
            datatype: currency
            required: False
            max: -1
          - Level: level
            datatype: range
            required: False
            min: 1
            max: 10
        validation code: |
          submitted = (count, amount, ratio, price, level)
        ---
        mandatory: True
        question: Accepted
        """),
        """
        for inputs in (('null',), ('None',), ('',), ('0', ''), ()):
            started = execution.run(Start())
            assert started.ok, started
            assignments = tuple((name, raw) for raw in inputs
                                for name in ('count', 'amount', 'ratio', 'price', 'level'))
            accepted = execution.run(Answer((('entry', 'True'), *assignments)))
            assert accepted.ok, (inputs, accepted)
            assert value('submitted') == '(0, 0.0, 0.0, 0.0, 0.0)'
        """,
    )


def test_prefilled_or_entered_zero_still_checked(
    family_python,  # noqa: F811
    tmp_path,
):
    _execute(
        family_python,
        tmp_path,
        _submission_interview("""
        question: Prefilled zero
        fields:
          - Ready: entry
            datatype: yesno
          - Count: count
            datatype: integer
            required: False
            default: 0
            max: -1
        ---
        mandatory: True
        question: Accepted
        """),
        """
        started = execution.run(Start())
        assert started.ok, started
        for inputs in ((), ('0',), ('null', '0')):
            assignments = tuple(('count', raw) for raw in inputs)
            rejected = execution.run(Answer((('entry', 'True'), *assignments)))
            assert not rejected.ok and rejected.error.kind == 'validation', rejected
            assert rejected.error.details['errors'] == ["field 'count' violates max constraint (-1)"]
        accepted = execution.run(Answer((('entry', 'True'), ('count', 'null'))))
        assert accepted.ok, accepted
        assert value('count') == '0'
        """,
    )


def test_optional_text_like_inputs_clear_prefilled_defaults(
    family_python,  # noqa: F811
    tmp_path,
):
    _execute(
        family_python,
        tmp_path,
        _submission_interview("""
        question: Optional text-like fields
        fields:
          - Ready: entry
            datatype: yesno
          - Notes: notes
            datatype: area
            required: False
            default: Keep me
          - Email: email
            datatype: email
            required: False
            default: user@example.com
          - Phone: phone
            datatype: phone
            required: False
            default: 555-1234
          - Optional date: optional_date
            datatype: date
            required: False
            default: '2026-01-15'
        validation code: |
          submitted = (notes, email, phone, optional_date)
        ---
        mandatory: True
        question: Accepted
        """),
        """
        for token in ('', 'null', 'None', '""'):
            started = execution.run(Start())
            assert started.ok, started
            assignments = (
                ('entry', 'True'),
                ('notes', token),
                ('email', token),
                ('phone', token),
                ('optional_date', token),
            )
            accepted = execution.run(Answer(assignments))
            assert accepted.ok, (token, accepted)
            assert value('submitted') == "('', '', '', '')", token
        """,
    )
