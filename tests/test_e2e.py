"""End-to-end: a sample project run with ``--testy`` against a real local fake TestY server."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from tests.fake_testy import FakeServer, FakeTesty

SAMPLE = """
import pytest

@pytest.mark.testy(1156)
def test_passes():
    pass

@pytest.mark.testy(1157)
def test_fails():
    assert 1 == 2

@pytest.mark.testy(1158)
@pytest.mark.parametrize("n", [1, 2])
def test_param(n):
    if n == 2:
        pytest.skip("nope")

def test_unlinked():
    pass
"""
PASSING = """
import pytest

@pytest.mark.testy(1156)
def test_ok():
    pass
"""
ARGS = ("--testy", "--testy-plan=7")


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    srv = FakeServer(FakeTesty()).start()
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("TESTY_URL", srv.url)
    monkeypatch.setenv("TESTY_PROJECT_ID", "1")
    yield srv
    srv.stop()


@pytest.fixture
def token_auth(monkeypatch: pytest.MonkeyPatch, server: FakeServer) -> None:
    monkeypatch.setenv("TESTY_TOKEN", server.state.api_token)


@pytest.fixture
def jwt_auth(monkeypatch: pytest.MonkeyPatch, server: FakeServer) -> None:
    monkeypatch.setenv("TESTY_USERNAME", "user")
    monkeypatch.setenv("TESTY_PASSWORD", "pass")


def by_test(server: FakeServer) -> dict[int, int]:
    out: dict[int, int] = {}
    for r in server.state.results:
        assert r["test"] not in out, "duplicate result"
        out[r["test"]] = r["status"]
    return out


def run(pytester: pytest.Pytester, source: str = SAMPLE, *extra: str) -> Any:
    pytester.makepyfile(test_sample=source)
    return pytester.runpytest(*ARGS, *extra)


def test_token_auth_full_flow(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    result = run(pytester)
    assert result.ret == 1  # test_fails keeps its own exit code
    assert by_test(server) == {6156: 2, 6157: 1, 6158: 3}  # Passed, Failed, Skipped (worst-wins)
    assert {r["project"] for r in server.state.results} == {"1"}
    assert all(r["comment"].startswith("pytest:") for r in server.state.results)
    # Personal token: no login endpoint is ever touched; pagination went through 2 pages.
    paths = [p for _, p in server.state.requests]
    assert not any(p.startswith("/api/token") for p in paths)
    assert paths.count("/api/v2/tests/") == 2
    result.stdout.fnmatch_lines(["*results sent: 3, failed: 0, cases not in plan: 0*"])


def test_jwt_login(pytester: pytest.Pytester, server: FakeServer, jwt_auth: None) -> None:
    run(pytester)
    assert by_test(server) == {6156: 2, 6157: 1, 6158: 3}
    assert server.state.count("POST", "/api/token/") == 1
    assert server.state.count("POST", "/api/token/obtain/") == 0


def test_jwt_unavailable_falls_back_to_obtain(
    pytester: pytest.Pytester, server: FakeServer, jwt_auth: None
) -> None:
    server.state.jwt_enabled = False
    result = run(pytester)
    assert by_test(server) == {6156: 2, 6157: 1, 6158: 3}
    assert server.state.count("POST", "/api/token/obtain/") == 1
    result.stdout.fnmatch_lines(["warning: *persistent*TESTY_TOKEN*"])


def test_jwt_expiry_refreshes_and_continues(
    pytester: pytest.Pytester, server: FakeServer, jwt_auth: None
) -> None:
    server.state.expire_access_after = 2
    run(pytester)
    assert by_test(server) == {6156: 2, 6157: 1, 6158: 3}
    assert server.state.count("POST", "/api/token/refresh/") >= 1


def test_statuses_resolved_by_name(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.status_ids = {"Passed": 20, "Failed": 21, "Skipped": 22, "Broken": 23}
    run(pytester)
    assert by_test(server) == {6156: 20, 6157: 21, 6158: 22}


def test_statuses_missing_uses_legacy_ids(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.statuses_enabled = False
    result = run(pytester)
    assert by_test(server) == {6156: 2, 6157: 1, 6158: 3}
    result.stdout.fnmatch_lines(["warning: *legacy status ids*"])


def test_plain_drf_next_is_followed(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.plain_next = True
    run(pytester)
    assert server.state.count("GET", "/api/v2/tests/") == 2
    assert len(server.state.results) == 3


def test_proxy_style_next_link_still_loads_the_whole_plan(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    """Regression: DRF behind a proxy emits next with a wrong scheme/host/prefix."""
    server.state.next_host = "http://internal.invalid:9"
    server.state.next_prefix = "/prefix"
    result = run(pytester)
    assert by_test(server) == {6156: 2, 6157: 1, 6158: 3}
    assert server.state.count("GET", "/api/v2/tests/") == 2
    result.stdout.fnmatch_lines(["*results sent: 3, failed: 0*"])


def test_later_page_failure_keeps_loaded_plan_and_warns(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.state.next_host = "http://internal.invalid:9"
    server.state.fail_page_two = True
    monkeypatch.setenv("TESTY_TIMEOUT", "5")
    result = run(pytester)
    assert set(by_test(server)) == {6156, 6157}  # page 1 only; the rest is "not in plan"
    result.stdout.fnmatch_lines(
        ["*loaded 2 of 3 plan tests*", "*case ids not found in plan 7: 1158*"]
    )
    assert run(pytester, SAMPLE, "--testy-strict").ret == 1


@pytest.mark.parametrize("code", [500, 429])
def test_results_failure_is_not_retried(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None, code: int
) -> None:
    server.state.fail_results_with = code
    result = run(pytester, PASSING)
    assert result.ret == 0  # non-strict: the run's own exit code is preserved
    assert server.state.count("POST", "/api/v2/results/") == 1
    result.stdout.fnmatch_lines(
        [f"warning: failed to send results: *HTTP {code}*", "*results sent: 0, failed: 1*"]
    )


def test_results_failure_strict_fails_session(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.fail_results_with = 500
    assert run(pytester, PASSING, "--testy-strict").ret == 1


def test_bad_credentials_nonstrict_vs_strict(
    pytester: pytest.Pytester, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESTY_USERNAME", "user")
    monkeypatch.setenv("TESTY_PASSWORD", "wrong-password")
    result = run(pytester, PASSING)
    assert result.ret == 0
    assert server.state.results == []
    assert "wrong-password" not in result.stdout.str()
    assert run(pytester, PASSING, "--testy-strict").ret == 4


def test_slow_server_times_out(
    pytester: pytest.Pytester,
    server: FakeServer,
    token_auth: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server.state.delay = 1.0
    server.state.delay_paths = {"/api/v2/tests/"}
    monkeypatch.setenv("TESTY_TIMEOUT", "0.2")
    result = run(pytester, PASSING)
    assert result.ret == 0
    assert server.state.results == []
    result.stdout.fnmatch_lines(["*reporting disabled*"])


def test_case_missing_from_plan_is_reported(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.cases = [1156, 1157]
    result = run(pytester)
    assert set(by_test(server)) == {6156, 6157}
    result.stdout.fnmatch_lines(["*case ids not found in plan 7: 1158*"])
