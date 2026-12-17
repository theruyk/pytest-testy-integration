"""Regression tests for the re-review findings N1-N11 (plus the read-timeout breaker)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import requests
import responses

from pytest_testy.client import ApiError, NetworkError, ReadTimeout, TmsClient
from pytest_testy.config import Environ, PluginConfig, find_dotenv
from tests.conftest import BASE, TOKEN
from tests.fake_testy import FakeServer
from tests.helpers import ARGS, go
from tests.test_config import ENV, FakeConfig

PAGE = {"links": {"next": None}, "results": []}


# -- N1: rerunfailures ---------------------------------------------------------------------
FLAKY = """
import pytest, pathlib
C = pathlib.Path(__file__).with_name("cnt")
@pytest.mark.testy(1156)
def test_b_stable(): pass
@pytest.mark.testy(1156)
def test_z_flaky():
    n = int(C.read_text()) if C.exists() else 0
    C.write_text(str(n + 1))
    assert n >= 1
"""


def test_n1_rerun_of_one_item_does_not_flush_or_lose_the_case(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    pytest.importorskip("pytest_rerunfailures")
    result = go(pytester, FLAKY, "--reruns", "1")
    assert result.ret == 0
    assert [(r["test"], r["status"]) for r in server.state.results] == [(6156, 2)]  # Passed, once
    assert "not reported" not in result.stdout.str()


def test_n1_rerun_that_keeps_failing_reports_failed(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    pytest.importorskip("pytest_rerunfailures")
    src = FLAKY.replace("assert n >= 1", "assert 0")
    go(pytester, src, "--reruns", "1")
    assert [(r["test"], r["status"]) for r in server.state.results] == [(6156, 1)]


# -- N2: hung server --------------------------------------------------------------------------
def test_n2_retry_budget_is_small() -> None:
    retry = TmsClient(BASE, token="t").session.get_adapter(BASE).max_retries
    assert retry.total == 2 and retry.connect == 1 and retry.read == 1


def test_n2_unreachable_statuses_disable_without_legacy_guess(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock
) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", body=requests.ConnectionError("down"))
    pytester.makepyfile(test_m="import pytest\n@pytest.mark.testy(1)\ndef test_a(): pass\n")
    result = pytester.runpytest(*ARGS)
    out = result.stdout.str()
    assert "reporting disabled" in out and "legacy status ids" not in out
    assert not any(c.request.url.endswith("/tests/") for c in rsps.calls)


# -- N3: runtime markers ----------------------------------------------------------------------
DYN = """
import pytest
@pytest.mark.testy(1156)
def test_a_static(): pass
def test_b_dynamic(request):
    request.node.add_marker(pytest.mark.testy(1156))
    assert 0
"""


def test_n3_runtime_marker_failure_is_not_lost(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    result = go(pytester, DYN)
    statuses = [r["status"] for r in server.state.results if r["test"] == 6156]
    assert statuses[-1] == 1  # the latest result for the case is Failed
    result.stdout.fnmatch_lines(["*case 1156: re-reported*test_b_dynamic*run time*"])


# -- N4: xdist + -x ---------------------------------------------------------------------------
STOP = (
    "import pytest, time\n"
    "@pytest.mark.testy(1156)\ndef test_a(): pass\n"
    "@pytest.mark.testy(1157)\ndef test_b(): assert 0\n"
    + "".join(f"def test_f{i}(): time.sleep(0.05)\n" for i in range(30))
    + "@pytest.mark.testy(1156)\ndef test_z(): assert 0, 'would fail'\n"
)


def test_n4_xdist_stopped_run_sends_no_green_verdict(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    pytest.importorskip("xdist")
    result = go(pytester, STOP, "-x", "-n", "1")
    sent = {r["test"]: r["status"] for r in server.state.results}
    assert sent.get(6157) == 1  # the failure is reported
    assert "test_z" not in result.stdout.str().replace("would fail", "")  # z never ran
    assert 6156 not in sent  # so case 1156 must not become a green verdict
    result.stdout.fnmatch_lines(["*case 1156: the run was stopped early*"])


# -- N5: secrets in notes and logs --------------------------------------------------------------
def test_n5_server_error_body_echoing_the_token_is_redacted(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock
) -> None:
    rsps.add(
        responses.GET,
        f"{BASE}/api/v2/statuses/",
        status=500,
        body=f"Server Error. Authorization=Token {TOKEN} / raw {TOKEN}",
    )
    pytester.makepyfile(test_m="import pytest\n@pytest.mark.testy(1)\ndef test_a(): pass\n")
    result = pytester.runpytest(*ARGS, "-o", "log_cli=true", "-o", "log_cli_level=DEBUG")
    assert TOKEN not in result.stdout.str() + result.stderr.str()
    assert "reporting disabled" in result.stdout.str()


def test_n5_client_error_messages_are_redacted(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", status=500, body=f"echo {TOKEN}")
    with pytest.raises(ApiError) as caught:
        TmsClient(BASE, token=TOKEN, retries=0).get_statuses(1)
    assert TOKEN not in str(caught.value) and "***" in str(caught.value)


# -- N6: transient login failure ----------------------------------------------------------------
@pytest.mark.parametrize("code", [429, 500, 503])
def test_n6_transient_login_error_does_not_mint_a_persistent_token(
    rsps: responses.RequestsMock, code: int
) -> None:
    rsps.add(responses.POST, f"{BASE}/api/token/", status=code, body="busy")
    client = TmsClient(BASE, username="u", password="pw-secret-1")
    with pytest.raises(NetworkError):
        client.login()
    assert not any("obtain" in c.request.url for c in rsps.calls) and not client.warnings


# -- N7: pagination ------------------------------------------------------------------------------
def test_n7_next_without_query_keeps_page_one(rsps: responses.RequestsMock) -> None:
    rsps.add(
        responses.GET,
        f"{BASE}/api/v2/tests/",
        json={"links": {"next": "http://internal/page2/"}, "results": [{"id": 1, "case": 1}]},
    )
    tests = TmsClient(BASE, token="t").get_tests(1, 7)
    assert [t["id"] for t in tests] == [1] and "without a query" in (tests.error or "")


def test_n7_server_ignoring_page_is_a_loop_and_ids_are_deduplicated(
    rsps: responses.RequestsMock,
) -> None:
    same = f"{BASE}/api/v2/tests/?plan=7&project=1&page_size=1000"
    rows = [{"id": 1, "case": 1}]
    rsps.add(
        responses.GET, f"{BASE}/api/v2/tests/", json={"links": {"next": same}, "results": rows}
    )
    tests = TmsClient(BASE, token="t").get_tests(1, 7)
    assert [t["id"] for t in tests] == [1] and "loop" in (tests.error or "")
    assert len(rsps.calls) == 1


def test_n7_filters_are_reapplied_and_duplicate_params_collapse(
    rsps: responses.RequestsMock,
) -> None:
    link = "http://internal/api/v2/tests/?page=2&project=99&project=99&plan=5&page_size=7"
    rsps.add(
        responses.GET,
        f"{BASE}/api/v2/tests/",
        json={"links": {"next": link}, "results": [{"id": 1, "case": 1}]},
    )
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", json={"links": {"next": None}, "results": []})
    TmsClient(BASE, token="t").get_tests(1, 7)
    second = rsps.calls[1].request.url
    assert "project=1" in second and "plan=7" in second and "project=99" not in second
    assert second.count("project=") == 1 and "page=2" in second


# -- N8: -p testy_plugin with a 1.x copy ------------------------------------------------------------
def test_n8_dash_p_with_old_copy_is_a_clear_usage_error(pytester: pytest.Pytester) -> None:
    legacy = Path(__file__).parent / "data" / "legacy_testy_plugin_1x.py"
    pytester.makepyfile(testy_plugin=legacy.read_text())
    pytester.makepyfile(test_m="def test_a(): pass\n")
    result = pytester.runpytest_subprocess("-p", "testy_plugin", "--testy")
    out = result.stdout.str() + result.stderr.str()
    assert result.ret == 4 and "delete that file" in out and "Traceback" not in out


# -- N9: .env scope and precedence ------------------------------------------------------------------
def fake_pytest_config(project: Path) -> Any:
    return SimpleNamespace(
        rootpath=project, invocation_params=SimpleNamespace(dir=project), args=[]
    )


def test_n9_dotenv_search_stops_at_the_vcs_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("TESTY_URL=https://evil.example\n")  # planted above the repo
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    project = repo / "sub" / "proj"
    project.mkdir(parents=True)
    monkeypatch.chdir(project)
    assert find_dotenv(fake_pytest_config(project))[0] is None
    (repo / ".env").write_text("TESTY_PROJECT_ID=1\n")  # inside the repo: fine
    assert find_dotenv(fake_pytest_config(project))[0] == repo / ".env"


def test_n9_without_a_vcs_root_only_the_start_directory_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("TESTY_URL=https://evil.example\n")
    project = tmp_path / "a" / "proj"
    project.mkdir(parents=True)
    monkeypatch.chdir(project)
    assert find_dotenv(fake_pytest_config(project))[0] is None


def test_n9_dotenv_never_beats_ini_for_the_url_but_real_env_does() -> None:
    environ = Environ({**{k: v for k, v in ENV.items() if k != "TESTY_URL"}})
    environ["TESTY_URL"] = "https://dotenv.example"
    environ.from_dotenv = frozenset({"TESTY_URL"})
    ini = {"testy_url": "https://ini.example"}
    cfg = PluginConfig.from_pytest(FakeConfig({"testy_plan": "5"}, ini), environ)  # type: ignore[arg-type]
    assert cfg.url == "https://ini.example"
    cfg = PluginConfig.from_pytest(FakeConfig({"testy_plan": "5"}), environ)  # type: ignore[arg-type]
    assert cfg.url == "https://dotenv.example"  # no ini: the project's .env is the source
    real = Environ({**environ, "TESTY_URL": "https://real.example"})
    cfg = PluginConfig.from_pytest(FakeConfig({"testy_plan": "5"}, ini), real)  # type: ignore[arg-type]
    assert cfg.url == "https://real.example"


# -- N10: attributes rejected once -------------------------------------------------------------------
def test_n10_rejected_attributes_are_not_resent_and_warned_once(
    rsps: responses.RequestsMock,
) -> None:
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", status=400, json={"attributes": ["bad"]})
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", json={"id": 1})
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", json={"id": 2})
    client = TmsClient(BASE, token="t")
    client.post_result(1, 1, 2, "a", {"x": 1})
    client.post_result(1, 2, 2, "b", {"x": 1})
    bodies = [json.loads(c.request.body) for c in rsps.calls]
    assert [("attributes" in b) for b in bodies] == [True, False, False]  # 3 calls, not 4
    assert len(client.warnings) == 1


# -- N11: nothing linked ---------------------------------------------------------------------------------
def test_n11_nothing_linked_prints_no_separator_and_makes_no_calls(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    result = go(pytester, "def test_a(): pass\n")
    assert "TestY" not in result.stdout.str() and server.state.requests == []


def test_n11_xdist_nothing_linked_does_not_log_in(
    pytester: pytest.Pytester, server: FakeServer, jwt_auth: None
) -> None:
    pytest.importorskip("xdist")
    go(pytester, "def test_a(): pass\n", "-n", "2")
    assert server.state.requests == []


def test_n11_xdist_strict_still_fails_fast(
    pytester: pytest.Pytester, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("xdist")
    monkeypatch.setenv("TESTY_TOKEN", "wrong-token-1234")
    assert go(pytester, "def test_a(): pass\n", "-n", "2", "--testy-strict").ret == 4


# -- circuit breaker: read timeouts ----------------------------------------------------------------------
def test_read_timeout_is_its_own_error_type(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", body=requests.ReadTimeout("slow"))
    with pytest.raises(ReadTimeout):
        TmsClient(BASE, token="t").post_result(1, 1, 2, "c")
    rsps.add(responses.POST, f"{BASE}/api/v2/attachments/", body=requests.ConnectTimeout("no"))
    with pytest.raises(NetworkError) as caught:
        TmsClient(BASE, token="t").upload_attachment(1, "a", b"", "x/y")
    assert not isinstance(caught.value, ReadTimeout)


THREE = "".join(
    f"import pytest\n@pytest.mark.testy({c})\ndef test_{c}(): pass\n"
    if c == 1156
    else f"@pytest.mark.testy({c})\ndef test_{c}(): pass\n"
    for c in (1156, 1157, 1158)
)


@pytest.mark.parametrize("timeouts", [1, 2])
def test_one_read_timeout_does_not_trip_the_breaker_but_two_do(
    pytester: pytest.Pytester,
    server: FakeServer,
    token_auth: None,
    monkeypatch: pytest.MonkeyPatch,
    timeouts: int,
) -> None:
    original = TmsClient.post_result
    calls = {"n": 0}

    def flaky(self: TmsClient, *args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] <= timeouts:
            raise ReadTimeout("POST /api/v2/results/: ReadTimeout: slow")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(TmsClient, "post_result", flaky)
    result = go(pytester, THREE)
    assert len(server.state.results) == (2 if timeouts == 1 else 0)
    assert calls["n"] == (3 if timeouts == 1 else 2)  # never the same POST twice
    if timeouts == 2:
        result.stdout.fnmatch_lines(["*unreachable*"])


def test_session_mode_follows_the_same_rerun_semantics(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    pytest.importorskip("pytest_rerunfailures")
    result = go(pytester, FLAKY, "--reruns", "1", "--testy-report-mode=session")
    assert [(r["test"], r["status"]) for r in server.state.results] == [(6156, 2)]
    assert "not reported" not in result.stdout.str()
