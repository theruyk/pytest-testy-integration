"""Report mode, execution_time, nested plans, Allure link and the new config options."""

from __future__ import annotations

import json

import pytest
import responses

from pytest_testy.client import ApiError, TmsClient
from pytest_testy.config import ConfigError, PluginConfig
from tests.conftest import BASE
from tests.test_config import ENV, FakeConfig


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
