"""Report mode, ``--testy-send-duration``, dry-run, Allure link, reruns and early stops."""

from __future__ import annotations

import sys
from typing import Any

import pytest

from pytest_testy.client import TmsClient
from tests.live.conftest import Live, World

TIMED = """
import pytest, time
@pytest.mark.testy($c1)
def test_a(): time.sleep(0.06)
@pytest.mark.testy($c2)
def test_b(): assert 0
"""


def test_duration_is_opt_in_and_unit_configurable(live: Live, world: World) -> None:
    c = world.cases
    off = live.run(TIMED)
    assert all(s["execution_time"] is None for s in off.stored)
    seconds = live.run(TIMED, "--testy-send-duration")
    assert seconds.one(c["c1"])["execution_time"] == 1  # whole seconds, at least 1
    assert seconds.one(c["c2"])["execution_time"] == 1
    millis = live.run(TIMED, "--testy-send-duration", "--testy-duration-unit=ms")
    assert 60 <= millis.one(c["c1"])["execution_time"] < 5000


def test_report_mode_live_vs_session_order(
    live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = live.pytester.path / "order.log"
    monkeypatch.setenv("ORDER_LOG", str(log))
    live.pytester.makeconftest(
        """
import os

def pytest_runtest_logfinish(nodeid, location):
    with open(os.environ["ORDER_LOG"], "a") as f:
        f.write("finish\\n")
"""
    )
    original = TmsClient.post_result

    def post_result(self: TmsClient, *args: Any, **kwargs: Any) -> dict[str, Any]:
        with open(log, "a") as handle:
            handle.write("post\n")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(TmsClient, "post_result", post_result)
    out = live.run(TIMED)
    assert log.read_text().split() == ["post", "finish", "post", "finish"]
    assert len(out.stored) == 2
    log.unlink()
    out = live.run(TIMED, "--testy-report-mode=session")
    assert log.read_text().split() == ["finish", "finish", "post", "post"]
    assert len(out.stored) == 2


def test_dry_run_stores_nothing_and_needs_no_credentials(
    live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    live.configure("none")
    for name in ("TESTY_URL", "TESTY_PROJECT_ID"):
        monkeypatch.delenv(name, raising=False)
    before = world.api.last_result_id(world.project)
    runs_before = len(world.api.runs(world.project))
    live.pytester.makepyfile(test_sample=world.sub(TIMED))
    result = live.pytester.runpytest("--testy", "--testy-dry-run", "--testy-run-name=never")
    assert result.ret == 1
    result.stdout.fnmatch_lines(["*dry run*", f"*case {world.cases['c1']} -> Passed*"])
    assert world.api.last_result_id(world.project) == before
    assert len(world.api.runs(world.project)) == runs_before


def test_dry_run_with_full_config_still_sends_nothing(live: Live, world: World) -> None:
    out = live.run(TIMED, "--testy-dry-run")
    assert out.stored == []


ALLURE_CONFTEST = """
def pytest_addoption(parser):
    parser.addoption("--alluredir", dest="allure_report_dir", default=None)
"""


def test_allure_link_only_when_allure_is_active(
    live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    live.pytester.makeconftest(ALLURE_CONFTEST)
    src = "import pytest\n@pytest.mark.testy($c1)\ndef test_a(): pass\n"
    template = "--testy-allure-url=https://ci/allure/{build}/"
    assert "Allure" not in live.run(src, template).stored[0].comment
    assert (
        "Allure: https://ci/allure/42/"
        in live.run(src, template, "--alluredir=out").stored[0].comment
    )
    assert "Allure" not in live.run(src, "--alluredir=out").stored[0].comment
    assert "allure" not in {m.split(".")[0] for m in sys.modules}  # never imported by us


# -- pytest-rerunfailures ------------------------------------------------------------------------------
FLAKY = """
import pytest, pathlib
C = pathlib.Path(__file__).with_name("cnt")
@pytest.mark.testy($c1)
def test_b_stable(): pass
@pytest.mark.testy($c1)
def test_z_flaky():
    n = int(C.read_text()) if C.exists() else 0
    C.write_text(str(n + 1))
    assert n >= 1
"""


@pytest.mark.parametrize("mode", ["live", "session"])
def test_rerun_of_one_item_does_not_flush_or_lose_the_case(
    live: Live, world: World, mode: str
) -> None:
    pytest.importorskip("pytest_rerunfailures")
    out = live.run(FLAKY, "--reruns", "1", f"--testy-report-mode={mode}")
    assert out.result.ret == 0
    assert out.statuses() == {world.cases["c1"]: "Passed"}  # reported once, as Passed
    assert "not reported" not in out.out


def test_rerun_that_keeps_failing_reports_failed(live: Live, world: World) -> None:
    pytest.importorskip("pytest_rerunfailures")
    out = live.run(FLAKY.replace("assert n >= 1", "assert 0"), "--reruns", "1")
    assert out.statuses() == {world.cases["c1"]: "Failed"}


# -- runtime markers and early stops --------------------------------------------------------------------
def test_runtime_marker_failure_is_not_lost(live: Live, world: World) -> None:
    src = """
import pytest
@pytest.mark.testy($c1)
def test_a_static(): pass
def test_b_dynamic(request):
    request.node.add_marker(pytest.mark.testy($c1))
    assert 0
"""
    out = live.run(src)
    assert out.stored[-1].status == "Failed"  # the latest result for the case is Failed
    out.result.stdout.fnmatch_lines(
        [f"*case {world.cases['c1']}: re-reported*test_b_dynamic*run time*"]
    )


def test_xdist_stopped_run_sends_no_green_verdict(live: Live, world: World) -> None:
    pytest.importorskip("xdist")
    src = (
        "import pytest, time\n"
        "@pytest.mark.testy($c1)\ndef test_a(): pass\n"
        "@pytest.mark.testy($c2)\ndef test_b(): assert 0\n"
        + "".join(f"def test_f{i}(): time.sleep(0.05)\n" for i in range(30))
        + "@pytest.mark.testy($c1)\ndef test_z(): assert 0, 'would fail'\n"
    )
    out = live.run(src, "-x", "-n", "1")
    c = world.cases
    assert out.statuses().get(c["c2"]) == "Failed"  # the failure is reported
    assert c["c1"] not in out.statuses()  # so case c1 must not become a green verdict
    out.result.stdout.fnmatch_lines([f"*case {c['c1']}: the run was stopped early*"])


def test_xdist_has_a_single_post_per_case_and_parametrized_results_merge(
    live: Live, world: World
) -> None:
    pytest.importorskip("xdist")
    src = """
import pytest

@pytest.mark.testy($c1)
@pytest.mark.parametrize("n", [1, 2, 3])
def test_a(n): pass

@pytest.mark.testy($c2)
@pytest.mark.parametrize("n", [1, 2, 3])
def test_b(n): assert n != 3
"""
    out = live.run(src, "-n", "2")
    assert out.statuses() == {world.cases["c1"]: "Passed", world.cases["c2"]: "Failed"}


def test_strict_xdist_with_a_wrong_token_fails_fast(
    live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("xdist")
    live.configure("token")
    monkeypatch.setenv("TESTY_TOKEN", "wrong-token-1234")
    live.pytester.makepyfile(
        test_sample=world.sub("import pytest\n@pytest.mark.testy($c1)\ndef test_a(): pass\n")
    )
    args = ("--testy", f"--testy-plan={world.plan}", "-n", "2")
    assert live.pytester.runpytest(*args, "--testy-strict").ret == 4
