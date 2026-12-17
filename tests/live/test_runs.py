"""--testy-run-name / --testy-run-id (TestY >= 2.2)."""

from __future__ import annotations

import uuid

import pytest

from tests.live.conftest import Live, World

SRC = """
import pytest
@pytest.mark.testy($c1)
def test_a(): pass
@pytest.mark.testy($c2)
def test_b(): assert 0
"""


def unique(prefix: str) -> str:
    return f"{prefix} {uuid.uuid4().hex[:8]}"


def runs_named(world: World, name: str) -> list[dict[str, object]]:
    return [r for r in world.api.runs(world.project) if r["name"] == name]


def test_run_name_creates_a_run_with_the_plan_tests_and_links_results(
    live: Live, world: World
) -> None:
    name = unique("Nightly")
    out = live.run(SRC, f"--testy-run-name={name}")
    (run,) = runs_named(world, name)
    run_id = int(str(run["id"]))
    assert {s.run for s in out.stored} == {run_id}  # every result is linked to the new run
    expected = {world.test_of(c) for c in world.cases.values() if c in _plan_cases(world)}
    assert world.api.run_tests(world.project, run_id) == expected
    out.result.stdout.fnmatch_lines([f"*test run created: {name}*"])


def _plan_cases(world: World) -> set[int]:
    return {world.cases[f"c{i}"] for i in range(1, 7)}


def test_run_name_is_reused_and_not_duplicated(live: Live, world: World) -> None:
    name = unique("Reused")
    first = live.run(SRC, f"--testy-run-name={name}")
    second = live.run(SRC, f"--testy-run-name={name}")
    (run,) = runs_named(world, name)  # still exactly one run with that name
    assert {s.run for s in first.stored + second.stored} == {int(str(run["id"]))}
    second.result.stdout.fnmatch_lines([f"*test run used: {name} (id {run['id']})*"])


def test_run_id_uses_an_existing_run_and_includes_the_tests(live: Live, world: World) -> None:
    run_id = world.api.create_run(world.project, unique("Manual"))
    assert world.api.run_tests(world.project, run_id) == set()
    out = live.run(SRC, f"--testy-run-id={run_id}")
    assert {s.run for s in out.stored} == {run_id}
    assert world.test_of(world.cases["c1"]) in world.api.run_tests(world.project, run_id)


def test_run_id_not_found_is_soft_and_results_go_without_a_run(live: Live, world: World) -> None:
    out = live.run(SRC, "--testy-run-id=999999")
    out.result.stdout.fnmatch_lines(["*run 999999 not found*"])
    assert "older than 2.2" not in out.out
    # no run was named, so TestY files the results under the plan's default run
    assert len(out.stored) == 2 and all(s.run is not None for s in out.stored)
    assert live.run(SRC, "--testy-run-id=999999", "--testy-strict").result.ret == 4


def test_run_of_another_project_is_refused(live: Live, world: World) -> None:
    other = world.api.create_project(unique("pyt other"))
    foreign = world.api.create_run(other, unique("Foreign"))
    out = live.run(SRC, f"--testy-run-id={foreign}")
    out.result.stdout.fnmatch_lines([f"*run {foreign} belongs to project {other}*without run_id*"])
    assert len(out.stored) == 2 and all(s.run != foreign for s in out.stored)
    assert world.api.run_tests(other, foreign) == set()  # nothing was added to the foreign run
    assert live.run(SRC, f"--testy-run-id={foreign}", "--testy-strict").result.ret == 4


def test_name_template_with_plan_and_ci_vars(
    live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "321")
    tag = uuid.uuid4().hex[:6]
    live.run(SRC, f"--testy-run-name=plan{{plan}}-build{{build}}-{tag}")
    assert len(runs_named(world, f"plan{world.plan}-build321-{tag}")) == 1


def test_run_name_is_redacted(live: Live, world: World, token: str) -> None:
    live.run(SRC, f"--testy-run-name=run-{token}")
    assert runs_named(world, f"run-{token}") == [] and len(runs_named(world, "run-***")) >= 1


def test_run_works_with_xdist(live: Live, world: World) -> None:
    pytest.importorskip("xdist")
    name = unique("Xdist")
    out = live.run(SRC, f"--testy-run-name={name}", "-n", "2")
    (run,) = runs_named(world, name)
    assert {s.run for s in out.stored} == {int(str(run["id"]))} and len(out.stored) == 2


def test_collect_only_creates_no_run(live: Live, world: World) -> None:
    name = unique("Collect")
    out = live.run(SRC, "--collect-only", "--testy-only-plan", f"--testy-run-name={name}")
    assert out.result.ret == 0 and out.stored == []
    assert runs_named(world, name) == []
