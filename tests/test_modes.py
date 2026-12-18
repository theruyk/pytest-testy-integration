"""Dry-run, strict/non-strict, xdist gating and backward compatibility."""

from __future__ import annotations

import types

import pytest
import responses

from pytest_testy.plugin import ResultsPlugin
from tests.conftest import BASE, Api

PASS_ONE = "import pytest\n@pytest.mark.testy(1156)\ndef test_a(): pass\n"


def test_dry_run_makes_no_http_calls_and_needs_no_credentials(
    pytester: pytest.Pytester, rsps: responses.RequestsMock
) -> None:
    pytester.makepyfile(
        test_m="""
        import pytest
        @pytest.mark.testy(1156)
        def test_a(): pass
        @pytest.mark.testy(1157)
        def test_b(): assert False
        """
    )
    result = pytester.runpytest("--testy", "--testy-dry-run")
    assert result.ret == 1
    assert len(rsps.calls) == 0
    result.stdout.fnmatch_lines(["*dry run*", "*case 1156 -> Passed*", "*case 1157 -> Failed*"])


def test_dry_run_with_full_config_still_offline(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock
) -> None:
    pytester.makepyfile(test_m=PASS_ONE)
    pytester.runpytest("--testy", "--testy-plan=7", "--testy-dry-run")
    assert len(rsps.calls) == 0


def test_missing_config_nonstrict_warns_and_keeps_exit_code(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_m="def test_a(): assert False\n")
    result = pytester.runpytest("--testy")
    assert result.ret == 1  # the test failure, not a plugin error
    result.stdout.fnmatch_lines(["*TESTY_URL*reporting disabled*"])


def test_missing_config_strict_is_usage_error(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_m="def test_a(): pass\n")
    result = pytester.runpytest("--testy", "--testy-strict")
    assert result.ret == 4
    result.stderr.fnmatch_lines(["*TestY*TESTY_URL*"])


def test_auth_error_nonstrict_vs_strict(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    rsps: responses.RequestsMock,
) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", status=401, json={})
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", status=401, json={})
    pytester.makepyfile(test_m=PASS_ONE)
    soft = pytester.runpytest("--testy", "--testy-plan=7")
    assert soft.ret == 0
    soft.stdout.fnmatch_lines(["*reporting disabled*"])
    assert "tok-secret" not in soft.stdout.str()
    assert pytester.runpytest("--testy", "--testy-plan=7", "--testy-strict").ret == 4


def test_ini_options_are_honoured(
    pytester: pytest.Pytester, api: Api, testy_env: dict[str, str]
) -> None:
    api.setup([1156])
    pytester.makeini("[pytest]\ntesty_plan = 7\ntestyl_ignored = 1\n")
    pytester.makepyfile(test_m=PASS_ONE)
    pytester.runpytest("--testy")
    assert api.status_by_case() == {1156: "Passed"}


def test_xdist_single_post_per_case(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    pytest.importorskip("xdist")
    api.setup([1, 2])
    pytester.makepyfile(
        test_x="""
        import pytest
        @pytest.mark.testy(1)
        @pytest.mark.parametrize("n", range(4))
        def test_a(n): pass

        @pytest.mark.testy(2)
        @pytest.mark.parametrize("n", range(4))
        def test_b(n): assert n != 3
        """
    )
    result = pytester.runpytest("--testy", "--testy-plan=7", "-n", "2")
    assert result.ret == 1
    assert api.status_by_case() == {1: "Passed", 2: "Failed"}
    assert len(api.posts) == 2
    assert all(c.request.method != "POST" or "results" in c.request.url for c in api.rsps.calls)
    assert all(f"test_x.py::test_b[{n}]" in api.comment(2) for n in range(4))
    # Only the controller touched the network: one plan fetch, one statuses fetch.
    assert [c.request.url.split("?")[0] for c in api.rsps.calls].count(f"{BASE}/api/v2/tests/") == 1


def test_worker_never_networks() -> None:
    worker_config = types.SimpleNamespace(
        workerinput={"workerid": "gw0"}, option=types.SimpleNamespace()
    )
    plugin = ResultsPlugin(worker_config)  # type: ignore[arg-type]
    assert plugin.controller is False and plugin.cfg is None
    plugin.pytest_sessionstart(None)  # type: ignore[arg-type]
    plugin.pytest_sessionfinish(None, 0)  # type: ignore[arg-type]
    assert plugin.client is None and plugin.sent == 0


COMPAT = """
import pytest
from testy_plugin import testy

@testy.id(1156)
def test_a(): pass

class TestC:
    @testy.id(1157, 1158)
    def test_m(self): pass

@testy.id(1156)
@pytest.mark.parametrize("n", [1, 2])
def test_p(n): pass
"""


def test_legacy_import_and_pytest_plugins_does_not_double_send(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1156, 1157, 1158])
    pytester.makeconftest('pytest_plugins = ["testy_plugin"]\n')
    pytester.makepyfile(test_legacy=COMPAT)
    result = pytester.runpytest("--testy", "--testy-plan=7")
    assert result.ret == 0
    assert api.status_by_case() == {1156: "Passed", 1157: "Passed", 1158: "Passed"}
    assert len(api.posts) == 3


def test_shim_works_when_entry_point_autoload_is_disabled(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    api: Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    api.setup([1156, 1157, 1158])
    pytester.makeconftest('pytest_plugins = ["testy_plugin"]\n')
    pytester.makepyfile(test_legacy=COMPAT)
    result = pytester.runpytest("--testy", "--testy-plan=7")
    assert result.ret == 0
    assert len(api.posts) == 3 and set(api.status_by_case().values()) == {"Passed"}


def test_testy_id_decorator_validates() -> None:
    from pytest_testy import testy

    @testy.id("1156")
    def g() -> None: ...

    assert g.pytestmark[0].args == (1156,)  # type: ignore[attr-defined]
    with pytest.raises(TypeError, match="numeric strings"):
        testy.id("abc")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        testy.id(True)
    with pytest.raises(ValueError):
        testy.id()
    with pytest.raises(ValueError):
        testy.id(0)

    @testy.id(5, 6)
    def f() -> None: ...

    assert [m.args for m in f.pytestmark] == [(5, 6)]  # type: ignore[attr-defined]
