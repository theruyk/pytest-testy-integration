"""testy.step, step matching and steps_results."""

from __future__ import annotations

import pytest

from pytest_testy.context import StepRecord
from pytest_testy.steps import case_steps, match_steps

CASE_STEPS = [
    {"id": 13, "name": "Logout", "sort_order": 3},
    {"id": 11, "name": " Login ", "sort_order": 1},
    {"id": 12, "name": "Pay", "sort_order": 2},
]
STEPS = case_steps({"steps": CASE_STEPS})


def rec(name: str, status: str = "passed", index: int | None = None) -> StepRecord:
    return StepRecord(name, index, status)


def test_case_steps_are_sorted_and_malformed_dropped() -> None:
    assert STEPS == [(11, " Login "), (12, "Pay"), (13, "Logout")]
    assert case_steps({"steps": [{"id": "x"}, None, {"id": True}]}) == []
    assert case_steps({}) == []


def test_matching_by_name_index_and_worst_wins() -> None:
    outcome, problems = match_steps(
        [rec("login"), rec("whatever", "failed", index=2), rec("Nope"), rec("PAY", "passed")],
        STEPS,
    )
    assert outcome == {11: "passed", 12: "failed"} and problems == ["'Nope'"]
    outcome, problems = match_steps([rec("x", index=9)], STEPS)
    assert outcome == {} and "out of 1..3" in problems[0]


def test_same_name_steps_take_consecutive_case_steps() -> None:
    steps = [(1, "Click"), (2, "Click"), (3, "End")]
    outcome, _ = match_steps([rec("click"), rec("Click", "failed")], steps)
    assert outcome == {1: "passed", 2: "failed"}


def test_step_api_validation() -> None:
    from pytest_testy import testy

    with pytest.raises(ValueError), testy.step(" "):
        pass
    with pytest.raises(ValueError), testy.step("a", index=0):
        pass
    with pytest.raises(TypeError), testy.step(1, index=2):  # type: ignore[call-overload]
        pass
    with testy.step("outside a test"):  # no current item: harmless
        pass
