from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import pytest
import responses

from tests.fake_testy import FakeServer, FakeTesty

pytest_plugins = ["pytester"]

BASE = "https://testy.example.com"
# Deliberately different from the legacy ids so that name-based resolution is proven.
STATUS_IDS = {"Passed": 10, "Failed": 11, "Skipped": 12, "Broken": 13, "Blocked": 14, "Retest": 15}
ID_TO_STATUS = {v: k for k, v in STATUS_IDS.items()}
TOKEN = "tok-secret-123456"


CI_ENV = {
    "CI", "GITLAB_CI", "JENKINS_URL", "TEAMCITY_VERSION", "BUILD_URL", "BUILD_NUMBER", "BUILD_ID",
    "JOB_NAME", "JOB_ID", "BRANCH_NAME", "COMMIT_SHA", "BUILD_VCS_NUMBER", "CHANGE_BRANCH",
}  # fmt: skip
CI_PREFIXES = ("GITHUB_", "CI_", "GIT_", "TEAMCITY_")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if (
            name.startswith("TESTY_")
            or name == "PYTEST_DISABLE_PLUGIN_AUTOLOAD"
            or name in CI_ENV
            or name.startswith(CI_PREFIXES)
        ):
            monkeypatch.delenv(name)


@pytest.fixture
def testy_env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    env = {"TESTY_URL": BASE, "TESTY_PROJECT_ID": "1", "TESTY_TOKEN": TOKEN}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return env


@pytest.fixture
def rsps() -> Iterator[responses.RequestsMock]:
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        yield mock


class Api:
    """Mocked TestY: plan contents, statuses and a results endpoint."""

    def __init__(self, rsps: responses.RequestsMock) -> None:
        self.rsps = rsps
        self.test_to_case: dict[int, int] = {}

    def setup(
        self,
        cases: list[int],
        *,
        results_status: int = 201,
        statuses: list[dict[str, Any]] | None = None,
        rows: list[Any] | None = None,
    ) -> Api:
        self.test_to_case = {1000 + c: c for c in cases}
        self.rsps.add(
            responses.GET,
            f"{BASE}/api/v2/statuses/",
            json=statuses
            if statuses is not None
            else [{"id": i, "name": n, "type": 0} for n, i in STATUS_IDS.items()],
        )
        self.rsps.add(
            responses.GET,
            f"{BASE}/api/v2/tests/",
            json={
                "links": {"next": None, "previous": None},
                "count": len(cases),
                "results": rows
                if rows is not None
                else [{"id": 1000 + c, "case": c, "name": f"case {c}"} for c in cases],
            },
        )

        def results_cb(request: Any) -> tuple[int, dict[str, str], str]:
            body = json.loads(request.body)
            payload = {"id": 1, "status_text": ID_TO_STATUS.get(body["status"], "?")}
            return results_status, {}, json.dumps(payload)

        self.rsps.add_callback(
            responses.POST,
            f"{BASE}/api/v2/results/",
            callback=results_cb,
            content_type="application/json",
        )
        return self

    @property
    def posts(self) -> list[dict[str, Any]]:
        return [
            json.loads(c.request.body)
            for c in self.rsps.calls
            if c.request.method == "POST"
            and c.request.url.split("?")[0].endswith("/api/v2/results/")
        ]

    def status_by_case(self) -> dict[int, str]:
        """Case id -> status name; asserts at most one POST per case."""
        out: dict[int, str] = {}
        for body in self.posts:
            case = self.test_to_case[body["test"]]
            assert case not in out, f"case {case} was reported twice"
            out[case] = ID_TO_STATUS[body["status"]]
        return out

    def comment(self, case: int) -> str:
        (body,) = [b for b in self.posts if self.test_to_case[b["test"]] == case]
        return str(body["comment"])


@pytest.fixture
def api(rsps: responses.RequestsMock) -> Api:
    return Api(rsps)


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
