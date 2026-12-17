"""Report mode, execution_time, nested plans, Allure link and the new config options."""

from __future__ import annotations

import json
import sys
from typing import Any

import pytest
import responses

from pytest_testy.client import ApiError, TmsClient
from pytest_testy.config import ConfigError, PluginConfig
from tests.conftest import BASE
from tests.fake_testy import FakeServer
from tests.helpers import go, posted
from tests.test_config import ENV, FakeConfig

SRC = """
import pytest, time
@pytest.mark.testy(1156)
def test_a(): time.sleep(0.06)
@pytest.mark.testy(1157)
def test_b(): assert 0
"""


def test_report_mode_live_vs_session_order(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = pytester.path / "order.log"
    monkeypatch.setenv("ORDER_LOG", str(log))
    pytester.makeconftest(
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
    go(pytester, SRC)
    assert log.read_text().split() == ["post", "finish", "post", "finish"]
    log.unlink()
    server.state.results.clear()
    go(pytester, SRC, "--testy-report-mode=session")
    assert log.read_text().split() == ["finish", "finish", "post", "post"]
    assert len(server.state.results) == 2


def test_invalid_choices_are_config_errors() -> None:
    for key, value in (
        ("TESTY_REPORT_MODE", "later"),
        ("TESTY_ATTACH", "some"),
        ("TESTY_DURATION_UNIT", "h"),
        ("TESTY_ATTACH_MAX_MB", "-1"),
        ("TESTY_RUN_ID", "x"),
    ):
        with pytest.raises(ConfigError, match=key):
            PluginConfig.from_pytest(
                FakeConfig({"testy_plan": "5"}),  # type: ignore[arg-type]
                {**ENV, key: value},
            )


def test_new_options_resolve_from_env_and_ini() -> None:
    cfg = PluginConfig.from_pytest(
        FakeConfig({"testy_plan": "5"}, {"testy_attach": "all", "testy_steps": "true"}),  # type: ignore[arg-type]
        {
            **ENV,
            "TESTY_REPORT_MODE": "session",
            "TESTY_ATTACH_MAX_MB": "1.5",
            "TESTY_CI_META": "no",
        },
    )
    assert (cfg.attach, cfg.report_mode, cfg.steps, cfg.ci_meta) == ("all", "session", True, False)
    assert cfg.attach_max_bytes == int(1.5 * 1024 * 1024)
    defaults = PluginConfig.from_pytest(FakeConfig({"testy_plan": "5"}), ENV)  # type: ignore[arg-type]
    assert (defaults.attach, defaults.report_mode, defaults.ci_meta) == ("none", "live", True)
    assert not (
        defaults.only_plan or defaults.rerun_failed or defaults.steps or defaults.send_duration
    )
    assert defaults.run_name == "" and defaults.run_id is None and not defaults.include_child_plans


def test_duration_is_opt_in_and_unit_configurable(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    go(pytester, SRC)
    assert all("execution_time" not in r for r in server.state.results)
    server.state.results.clear()
    go(pytester, SRC, "--testy-send-duration")
    rows = posted(server)
    assert rows[6156]["execution_time"] == 1 and rows[6157]["execution_time"] == 1  # >= 1, int
    server.state.results.clear()
    go(pytester, SRC, "--testy-send-duration", "--testy-duration-unit=ms")
    assert posted(server)[6156]["execution_time"] >= 60


def test_rejected_execution_time_is_retried_without_it(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.reject_execution_time = True
    result = go(pytester, SRC, "--testy-send-duration")
    assert len(server.state.results) == 2
    assert all("execution_time" not in r for r in server.state.results)
    result.stdout.fnmatch_lines(["*server rejected result field(s) execution_time*"])


def test_post_result_drops_only_the_fields_the_body_names(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", status=400, json={"execution_time": ["x"]})
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", status=400, json={"steps_results": ["y"]})
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", json={"id": 1})
    client = TmsClient(BASE, token="t")
    client.post_result(
        1, 2, 3, "c", {"a": 1}, {"steps_results": [], "execution_time": 3, "attachments": [9]}
    )
    bodies = [json.loads(c.request.body) for c in rsps.calls]
    assert [sorted(set(b) - {"test", "status", "comment"}) for b in bodies] == [
        ["attachments", "attributes", "execution_time", "steps_results"],
        ["attachments", "attributes", "steps_results"],
        ["attachments", "attributes"],
    ]
    assert len(client.warnings) == 2


def test_unnamed_400_is_not_retried_blindly(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", status=400, json={"comment": ["bad"]})
    with pytest.raises(ApiError):
        TmsClient(BASE, token="t").post_result(1, 2, 3, "c", {"a": 1}, {"execution_time": 3})
    assert len(rsps.calls) == 1


CHILDREN = {7: [8, 9], 8: [10], 10: [7]}  # 10 points back at 7: a cycle


def test_include_child_plans_collects_descendants_once(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.plan_tree = CHILDREN
    server.state.plan_cases = {7: [1156], 8: [1157], 9: [1158], 10: [1159]}
    server.state.cases = [1156, 1157, 1158, 1159]
    src = "".join(
        f"import pytest\n@pytest.mark.testy({c})\ndef test_{c}(): pass\n" for c in (1156,)
    ) + "".join(f"@pytest.mark.testy({c})\ndef test_{c}(): pass\n" for c in (1157, 1158, 1159))
    go(pytester, src)
    assert set(posted(server)) == {6156}  # default: the plan only
    assert server.state.count("GET", "/api/v2/testplans/") == 0
    server.state.results.clear()
    go(pytester, src, "--testy-include-child-plans")
    assert set(posted(server)) == {6156, 6157, 6158, 6159}
    assert server.state.count("GET", "/api/v2/testplans/") == 4  # 7, 8, 9, 10: no loop


def test_child_plans_unsupported_falls_back_to_the_plan(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.plans_enabled = False
    result = go(
        pytester,
        "import pytest\n@pytest.mark.testy(1156)\ndef test_a(): pass\n",
        "--testy-include-child-plans",
    )
    assert set(posted(server)) == {6156}
    result.stdout.fnmatch_lines(["*child plans not loaded*using plan 7 only*"])
    assert go(
        pytester, "def test_x(): pass\n", "--testy-include-child-plans", "--testy-strict"
    ).ret in (0, 5)


def test_child_plan_listing_ignoring_parent_filter_is_not_trusted(
    rsps: responses.RequestsMock,
) -> None:
    from pytest_testy.planload import plan_and_descendants

    rsps.add(
        responses.GET,
        f"{BASE}/api/v2/testplans/",
        json=[{"id": 8, "parent": 7}, {"id": 99, "parent": 55}, {"id": 98, "parent": None}],
    )
    rsps.add(responses.GET, f"{BASE}/api/v2/testplans/", json=[])
    ids = plan_and_descendants(TmsClient(BASE, token="t"), 1, 7, lambda _m: None)
    assert ids == [7, 8]


def test_tests_for_many_plans_are_chunked(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", json=[{"id": 1, "case": 1}])
    tests = TmsClient(BASE, token="t").get_tests(1, list(range(1, 121)))
    assert len(rsps.calls) == 3 and len(tests) == 1  # same row id in every chunk: de-duplicated
    first = rsps.calls[0].request.url
    assert "plan=1%2C2%2C3" in first and "last_status" not in first


ALLURE_CONFTEST = """
def pytest_addoption(parser):
    parser.addoption("--alluredir", dest="allure_report_dir", default=None)
"""


def test_allure_link_only_when_allure_is_active(
    pytester: pytest.Pytester,
    server: FakeServer,
    token_auth: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    pytester.makeconftest(ALLURE_CONFTEST)
    src = "import pytest\n@pytest.mark.testy(1156)\ndef test_a(): pass\n"
    go(pytester, src, "--testy-allure-url=https://ci/allure/{build}/")
    assert "Allure" not in server.state.results[0]["comment"]
    server.state.results.clear()
    go(pytester, src, "--testy-allure-url=https://ci/allure/{build}/", "--alluredir=out")
    assert "Allure: https://ci/allure/42/" in server.state.results[0]["comment"]
    server.state.results.clear()
    go(pytester, src, "--alluredir=out")  # no template, no link
    assert "Allure" not in server.state.results[0]["comment"]
    assert "allure" not in {m.split(".")[0] for m in sys.modules}  # never imported by us
