"""``--testy-only-plan``, ``--testy-rerun-failed`` and ``--testy-include-child-plans``."""

from __future__ import annotations

import pytest

from tests.live.conftest import Live, Plan, World


def ran(result: pytest.RunResult) -> set[str]:
    return {line.split("::")[-1].split()[0] for line in result.outlines if "PASSED" in line}


def source(cases: list[int]) -> str:
    """One test per case (test_a, test_b, ...), plus an unlinked one."""
    lines = ["import pytest"]
    for letter, case in zip("abcdefgh", cases, strict=False):
        lines.append(f"@pytest.mark.testy({case})\ndef test_{letter}(): pass")
    lines.append("def test_unlinked(): pass")
    return "\n".join(lines) + "\n"


def set_history(world: World, plan: Plan, *statuses: str) -> None:
    """Give the plan's tests a last status by posting results through the API."""
    for case, status in zip(plan.cases, statuses, strict=False):
        world.api.post_result(world.project, plan.test_of(case), world.status_id(status))


def test_only_plan_deselects_unplanned_and_unlinked(live: Live, world: World) -> None:
    c = world.cases
    out = live.run(source([c["c1"], c["c2"], c["out"]]), "--testy-only-plan", "-v")
    assert ran(out.result) == {"test_a", "test_b"}
    out.result.assert_outcomes(passed=2, deselected=2)
    assert set(out.statuses()) == {c["c1"], c["c2"]}
    out.result.stdout.fnmatch_lines(["*deselected by --testy-only-plan*: 2*"])


def test_default_runs_everything(live: Live, world: World) -> None:
    c = world.cases
    out = live.run(source([c["c1"], c["out"]]))
    out.result.assert_outcomes(passed=3)
    assert set(out.statuses()) == {c["c1"]}


def test_rerun_failed_uses_last_status_from_rows(live: Live, world: World) -> None:
    plan = world.fresh_plan(3)
    set_history(world, plan, "Passed", "Failed", "Broken")
    out = live.run(source(plan.cases), "--testy-rerun-failed", "-v", plan=plan.plan)
    assert ran(out.result) == {"test_b", "test_c"}
    assert set(out.statuses()) == set(plan.cases[1:])


def test_custom_failed_statuses_and_missing_names(live: Live, world: World) -> None:
    plan = world.fresh_plan(3)
    set_history(world, plan, "Passed", "Failed", "Skipped")
    args = ("--testy-rerun-failed", "--testy-failed-statuses=Skipped,Nope", "-v")
    out = live.run(source(plan.cases), *args, plan=plan.plan)
    assert ran(out.result) == {"test_c"}
    out.result.stdout.fnmatch_lines(["*status(es) not found*Nope*"])


def test_rerun_failed_with_nothing_failed_explains_exit_5(live: Live, world: World) -> None:
    plan = world.fresh_plan(3)
    set_history(world, plan, "Passed", "Passed", "Passed")
    out = live.run(source(plan.cases), "--testy-rerun-failed", plan=plan.plan)
    assert out.result.ret == 5
    out.result.stdout.fnmatch_lines(["*no failed cases in plan; 4 tests deselected*code 5*"])


def test_cases_never_run_have_no_last_status_and_are_not_rerun(live: Live, world: World) -> None:
    plan = world.fresh_plan(2)
    set_history(world, plan, "Failed")  # only the first case has a history
    out = live.run(source(plan.cases), "--testy-rerun-failed", "-v", plan=plan.plan)
    assert ran(out.result) == {"test_a"}


def test_both_flags_combine(live: Live, world: World) -> None:
    plan = world.fresh_plan(2)
    set_history(world, plan, "Failed", "Passed")
    outside = world.cases["out"]
    out = live.run(
        source([*plan.cases, outside]),
        "--testy-rerun-failed",
        "--testy-only-plan",
        "-v",
        plan=plan.plan,
    )
    assert ran(out.result) == {"test_a"}


def test_wrong_token_runs_everything_with_a_note_and_strict_errors(
    live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = world.cases
    live.configure("token")
    monkeypatch.setenv("TESTY_TOKEN", "wrong-token-1234")
    live.pytester.makepyfile(test_sample=source([c["c1"], c["c2"]]))
    args = ("--testy", f"--testy-plan={world.plan}", "--testy-only-plan")
    result = live.pytester.runpytest(*args)
    result.assert_outcomes(passed=3)
    result.stdout.fnmatch_lines(["*--testy-only-plan: the plan is not available; running all*"])
    strict = live.pytester.runpytest(*args, "--testy-strict")
    assert strict.ret == 4 and "running all tests" not in strict.stderr.str()


def test_dry_run_cannot_filter_and_says_so(live: Live, world: World) -> None:
    c = world.cases
    out = live.run(source([c["c1"], c["out"]]), "--testy-dry-run", "--testy-only-plan")
    out.result.stdout.fnmatch_lines(["*plan is not available*"])
    assert out.stored == []


# -- xdist: the controller fetches the plan once and tells the workers ---------------------------
def test_xdist_workers_get_the_allowed_cases_from_the_controller(live: Live, world: World) -> None:
    pytest.importorskip("xdist")
    plan = world.fresh_plan(3)
    set_history(world, plan, "Passed", "Failed", "Failed")
    out = live.run(source(plan.cases), "--testy-rerun-failed", "-n", "2", plan=plan.plan)
    out.result.assert_outcomes(passed=2)  # the other items were deselected
    assert set(out.statuses()) == set(plan.cases[1:])


def test_xdist_only_plan(live: Live, world: World) -> None:
    pytest.importorskip("xdist")
    c = world.cases
    out = live.run(source([c["c1"], c["out"]]), "--testy-only-plan", "-n", "2")
    out.result.assert_outcomes(passed=1)
    assert set(out.statuses()) == {c["c1"]}


# -- child plans ----------------------------------------------------------------------------------------
CHILD_SRC = """
import pytest

@pytest.mark.testy($c1)
def test_parent(): pass

@pytest.mark.testy($k1)
def test_child_one(): pass

@pytest.mark.testy($k2)
def test_child_two(): assert 0
"""


def test_include_child_plans_collects_the_descendants(live: Live, world: World) -> None:
    c = world.cases
    plain = live.run(CHILD_SRC)
    assert set(plain.statuses()) == {c["c1"]}  # default: the plan itself only
    plain.result.stdout.fnmatch_lines([f"*case ids not found in plan {world.plan}*"])
    deep = live.run(CHILD_SRC, "--testy-include-child-plans")
    assert deep.statuses() == {c["c1"]: "Passed", c["k1"]: "Passed", c["k2"]: "Failed"}
    # each result belongs to the test of the plan that actually holds the case
    assert deep.one(c["k1"])["test"] == world.test_of(c["k1"], world.child_plan)
