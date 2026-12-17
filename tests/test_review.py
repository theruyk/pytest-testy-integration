"""Regression tests for the code-review findings."""

from __future__ import annotations

import builtins
import sys
import types
from pathlib import Path
from typing import Any

import pytest
import requests
import responses

from pytest_testy.plugin import ResultsPlugin
from pytest_testy.status import StatusResolver
from tests.conftest import BASE, TOKEN, Api
from tests.fake_testy import FakeServer, FakeTesty

ARGS = ("--testy", "--testy-plan=7")
ONE = "import pytest\n@pytest.mark.testy(1)\ndef test_a(): pass\n"
LEGACY_FILE = Path(__file__).parent / "data" / "legacy_testy_plugin_1x.py"


# -- B2: localized / renamed statuses -------------------------------------------------
RU = [
    {"id": 1, "name": "Провален"},
    {"id": 2, "name": "Пройден"},
    {"id": 3, "name": "Пропущен"},
    {"id": 4, "name": "Сломан"},
]


def test_resolve_map_uses_legacy_id_for_missing_default_names() -> None:
    resolver = StatusResolver({r["name"]: r["id"] for r in RU})  # type: ignore[misc]
    ids, notes = resolver.resolve_map(
        {"passed": "Passed", "failed": "Failed", "error": "Broken", "skipped": "Skipped"}, {}
    )
    assert ids == {"passed": 2, "failed": 1, "error": 4, "skipped": 3}
    assert len(notes) == 4 and "legacy id" in notes[0]


def test_resolve_map_unresolvable_default_is_none_and_explicit_must_exist() -> None:
    resolver = StatusResolver({"Foo": 99})
    ids, notes = resolver.resolve_map({"passed": "Passed"}, {})
    assert ids == {"passed": None} and "no TestY status" in notes[0]
    with pytest.raises(ValueError, match="Nope"):
        resolver.resolve_map({"passed": "Nope"}, {"passed": "Nope"})


def test_localized_statuses_do_not_disable_reporting(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1], statuses=RU)
    pytester.makepyfile(test_m=ONE)
    result = pytester.runpytest(*ARGS)
    assert [b["status"] for b in api.posts] == [2]
    result.stdout.fnmatch_lines(["warning: status 'Passed' not found by name; using legacy id 2"])


def test_explicit_status_name_that_does_not_exist_disables(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.setup([1], statuses=RU)
    monkeypatch.setenv("TESTY_STATUS_MAP", "passed=Fantastic")
    pytester.makepyfile(test_m=ONE)
    result = pytester.runpytest(*ARGS)
    assert api.posts == [] and result.ret == 0
    result.stdout.fnmatch_lines(["*Fantastic*reporting disabled*"])


# -- B3: unexpected shapes / exceptions never break the run ------------------------------
def test_case_may_be_an_object_with_id(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1], rows=[{"id": 1001, "case": {"id": 1, "name": "x"}}])
    pytester.makepyfile(test_m=ONE)
    pytester.runpytest(*ARGS)
    assert [b["test"] for b in api.posts] == [1001]


def test_malformed_plan_rows_are_ignored_with_note(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup(
        [1], rows=[{"id": 1, "case": [1]}, {"id": "x", "case": 1}, "junk", {"id": 1001, "case": 1}]
    )
    pytester.makepyfile(test_m=ONE)
    result = pytester.runpytest(*ARGS)
    assert result.ret == 0 and [b["test"] for b in api.posts] == [1001]
    result.stdout.fnmatch_lines(["*unexpected shape and were ignored*"])


def test_unexpected_exception_in_setup_is_not_an_internalerror(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.setup([1])

    def boom(*_: Any, **__: Any) -> None:
        raise TypeError("surprise")

    monkeypatch.setattr("pytest_testy.client.TmsClient.get_tests", boom)
    pytester.makepyfile(test_m=ONE)
    result = pytester.runpytest(*ARGS)
    assert result.ret == 0
    result.stdout.fnmatch_lines(["*TypeError*surprise*reporting disabled*"])
    monkeypatch.setattr("pytest_testy.client.TmsClient.get_tests", boom)
    assert pytester.runpytest(*ARGS, "--testy-strict").ret == 4


def test_unexpected_exception_while_sending_keeps_exit_code(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.setup([1])

    def boom(*_: Any, **__: Any) -> None:
        raise RuntimeError("kaboom")

    monkeypatch.setattr("pytest_testy.client.TmsClient.post_result", boom)
    pytester.makepyfile(test_m=ONE)
    result = pytester.runpytest(*ARGS)
    assert result.ret == 0
    result.stdout.fnmatch_lines(["*RuntimeError*kaboom*"])
    assert pytester.runpytest(*ARGS, "--testy-strict").ret == 1


# -- M2/M3: 403 expiry, warnings visible without log_cli ------------------------------------
def test_jwt_403_on_expiry_refreshes(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer(FakeTesty()).start()
    try:
        server.state.expire_access_after = 2
        server.state.expire_status = 403
        for k, v in {
            "NO_PROXY": "127.0.0.1",
            "TESTY_URL": server.url,
            "TESTY_PROJECT_ID": "1",
            "TESTY_USERNAME": "user",
            "TESTY_PASSWORD": "pass",
        }.items():
            monkeypatch.setenv(k, v)
        pytester.makepyfile(
            test_m="import pytest\n@pytest.mark.testy(1156)\ndef test_a(): pass\n"
            "@pytest.mark.testy(1157)\ndef test_b(): pass\n"
        )
        pytester.runpytest(*ARGS)
        assert {r["test"] for r in server.state.results} == {6156, 6157}
        assert server.state.count("POST", "/api/token/refresh/") >= 1
    finally:
        server.stop()


def test_notes_are_deduplicated_and_capped() -> None:
    plugin = ResultsPlugin(types.SimpleNamespace(workerinput={}))  # type: ignore[arg-type]
    for i in range(30):
        plugin.note(f"problem {i % 20}")
    assert len(plugin.notes) == 15 and plugin.suppressed == 5
    plugin.note("problem 0")
    assert plugin.suppressed == 5


def test_send_failure_reasons_are_shown_once(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1, 2, 3], results_status=500)
    src = "import pytest\n" + "".join(
        f"@pytest.mark.testy({i})\ndef test_{i}(): pass\n" for i in (1, 2, 3)
    )
    pytester.makepyfile(test_m=src)
    result = pytester.runpytest(*ARGS)
    assert result.stdout.str().count("failed to send results") == 1
    result.stdout.fnmatch_lines(["*results sent: 0, failed: 3*"])


# -- M4: unreachable server ------------------------------------------------------------------
def test_unreachable_server_aborts_after_first_connection_error(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1, 2, 3])
    api.rsps.remove(responses.POST, f"{BASE}/api/v2/results/")
    api.rsps.add(
        responses.POST, f"{BASE}/api/v2/results/", body=requests.ConnectionError("refused")
    )
    src = "import pytest\n" + "".join(
        f"@pytest.mark.testy({i})\ndef test_{i}(): pass\n" for i in (1, 2, 3)
    )
    pytester.makepyfile(test_m=src)
    result = pytester.runpytest(*ARGS)
    assert result.ret == 0
    posts = [c for c in api.rsps.calls if c.request.method == "POST"]
    assert len(posts) == 1
    result.stdout.fnmatch_lines(
        ["warning: TestY is unreachable*", "*not sent (connection/auth failure): 2*"]
    )
    assert pytester.runpytest(*ARGS, "--testy-strict").ret == 1


# -- M5: migration from a copied 1.x plugin --------------------------------------------------------
@pytest.fixture
def old_copy(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delitem(sys.modules, "testy_plugin", raising=False)
    pytester.makepyfile(testy_plugin=LEGACY_FILE.read_text())


def test_old_copy_with_pytest_plugins_gives_clear_error(
    pytester: pytest.Pytester, old_copy: None, testy_env: dict[str, str]
) -> None:
    pytester.makeconftest('pytest_plugins = ["testy_plugin"]\n')
    pytester.makepyfile(test_m=ONE)
    result = pytester.runpytest(*ARGS)
    assert result.ret == 4
    output = result.stdout.str() + result.stderr.str()
    assert "delete that file" in output and "INTERNALERROR" not in output


def test_old_copy_shadowing_the_import_warns(
    pytester: pytest.Pytester, old_copy: None, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1])
    pytester.makepyfile(test_m="from testy_plugin import testy\n@testy.id(1)\ndef test_a(): pass\n")
    result = pytester.runpytest(*ARGS)
    result.stdout.fnmatch_lines(["warning: a copied 1.x testy_plugin.py*Delete that file*"])
    assert api.posts == []


# -- M6: .env discovery -------------------------------------------------------------------------------
def test_dotenv_is_found_in_a_parent_directory(pytester: pytest.Pytester, api: Api) -> None:
    api.setup([1])
    repo = pytester.mkdir("repo")  # HOME is pytester.path: the project lives in a repo below it
    (repo / ".git").mkdir()
    (repo / ".env").write_text(f"TESTY_URL={BASE}\nTESTY_PROJECT_ID=1\nTESTY_TOKEN={TOKEN}\n")
    project = repo / "proj"
    project.mkdir()
    (project / "pytest.ini").write_text("[pytest]\n")
    (project / "test_m.py").write_text(ONE)
    pytester.runpytest(str(project), *ARGS)
    assert [b["test"] for b in api.posts] == [1001]


def test_missing_url_message_lists_dotenv_search(pytester: pytest.Pytester) -> None:
    pytester.makepyfile(test_m=ONE)
    result = pytester.runpytest(*ARGS)
    result.stdout.fnmatch_lines(["*TESTY_URL*.env: none found searching upward from*"])


# -- M7: incremental flush ------------------------------------------------------------------------
def test_results_are_sent_as_soon_as_a_case_is_complete(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = FakeServer(FakeTesty()).start()
    try:
        for k, v in {
            "NO_PROXY": "127.0.0.1",
            "TESTY_URL": server.url,
            "TESTY_PROJECT_ID": "1",
            "TESTY_TOKEN": server.state.api_token,
        }.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setattr(builtins, "_fake_state", server.state, raising=False)
        pytester.makepyfile(
            test_m="""
            import builtins, pytest

            def sent():
                return [r["test"] for r in builtins._fake_state.results]

            @pytest.mark.testy(1156)
            def test_a1():
                assert sent() == []

            @pytest.mark.testy(1157)
            def test_b():
                assert sent() == []          # case 1156 still has a pending test

            @pytest.mark.testy(1156)
            def test_a2():
                assert sent() == [6157]      # case 1157 was flushed right after test_b

            def test_after():
                assert sorted(sent()) == [6156, 6157]
            """
        )
        result = pytester.runpytest(*ARGS)
        assert result.ret == 0
        assert sorted(r["test"] for r in server.state.results) == [6156, 6157]
    finally:
        server.stop()


# -- minors -------------------------------------------------------------------------------------
def test_nodeids_in_attributes_are_redacted(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1])
    pytester.makepyfile(
        test_m=f'import pytest\n@pytest.mark.testy(1)\n@pytest.mark.parametrize("v", ["{TOKEN}"])\ndef test_a(v): pass\n'
    )
    pytester.runpytest(*ARGS)
    (body,) = api.posts
    assert TOKEN not in str(body) and "***" in body["attributes"]["pytest_nodeids"][0]


def test_interrupted_case_with_unrun_siblings_is_not_reported_green(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1, 2])
    pytester.makepyfile(
        test_m="""
        import pytest
        @pytest.mark.testy(1)
        def test_a1(): pass
        @pytest.mark.testy(2)
        def test_b(): assert False
        @pytest.mark.testy(1)
        def test_a2(): assert False
        """
    )
    result = pytester.runpytest(*ARGS, "-x")
    assert api.status_by_case() == {2: "Failed"}
    result.stdout.fnmatch_lines(["*case 1: only 1 of 2 linked tests ran; not reported*"])


def test_interrupted_failed_case_is_reported_with_note(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1])
    pytester.makepyfile(
        test_m="""
        import pytest
        @pytest.mark.testy(1)
        def test_a1(): assert False
        @pytest.mark.testy(1)
        def test_a2(): pass
        """
    )
    pytester.runpytest(*ARGS, "-x")
    assert api.status_by_case() == {1: "Failed"}
    assert "1 of 2 linked tests did not run" in api.comment(1)


@pytest.mark.parametrize("flag", ["--collect-only", "--fixtures", "--setup-plan", "--setup-only"])
def test_non_running_modes_make_no_http_calls(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, flag: str
) -> None:
    pytester.makepyfile(test_m=ONE)
    assert pytester.runpytest(*ARGS, flag).ret == 0
    assert len(rsps.calls) == 0


def test_no_linked_tests_means_no_http_calls(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock
) -> None:
    pytester.makepyfile(test_m="def test_a(): pass\n")
    assert pytester.runpytest(*ARGS).ret == 0
    assert len(rsps.calls) == 0


FLAKY = """
import pathlib, pytest

def bump(name):
    p = pathlib.Path(__file__).with_name(name)
    n = int(p.read_text()) if p.exists() else 0
    p.write_text(str(n + 1))
    return n

@pytest.fixture
def flaky_setup():
    if bump("setups") == 1:
        raise RuntimeError("setup broke on 2nd attempt")

@pytest.mark.testy(1)
def test_passes_on_rerun():
    assert bump("calls") >= 1, "first attempt fails"

@pytest.mark.testy(2)
def test_call_then_setup(flaky_setup):
    assert False, "call failed on 1st attempt"
"""


def test_reruns_use_only_the_final_attempt(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    pytest.importorskip("pytest_rerunfailures")
    api.setup([1, 2])
    pytester.makepyfile(test_m=FLAKY)
    pytester.runpytest(*ARGS, "--reruns", "1")
    assert api.status_by_case() == {1: "Passed", 2: "Broken"}
    assert "first attempt fails" not in api.comment(1)
    assert "call failed on 1st attempt" not in api.comment(2)


def test_node_record_ignores_rerun_reports_and_stale_details() -> None:
    from pytest_testy.results import NodeRecord

    def rep(when: str, outcome: str, **kw: Any) -> Any:
        return types.SimpleNamespace(
            when=when,
            outcome=outcome,
            passed=outcome == "passed",
            failed=outcome == "failed",
            skipped=outcome == "skipped",
            duration=0.1,
            longreprtext=kw.get("text", ""),
            longrepr=kw.get("text", ""),
        )

    record = NodeRecord("t", (1,))
    record.add(rep("call", "failed", text="boom"))
    assert record.details["call"] == "boom"
    record.reset()
    record.add(rep("setup", "passed"))
    record.add(rep("call", "passed"))
    assert record.details == {} and record.key == "passed" and record.duration == pytest.approx(0.2)
