"""Find or create a TestY test run (TestY >= 2.2) and make sure it contains the plan's tests."""

from __future__ import annotations

from dataclasses import dataclass

from pytest_testy.client import ApiError, TmsClient


@dataclass
class RunInfo:
    run_id: int
    name: str
    created: bool = False


def _as_id(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _include(
    client: TmsClient, project_id: int, name: str, test_ids: list[int]
) -> dict[str, object]:
    """Add tests to the existing run called ``name`` (a result is only linked to a run that
    contains its test: otherwise TestY silently leaves it unattached)."""
    return client.create_testrun(
        {
            "name": name,
            "project": project_id,
            "included_tests": test_ids,
            "add_to_existing_run": True,
        }
    )


def ensure_run_by_name(
    client: TmsClient, project_id: int, name: str, test_ids: list[int]
) -> tuple[RunInfo, str | None]:
    """Returns the run and an optional warning (e.g. a partially loaded run list)."""
    runs = client.list_testruns(project_id)
    warning = f"test run list incomplete ({runs.error})" if runs.error else None
    for row in runs:
        if row.get("name") == name and _as_id(row.get("id")) is not None:
            found = int(row["id"])
            if test_ids:
                _include(client, project_id, name, test_ids)
            return RunInfo(found, name), warning
    body: dict[str, object] = {"name": name, "project": project_id}
    if test_ids:
        body["included_tests"] = test_ids
    try:
        reply = client.create_testrun(body)
    except ApiError as exc:
        if exc.status_code != 400 or not runs.error:
            raise
        # The run list was cut short, so the name may exist after all: extend it instead.
        reply = _include(client, project_id, name, test_ids)
        created = False  # it existed after all: we only extended it
    else:
        created = True
    run_id = _as_id(reply.get("id"))
    if run_id is None:
        raise ApiError("POST /api/v2/testrun/: response has no run id")
    return RunInfo(run_id, name, created=created), warning


class RunUnusable(Exception):
    """The requested run id cannot be used (does not exist / belongs to another project)."""


def use_run_by_id(
    client: TmsClient, project_id: int, run_id: int, test_ids: list[int]
) -> tuple[RunInfo, str | None]:
    try:
        run = client.get_testrun(run_id)
    except ApiError as exc:
        if exc.status_code != 404:
            raise
        # 404 on one run is "no such run"; 404 on the list endpoint too means "no test runs here".
        client.list_testruns_page(project_id)  # raises its own 404 if the endpoint is missing
        raise RunUnusable(f"run {run_id} not found") from None
    owner = run.get("project")
    if isinstance(owner, dict):
        owner = owner.get("id")
    if isinstance(owner, int) and owner != project_id:
        raise RunUnusable(f"run {run_id} belongs to project {owner}, not {project_id}")
    name = run.get("name")
    if not isinstance(name, str) or not name:
        return RunInfo(run_id, ""), "run has no name; the plan's tests were not added to it"
    if test_ids:
        _include(client, project_id, name, test_ids)
    return RunInfo(run_id, name), None
