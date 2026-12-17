"""--testy-run-name / --testy-run-id (TestY >= 2.2)."""

from __future__ import annotations

import pytest

from tests.fake_testy import FakeServer
from tests.helpers import go, posted

SRC = """
import pytest
@pytest.mark.testy(1156)
def test_a(): pass
@pytest.mark.testy(1157)
def test_b(): assert 0
"""


def test_creates_run_with_plan_tests_and_links_results(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    result = go(pytester, SRC, "--testy-run-name=Nightly")
    (run,) = server.state.runs
    assert run["name"] == "Nightly" and run["project"] == 1
    assert run["tests"] == {6156, 6157, 6158}
    rows = posted(server)
    assert {r["run_id"] for r in rows.values()} == {run["id"]}
    assert all(r["linked"] for r in rows.values())  # the PITFALL: tests are in the run
    result.stdout.fnmatch_lines(["*test run created: Nightly*"])


def test_reuses_run_found_on_a_later_page_and_adds_plan_tests(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.runs = [
        {"id": i, "name": f"old{i}", "project": 1, "tests": set()} for i in (1, 2, 3)
    ] + [{"id": 4, "name": "Nightly", "project": 1, "tests": {1}}]
    result = go(pytester, SRC, "--testy-run-name=Nightly")
    assert len(server.state.runs) == 4
    assert server.state.runs[3]["tests"] >= {6156, 6157, 6158}
    assert {r["run_id"] for r in server.state.results} == {4}
    assert all(r["linked"] for r in server.state.results)
    result.stdout.fnmatch_lines(["*test run used: Nightly (id 4)*"])
    assert server.state.count("GET", "/api/v2/testrun/") == 2  # paginated listing


def test_run_id_uses_existing_run_and_includes_tests(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.runs = [{"id": 55, "name": "Manual", "project": 1, "tests": set()}]
    go(pytester, SRC, "--testy-run-id=55")
    assert {r["run_id"] for r in server.state.results} == {55}
    assert all(r["linked"] for r in server.state.results)


def test_name_template_with_plan_and_ci_vars(
    pytester: pytest.Pytester,
    server: FakeServer,
    token_auth: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "321")
    go(pytester, SRC, "--testy-run-name=plan{plan}-build{build}-{date}")
    name = server.state.runs[0]["name"]
    assert name.startswith("plan7-build321-20")


def test_older_testy_without_testruns_is_soft(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.testruns_enabled = False
    result = go(pytester, SRC, "--testy-run-name=Nightly")
    assert len(server.state.results) == 2
    assert all("run_id" not in r for r in server.state.results)
    result.stdout.fnmatch_lines(["*test runs are not available*TestY older than 2.2*"])


def test_older_testy_strict_is_an_error(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.testruns_enabled = False
    assert go(pytester, SRC, "--testy-run-name=Nightly", "--testy-strict").ret == 4


def test_missing_run_id_is_soft(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    result = go(pytester, SRC, "--testy-run-id=999")
    assert all("run_id" not in r for r in server.state.results) and server.state.results
    result.stdout.fnmatch_lines(["*test runs are not available*"])


def test_name_and_id_together_are_rejected(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    result = go(pytester, SRC, "--testy-run-name=a", "--testy-run-id=1")
    result.stdout.fnmatch_lines(["*either --testy-run-name or --testy-run-id*"])
    assert server.state.results == []


def test_bad_template_is_a_config_error(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    result = go(pytester, SRC, "--testy-run-name={plan.x}")
    result.stdout.fnmatch_lines(["*invalid template*"])


def test_run_works_with_xdist(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    pytest.importorskip("xdist")
    go(pytester, SRC, "--testy-run-name=X", "-n", "2")
    assert len(server.state.runs) == 1
    assert all(r["linked"] for r in server.state.results) and len(server.state.results) == 2
