"""testy.step, step matching and steps_results."""

from __future__ import annotations

import pytest

from pytest_testy.context import StepRecord
from pytest_testy.steps import case_steps, match_steps
from tests.fake_testy import FakeServer
from tests.helpers import go, posted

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


SRC = """
import pytest
from pytest_testy import testy

@pytest.mark.testy(1156)
def test_flow():
    with testy.step("login"):
        pass
    with pytest.raises(ZeroDivisionError):
        with testy.step("Pay"):
            1 / 0
    with testy.step(3):
        pass

@pytest.mark.testy(1157)
def test_stops_early():
    with testy.step("Login"):
        pass
    with testy.step("Pay"):
        assert 0, "payment broke"
    with testy.step("Logout"):
        pass
"""


@pytest.fixture
def steps_server(server: FakeServer, token_auth: None) -> FakeServer:
    server.state.case_steps = {1156: CASE_STEPS, 1157: CASE_STEPS}
    return server


def test_steps_in_comment_without_the_flag_and_no_extra_requests(
    pytester: pytest.Pytester, steps_server: FakeServer
) -> None:
    go(pytester, SRC)
    rows = posted(steps_server)
    assert all("steps_results" not in r for r in rows.values())
    assert "step login: passed" in rows[6156]["comment"]
    assert "step Pay: failed (ZeroDivisionError" in rows[6156]["comment"]
    assert "step 3. step 3: passed" in rows[6156]["comment"]
    assert not any(p.startswith("/api/v2/cases/") for _, p in steps_server.state.requests)


def test_steps_results_matched_and_unran_steps_omitted(
    pytester: pytest.Pytester, steps_server: FakeServer
) -> None:
    go(pytester, SRC, "--testy-steps")
    rows = posted(steps_server)
    # Passed=2, Failed=1 in the fake server's status ids
    assert rows[6156]["steps_results"] == [
        {"step": 11, "status": 2},
        {"step": 12, "status": 1},
        {"step": 13, "status": 2},
    ]
    assert rows[6157]["steps_results"] == [{"step": 11, "status": 2}, {"step": 12, "status": 1}]
    assert steps_server.state.count("GET", "/api/v2/cases/1156/") == 1


def test_unmatched_step_is_a_note_and_strict_error(
    pytester: pytest.Pytester, steps_server: FakeServer
) -> None:
    steps_server.state.case_steps = {1156: [{"id": 11, "name": "Login", "sort_order": 1}]}
    result = go(pytester, SRC, "--testy-steps", "--testy-strict")
    assert result.ret == 1
    result.stdout.fnmatch_lines(["*case 1156: steps not matched*'Pay'*"])
    assert posted(steps_server)[6156]["steps_results"] == [{"step": 11, "status": 2}]


def test_case_without_endpoint_is_soft(pytester: pytest.Pytester, steps_server: FakeServer) -> None:
    steps_server.state.cases_enabled = False
    result = go(pytester, SRC, "--testy-steps")
    rows = posted(steps_server)
    assert len(rows) == 2 and all("steps_results" not in r for r in rows.values())
    result.stdout.fnmatch_lines(["*cannot read the case*"])


def test_xdist_steps_recorded_on_workers_reach_controller(
    pytester: pytest.Pytester, steps_server: FakeServer
) -> None:
    pytest.importorskip("xdist")
    go(pytester, SRC, "--testy-steps", "-n", "2")
    rows = posted(steps_server)
    assert rows[6157]["steps_results"] == [{"step": 11, "status": 2}, {"step": 12, "status": 1}]
    assert len(rows[6156]["steps_results"]) == 3
