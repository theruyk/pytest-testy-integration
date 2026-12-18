"""A small client for the REAL TestY API, used to prepare data and to read back what was stored.

Deliberately independent of ``pytest_testy.client``: the tests must not trust the code they test.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import requests


class LiveError(AssertionError):
    pass


class LiveApi:
    def __init__(self, url: str, username: str, password: str) -> None:
        self.url = url.rstrip("/")
        self.username, self.password = username, password
        self.http = requests.Session()
        self.http.trust_env = False  # never route localhost through a proxy
        self._login()

    # -- transport -------------------------------------------------------------------------
    def _login(self) -> None:
        reply = self.http.post(
            f"{self.url}/api/token/",
            json={"username": self.username, "password": self.password},
            timeout=30,
        )
        if reply.status_code != 200:
            raise LiveError(f"cannot log in to {self.url}: HTTP {reply.status_code} {reply.text}")
        self.http.headers["Authorization"] = f"Bearer {reply.json()['access']}"

    def request(self, method: str, path: str, **kwargs: Any) -> requests.Response:
        url = path if path.startswith("http") else f"{self.url}{path}"
        reply = self.http.request(method, url, timeout=60, **kwargs)
        if reply.status_code == 401:
            self._login()
            reply = self.http.request(method, url, timeout=60, **kwargs)
        return reply

    def get(self, path: str, **params: Any) -> Any:
        reply = self.request("GET", path, params=params)
        if reply.status_code != 200:
            raise LiveError(f"GET {path}: HTTP {reply.status_code} {reply.text[:300]}")
        return reply.json()

    def post(self, path: str, body: dict[str, Any]) -> Any:
        reply = self.request("POST", path, json=body)
        if reply.status_code not in (200, 201):
            raise LiveError(f"POST {path}: HTTP {reply.status_code} {reply.text[:500]}")
        return reply.json()

    def list(self, path: str, **params: Any) -> list[dict[str, Any]]:
        """All rows of a list endpoint (a bare array or a paginated object)."""
        rows: list[dict[str, Any]] = []
        params = {"page_size": 200, **params}
        data = self.get(path, **params)
        while True:
            if isinstance(data, list):
                return rows + data
            rows += data["results"]
            nxt = (data.get("links") or {}).get("next") or data.get("next")
            if not nxt:
                return rows
            reply = self.request("GET", nxt)
            reply.raise_for_status()
            data = reply.json()

    def download(self, link: str) -> tuple[bytes, str]:
        reply = self.request("GET", link)
        if reply.status_code != 200:
            raise LiveError(f"GET {link}: HTTP {reply.status_code}")
        return reply.content, reply.headers.get("Content-Type", "")

    # -- credentials ------------------------------------------------------------------------
    def personal_token(self) -> str:
        """A new persistent API token (what ``TESTY_TOKEN`` holds)."""
        reply = requests.post(
            f"{self.url}/api/token/obtain/",
            json={"username": self.username, "password": self.password},
            timeout=30,
        )
        reply.raise_for_status()
        return str(reply.json()["token"])

    # -- data ---------------------------------------------------------------------------------
    def create_project(self, name: str) -> int:
        return int(self.post("/api/v2/projects/", {"name": name})["id"])

    def create_suite(self, project: int, name: str) -> int:
        return int(self.post("/api/v2/suites/", {"name": name, "project": project})["id"])

    def create_case(
        self, project: int, suite: int, name: str, steps: list[str] | None = None
    ) -> int:
        body: dict[str, Any] = {"name": name, "project": project, "suite": suite}
        if steps:
            body["is_steps"] = True
            body["steps"] = [
                {"name": step, "scenario": f"do {step}", "expected": "ok", "sort_order": i}
                for i, step in enumerate(steps, 1)
            ]
        else:
            body["scenario"] = "do it"
        return int(self.post("/api/v2/cases/", body)["id"])

    def create_plan(
        self, project: int, name: str, cases: list[int], parent: int | None = None
    ) -> int:
        start = datetime.now(timezone.utc)
        body: dict[str, Any] = {
            "name": name,
            "project": project,
            "started_at": start.isoformat(),
            "due_date": (start + timedelta(days=30)).isoformat(),
            "test_cases": cases,
        }
        if parent is not None:
            body["parent"] = parent
        reply = self.post("/api/v2/testplans/", body)
        return int((reply[0] if isinstance(reply, list) else reply)["id"])

    def add_required_result_attribute(self, project: int, name: str) -> None:
        self.post(
            "/api/v2/custom-attributes/",
            {
                "project": project,
                "name": name,
                "type": 0,
                "applied_to": {"testresult": {"is_required": True, "is_active": True}},
            },
        )

    def statuses(self, project: int) -> dict[str, int]:
        return {s["name"]: int(s["id"]) for s in self.list("/api/v2/statuses/", project=project)}

    def tests(self, project: int, plan: int | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"project": project}
        if plan is not None:
            params["plan"] = plan
        return self.list("/api/v2/tests/", **params)

    def post_result(self, project: int, test: int, status: int, comment: str = "") -> int:
        reply = self.post(
            f"/api/v2/results/?project={project}",
            {"test": test, "status": status, "comment": comment},
        )
        return int(reply["id"])

    def last_result_id(self, project: int) -> int:
        # The list's own ordering is not part of the contract: take the maximum.
        rows = self.list("/api/v2/results/", project=project)
        return max([int(r["id"]) for r in rows] + [0])

    def results_since(self, project: int, since: int) -> list[dict[str, Any]]:
        rows = self.list("/api/v2/results/", project=project)
        return sorted((r for r in rows if int(r["id"]) > since), key=lambda r: int(r["id"]))

    def runs(self, project: int) -> list[dict[str, Any]]:
        return self.list("/api/v2/testrun/", project=project)

    def create_run(self, project: int, name: str, tests: list[int] | None = None) -> int:
        body: dict[str, Any] = {"name": name, "project": project}
        if tests:
            body["included_tests"] = tests
        return int(self.post("/api/v2/testrun/", body)["id"])

    def run_tests(self, project: int, run_id: int) -> set[int]:
        """Ids of the tests that belong to a run."""
        return {
            int(t["id"])
            for t in self.tests(project)
            if run_id in {int(r["id"]) for r in t.get("test_runs") or []}
        }
