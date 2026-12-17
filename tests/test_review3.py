"""Regression tests for review 3 and the live-TestY findings (M1-M4, minor items, nits)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import responses

from pytest_testy import config as config_module
from pytest_testy.client import ApiError, RequiredAttributesError, TmsClient
from pytest_testy.errors import is_auth_status
from tests.conftest import BASE


# -- M1: staged 400 retry ---------------------------------------------------------------------
def test_m1_required_attribute_is_reported_clearly_and_not_retried(
    rsps: responses.RequestsMock,
) -> None:
    rsps.add(
        responses.POST,
        f"{BASE}/api/v2/results/",
        status=400,
        json="Missing following required attributes: ['build_owner']",
    )
    with pytest.raises(RequiredAttributesError, match=r"requires result attributes build_owner"):
        TmsClient(BASE, token="t").post_result(1, 2, 3, "c", {"x": "1"}, {"execution_time": 5})
    assert len(rsps.calls) == 1  # dropping optional fields cannot help


def test_m1_per_row_rejection_is_not_remembered_but_schema_level_is(
    rsps: responses.RequestsMock,
) -> None:
    bad_step = {"steps_results": ["Invalid pk"]}
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", status=400, json=bad_step)
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", status=400, json={"attributes": ["no"]})
    rsps.add(
        responses.POST, f"{BASE}/api/v2/results/", json={"id": 1}
    )  # result 1: steps+attrs gone
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", json={"id": 2})  # result 2
    client = TmsClient(BASE, token="t")
    extra = {"steps_results": [{"step": 1, "status": 2}]}
    client.post_result(1, 1, 2, "a", {"k": "v"}, dict(extra))
    client.post_result(1, 2, 2, "b", {"k": "v"}, dict(extra))
    last = json.loads(rsps.calls[-1].request.body)
    assert "attributes" not in last  # remembered: the server refused attributes outright
    assert "steps_results" in last  # a bad step id in one result must not poison the next


def test_m1_free_text_error_naming_a_field_drops_that_field(rsps: responses.RequestsMock) -> None:
    rsps.add(
        responses.POST,
        f"{BASE}/api/v2/results/",
        status=400,
        json={"non_field_errors": ["execution_time is not allowed"]},
    )
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", json={"id": 1})
    TmsClient(BASE, token="t").post_result(1, 2, 3, "c", None, {"execution_time": 5})
    assert "execution_time" not in json.loads(rsps.calls[-1].request.body)


# -- M2: error classification -------------------------------------------------------------------
@pytest.mark.parametrize(
    ("code", "path", "auth"),
    [
        (401, "/api/v2/testrun/", True),
        (401, "/api/v2/cases/1/", True),
        (403, "/api/v2/results/", True),
        (403, "/testy/api/v2/tests/", True),
        (403, "/api/v2/testrun/", False),
        (403, "/api/v2/attachments/", False),
        (403, "/api/v2/testplans/", False),
        (403, "/api/v2/cases/5/", False),
        (404, "/api/v2/results/", False),
    ],
)
def test_m2_classifier_table(code: int, path: str, auth: bool) -> None:
    assert is_auth_status(code, path) is auth


# -- M4: temp dir ownership -----------------------------------------------------------------------------


# -- minor 2: run ids ----------------------------------------------------------------------------------------------


def test_minor2_extended_run_is_not_reported_as_created() -> None:
    from pytest_testy.runs import ensure_run_by_name

    class Client:
        def list_testruns(self, project_id: int) -> Any:
            runs = type("Runs", (list,), {"error": "page 2 failed"})()
            return runs

        def create_testrun(self, body: dict[str, Any]) -> dict[str, Any]:
            if not body.get("add_to_existing_run"):
                raise ApiError("conflict", 400)
            return {"id": 12}

    info, warning = ensure_run_by_name(Client(), 1, "n", [1])  # type: ignore[arg-type]
    assert info.run_id == 12 and info.created is False and "incomplete" in (warning or "")


# -- minor 3: .env scope ---------------------------------------------------------------------------------------------
def test_minor3_dotenv_scope_under_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    project = home / "work" / "proj"
    project.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    (home / ".env").write_text("X=1\n")
    (home / "work" / ".env").write_text("X=2\n")
    # no VCS root: only the start directory itself
    assert config_module._project_dirs(project) == [project]
    # a VCS root below $HOME is honoured, $HOME itself and above are never included
    (home / "work" / ".git").mkdir()
    assert config_module._project_dirs(project) == [project, home / "work"]
    (home / "work" / ".git").rmdir()
    (home / ".git").mkdir()
    assert config_module._project_dirs(project) == [project]
    assert config_module._project_dirs(home) == []


# -- nits ------------------------------------------------------------------------------------------------------------------------------


def test_nit_readme_documents_provider_and_exit_code() -> None:
    text = (Path(__file__).parent.parent / "README.md").read_text()
    assert text.count("{provider}") >= 2 and "code 5" in text and "кодом 5" in text
