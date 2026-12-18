"""``testy.step``, step matching and ``steps_results`` as TestY stores them."""

from __future__ import annotations

from tests.live.conftest import Live, World

# Cases c5 and c6 have the steps: Login, Open page, Logout.
SRC = """
import pytest
from pytest_testy import testy

@pytest.mark.testy($c5)
def test_flow():
    with testy.step("login"):
        pass
    with pytest.raises(ZeroDivisionError):
        with testy.step("Open PAGE"):
            1 / 0
    with testy.step(3):
        pass

@pytest.mark.testy($c6)
def test_stops_early():
    with testy.step("Login"):
        pass
    with testy.step("Open page"):
        assert 0, "page broke"
    with testy.step("Logout"):
        pass
"""


def step_statuses(stored: object) -> list[tuple[str, str]]:
    return [(s["name"], s["status_text"]) for s in stored["steps_results"]]  # type: ignore[index]


def test_steps_are_in_the_comment_without_the_flag(live: Live, world: World) -> None:
    out = live.run(SRC)
    first = out.one(world.cases["c5"])
    assert first["steps_results"] == []  # nothing structured without --testy-steps
    assert "step login: passed" in first.comment
    assert "step Open PAGE: failed (ZeroDivisionError" in first.comment
    assert "step 3. step 3: passed" in first.comment


def test_steps_results_are_matched_and_unran_steps_omitted(live: Live, world: World) -> None:
    out = live.run(SRC, "--testy-steps")
    c = world.cases
    assert step_statuses(out.one(c["c5"])) == [
        ("Login", "Passed"),
        ("Open page", "Failed"),
        ("Logout", "Passed"),
    ]
    # the second test stopped at the failed step: "Logout" never ran, so it is not reported
    assert step_statuses(out.one(c["c6"])) == [("Login", "Passed"), ("Open page", "Failed")]


def test_unmatched_step_is_a_note_and_a_strict_error(live: Live, world: World) -> None:
    src = """
import pytest
from pytest_testy import testy

@pytest.mark.testy($c5)
def test_flow():
    with testy.step("Login"):
        pass
    with testy.step("Pay"):
        pass
"""
    out = live.run(src, "--testy-steps", "--testy-strict")
    assert out.result.ret == 1
    out.result.stdout.fnmatch_lines([f"*case {world.cases['c5']}: steps not matched*'Pay'*"])
    assert step_statuses(out.one(world.cases["c5"])) == [("Login", "Passed")]


def test_case_without_steps_is_a_note_not_a_failure(live: Live, world: World) -> None:
    src = """
import pytest
from pytest_testy import testy

@pytest.mark.testy($c1)
def test_flow():
    with testy.step("Login"):
        pass
"""
    out = live.run(src, "--testy-steps")
    assert out.result.ret == 0
    assert out.one(world.cases["c1"])["steps_results"] == []
    assert "step Login: passed" in out.one(world.cases["c1"]).comment


def test_xfail_inside_a_step_is_recorded_as_skipped(live: Live, world: World) -> None:
    src = (
        "import pytest\nfrom pytest_testy import testy\n@pytest.mark.testy($c5)\n"
        "def test_a():\n    with testy.step('Login'):\n        pytest.xfail('bug')\n"
    )
    assert "step Login: skipped" in live.run(src).one(world.cases["c5"]).comment


def test_steps_recorded_on_xdist_workers_reach_the_controller(live: Live, world: World) -> None:
    import pytest

    pytest.importorskip("xdist")
    out = live.run(SRC, "--testy-steps", "-n", "2")
    c = world.cases
    assert step_statuses(out.one(c["c6"])) == [("Login", "Passed"), ("Open page", "Failed")]
    assert len(out.one(c["c5"])["steps_results"]) == 3
