"""Fixtures for the opt-in end-to-end tests against a REAL TestY (``pytest -m live``).

They need a running TestY plus ``TESTY_LIVE_URL``, ``TESTY_LIVE_USERNAME`` and
``TESTY_LIVE_PASSWORD``; ``scripts/live-testy.sh up`` starts one (see CONTRIBUTING.md). Without
those variables every test here is skipped, so a plain ``pytest`` stays offline.

How the plugin is run: in-process through ``pytester`` (``runpytest``), the same way as the
offline tests. The sample project talks to the real server over HTTP either way, and in-process
runs let a test observe the plugin from the inside (hook order, ``-n 2`` controller state)
without losing coverage; xdist workers are real subprocesses regardless.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from string import Template
from typing import Any

import pytest

from tests.live.api import LiveApi

# Read once at import: the parent conftest scrubs TESTY_* from the environment around every test.
LIVE_URL = os.environ.get("TESTY_LIVE_URL", "")
LIVE_USER = os.environ.get("TESTY_LIVE_USERNAME", "")
LIVE_PASSWORD = os.environ.get("TESTY_LIVE_PASSWORD", "")
CONFIGURED = bool(LIVE_URL and LIVE_USER and LIVE_PASSWORD)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    here = os.path.dirname(__file__)
    for item in items:
        if str(item.path).startswith(here):
            item.add_marker(pytest.mark.live)


@pytest.fixture(autouse=True)
def _require_live_server() -> None:
    if not CONFIGURED:
        pytest.skip("live tests need TESTY_LIVE_URL, TESTY_LIVE_USERNAME and TESTY_LIVE_PASSWORD")


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")


@pytest.fixture(scope="session")
def api() -> LiveApi:
    if not CONFIGURED:
        pytest.skip("no live TestY configured")
    return LiveApi(LIVE_URL, LIVE_USER, LIVE_PASSWORD)


@pytest.fixture(scope="session")
def token(api: LiveApi) -> str:
    """A personal API token (``TESTY_TOKEN``), created once per session."""
    return api.personal_token()


# -- data ---------------------------------------------------------------------------------------
@dataclass
class Plan:
    """A plan of freshly created cases (so its ``last_status`` history is nobody else's)."""

    world: World
    plan: int
    cases: list[int]
    child_plan: int | None = None

    def test_of(self, case: int) -> int:
        return self.world.test_of(case, self.plan)


@dataclass
class World:
    """Everything a test module needs, created through the real API with unique names."""

    api: LiveApi
    tag: str
    project: int
    suite: int
    cases: dict[str, int]
    plan: int
    child_plan: int
    statuses: dict[str, int]
    _tests: dict[tuple[int, int], int] = field(default_factory=dict)

    def sub(self, source: str) -> str:
        """Fill ``$c1`` .. ``$c6``, ``$k1``, ``$k2``, ``$out``, ``$plan`` and ``$project``."""
        values: dict[str, Any] = {**self.cases, "plan": self.plan, "project": self.project}
        return Template(source).safe_substitute(values)

    def test_of(self, case: int, plan: int | None = None) -> int:
        """The id of the test that ``case`` has in ``plan`` (default: the main plan)."""
        plan = self.plan if plan is None else plan
        if (case, plan) not in self._tests:
            for row in self.api.tests(self.project, plan):
                self._tests[(int(row["case"]), plan)] = int(row["id"])
        return self._tests[(case, plan)]

    def fresh_plan(self, count: int = 3, *, steps: list[str] | None = None) -> Plan:
        """New cases and a new plan: for tests that depend on the result history."""
        name = f"{self.tag} fresh {uuid.uuid4().hex[:6]}"
        cases = [
            self.api.create_case(self.project, self.suite, f"{name} case {i}", steps)
            for i in range(count)
        ]
        return Plan(self, self.api.create_plan(self.project, name, cases), cases)

    def status_id(self, name: str) -> int:
        return self.statuses[name]


def build_world(api: LiveApi, label: str) -> World:
    tag = f"pyt {label} {uuid.uuid4().hex[:8]}"
    project = api.create_project(tag)
    suite = api.create_suite(project, "Main")
    steps = ["Login", "Open page", "Logout"]
    cases = {
        f"c{i}": api.create_case(project, suite, f"{tag} case {i}", steps if i in (5, 6) else None)
        for i in range(1, 7)
    }
    cases["k1"] = api.create_case(project, suite, f"{tag} child case 1")
    cases["k2"] = api.create_case(project, suite, f"{tag} child case 2")
    cases["out"] = api.create_case(project, suite, f"{tag} not in any plan")
    plan = api.create_plan(project, f"{tag} plan", [cases[f"c{i}"] for i in range(1, 7)])
    child = api.create_plan(project, f"{tag} child plan", [cases["k1"], cases["k2"]], parent=plan)
    return World(api, tag, project, suite, cases, plan, child, api.statuses(project))


@pytest.fixture(scope="module")
def world(api: LiveApi, request: pytest.FixtureRequest) -> World:
    """Per test module: a project, a suite, six cases (5 and 6 with steps), a plan with them,
    a child plan with two more cases, and one case that is in no plan."""
    return build_world(api, request.module.__name__.rsplit(".", 1)[-1].removeprefix("test_"))


@dataclass
class RequiredWorld:
    """A project whose results must carry the attribute ``build_owner``."""

    api: LiveApi
    project: int
    plan: int
    cases: list[int]
    attribute: str = "build_owner"


@pytest.fixture(scope="module")
def required_world(api: LiveApi, request: pytest.FixtureRequest) -> RequiredWorld:
    tag = f"pyt required {uuid.uuid4().hex[:8]}"
    project = api.create_project(tag)
    suite = api.create_suite(project, "Main")
    cases = [api.create_case(project, suite, f"{tag} case {i}") for i in (1, 2)]
    plan = api.create_plan(project, f"{tag} plan", cases)
    api.add_required_result_attribute(project, "build_owner")
    return RequiredWorld(api, project, plan, cases)


# -- running the plugin -----------------------------------------------------------------------------
@dataclass
class Stored:
    """A result as TestY stored it, plus the case it belongs to."""

    raw: dict[str, Any]
    case: int
    api: LiveApi

    def __getitem__(self, key: str) -> Any:
        return self.raw[key]

    @property
    def status(self) -> str:
        return str(self.raw["status_text"])

    @property
    def comment(self) -> str:
        return str(self.raw.get("comment") or "")

    @property
    def run(self) -> int | None:
        run = self.raw.get("test_run")
        return int(run["id"]) if run else None

    def files(self) -> dict[str, tuple[bytes, str]]:
        """Attachment name -> (content, content type), downloaded from TestY."""
        out: dict[str, tuple[bytes, str]] = {}
        for item in self.raw.get("attachments") or []:
            content, ctype = self.api.download(item["link"])
            out[str(item.get("filename") or item.get("name"))] = (content, ctype)
        return out


@dataclass
class Outcome:
    result: pytest.RunResult
    stored: list[Stored]

    def statuses(self) -> dict[int, str]:
        """Case id -> status name; asserts that no case was reported twice."""
        out: dict[int, str] = {}
        for item in self.stored:
            assert item.case not in out, f"case {item.case} was reported twice"
            out[item.case] = item.status
        return out

    def one(self, case: int) -> Stored:
        (item,) = [s for s in self.stored if s.case == case]
        return item

    @property
    def out(self) -> str:
        return self.result.stdout.str() + self.result.stderr.str()


class Live:
    """Runs a sample project against the live server and reads back what TestY stored."""

    def __init__(
        self,
        pytester: pytest.Pytester,
        world: World,
        monkeypatch: pytest.MonkeyPatch,
        token: str,
    ) -> None:
        self.pytester, self.world, self.monkeypatch, self.token = (
            pytester,
            world,
            monkeypatch,
            token,
        )
        self.api = world.api
        self.project = world.project

    def configure(self, auth: str = "token", project: int | None = None) -> None:
        env = self.monkeypatch
        env.setenv("TESTY_URL", LIVE_URL)
        env.setenv("TESTY_PROJECT_ID", str(self.project if project is None else project))
        for name in ("TESTY_TOKEN", "TESTY_USERNAME", "TESTY_PASSWORD"):
            env.delenv(name, raising=False)
        if auth == "token":
            env.setenv("TESTY_TOKEN", self.token)
        elif auth == "jwt":
            env.setenv("TESTY_USERNAME", LIVE_USER)
            env.setenv("TESTY_PASSWORD", LIVE_PASSWORD)

    def run(
        self,
        source: str,
        *args: str,
        plan: int | None = None,
        project: int | None = None,
        auth: str = "token",
        read_back: bool = True,
        **files: str,
    ) -> Outcome:
        """Write ``test_sample.py`` (``$c1`` etc. substituted), run it with ``--testy``."""
        self.configure(auth, project)
        project = self.project if project is None else project
        before = self.api.last_result_id(project)
        self.pytester.makepyfile(test_sample=self.world.sub(source))
        for name, text in files.items():
            self.pytester.makepyfile(**{name: self.world.sub(text)})
        plan = self.world.plan if plan is None else plan
        result = self.pytester.runpytest("--testy", f"--testy-plan={plan}", *args)
        return Outcome(result, self.stored_since(before, project) if read_back else [])

    def stored_since(self, before: int, project: int | None = None) -> list[Stored]:
        project = self.project if project is None else project
        rows = self.api.results_since(project, before)
        case_of = {int(t["id"]): int(t["case"]) for t in self.api.tests(project)}
        return [Stored(r, case_of[int(r["test"])], self.api) for r in rows]


@pytest.fixture
def live(
    pytester: pytest.Pytester, world: World, monkeypatch: pytest.MonkeyPatch, token: str
) -> Iterator[Live]:
    yield Live(pytester, world, monkeypatch, token)
