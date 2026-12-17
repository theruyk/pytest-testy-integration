"""--testy-only-plan and --testy-rerun-failed."""

from __future__ import annotations

import pytest

from tests.fake_testy import FakeServer
from tests.helpers import go, posted

SRC = """
import pytest

@pytest.mark.testy(1156)
def test_a(): pass

@pytest.mark.testy(1157)
def test_b(): pass

@pytest.mark.testy(1158)
def test_c(): pass

@pytest.mark.testy(9999)
def test_not_in_plan(): pass

def test_unlinked(): pass
"""


def ran(result: pytest.RunResult) -> set[str]:
    out = {line.split("::")[-1].split()[0] for line in result.outlines if "PASSED" in line}
    return out


def test_only_plan_deselects_unplanned_and_unlinked(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.cases = [1156, 1157]
    result = go(pytester, SRC, "--testy-only-plan", "-v")
    assert ran(result) == {"test_a", "test_b"}
    result.assert_outcomes(passed=2, deselected=3)
    assert set(posted(server)) == {6156, 6157}
    result.stdout.fnmatch_lines(["*deselected by --testy-only-plan*: 3*"])


def test_default_runs_everything(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.cases = [1156]
    go(pytester, SRC).assert_outcomes(passed=5)


@pytest.mark.parametrize("fmt", ["name", "id", "object"])
def test_rerun_failed_uses_last_status_from_rows(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None, fmt: str
) -> None:
    server.state.last_status = {1156: 2, 1157: 1, 1158: 4}  # Passed, Failed, Broken
    server.state.last_status_format = fmt
    result = go(pytester, SRC, "--testy-rerun-failed", "-v")
    assert ran(result) == {"test_b", "test_c"}
    assert server.state.count("GET", "/api/v2/tests/") == 2  # one plan load (2 pages)


def test_rerun_failed_falls_back_to_server_filter_without_row_data(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.last_status = {1156: 2, 1157: 1, 1158: None}
    server.state.last_status_format = "absent"
    result = go(pytester, SRC, "--testy-rerun-failed", "-v")
    assert ran(result) == {"test_b"}
    assert server.state.count("GET", "/api/v2/tests/") == 3  # plan + filtered query


def test_custom_failed_statuses_and_missing_names(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.last_status = {1156: 2, 1157: 1, 1158: 3}
    result = go(pytester, SRC, "--testy-rerun-failed", "--testy-failed-statuses=Skipped,Nope", "-v")
    assert ran(result) == {"test_c"}
    result.stdout.fnmatch_lines(["*status(es) not found*Nope*"])


def test_both_flags_combine(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.last_status = {1156: 1, 1157: 2, 1158: 1}
    server.state.cases = [1156, 1157]
    result = go(pytester, SRC, "--testy-rerun-failed", "--testy-only-plan", "-v")
    assert ran(result) == {"test_a"}


def test_plan_unavailable_runs_everything_with_note_and_strict_errors(
    pytester: pytest.Pytester, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESTY_TOKEN", "wrong-token-1234")
    result = go(pytester, SRC, "--testy-only-plan")
    result.assert_outcomes(passed=5)
    result.stdout.fnmatch_lines(["*--testy-only-plan: the plan is not available; running all*"])
    assert go(pytester, SRC, "--testy-only-plan", "--testy-strict").ret == 4


def test_partial_plan_is_not_used_for_filtering(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.next_host = "http://internal.invalid:9"
    server.state.fail_page_two = True
    result = go(pytester, SRC, "--testy-only-plan")
    result.assert_outcomes(passed=5)
    result.stdout.fnmatch_lines(["*loaded only partially*"])


def test_dry_run_cannot_filter_and_says_so(pytester: pytest.Pytester) -> None:
    result = pytester.runpytest("--testy", "--testy-dry-run", "--testy-only-plan")
    result.stdout.fnmatch_lines(["*plan is not available*"])


def test_xdist_workers_get_the_allowed_cases_from_the_controller(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    pytest.importorskip("xdist")
    server.state.cases = [1156, 1157, 1158]
    server.state.last_status = {1156: 2, 1157: 1, 1158: 1}
    result = go(pytester, SRC, "--testy-rerun-failed", "-n", "2")
    result.assert_outcomes(passed=2)  # the other items were deselected on the workers
    assert set(posted(server)) == {6157, 6158}
    # The plan is fetched exactly once (2 pages), by the controller; workers never network.
    assert server.state.count("GET", "/api/v2/tests/") == 2


def test_xdist_only_plan(pytester: pytest.Pytester, server: FakeServer, token_auth: None) -> None:
    pytest.importorskip("xdist")
    server.state.cases = [1156]
    result = go(pytester, SRC, "--testy-only-plan", "-n", "2")
    result.assert_outcomes(passed=1)
    assert set(posted(server)) == {6156}
