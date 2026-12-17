"""Regression tests for review 3 and the live-TestY findings (M1-M4, minor items, nits)."""

from __future__ import annotations

import glob
import json
import os
import tempfile
from pathlib import Path
from typing import Any

import pytest
import responses

from pytest_testy import config as config_module
from pytest_testy.client import ApiError, ReadTimeout, RequiredAttributesError, TmsClient
from pytest_testy.errors import is_auth_status
from tests.conftest import BASE
from tests.fake_testy import FakeServer
from tests.helpers import go, posted

THREE = "import pytest\n" + "".join(
    f"@pytest.mark.testy({c})\ndef test_{c}(): assert {c != 1157}\n" for c in (1156, 1157, 1158)
)
ONE = "import pytest\n@pytest.mark.testy(1156)\ndef test_a(): pass\n"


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


@pytest.mark.parametrize(
    ("method", "path", "args", "needle"),
    [
        ("POST", "/api/v2/testrun/", ("--testy-run-name=n",), "test run not set up"),
        ("POST", "/api/v2/attachments/", ("--testy-attach=all",), "no permission to upload"),
        ("GET", "/api/v2/testplans/", ("--testy-include-child-plans",), "child plans not loaded"),
    ],
)
def test_m2_403_on_optional_endpoint_keeps_reporting(
    pytester: pytest.Pytester,
    server: FakeServer,
    token_auth: None,
    method: str,
    path: str,
    args: tuple[str, ...],
    needle: str,
) -> None:
    server.state.force[(method, path)] = 403
    result = go(pytester, THREE, *args)
    assert set(posted(server)) == {6156, 6157, 6158}
    result.stdout.fnmatch_lines([f"*{needle}*"])
    assert "reporting disabled" not in result.stdout.str()


def test_m2_403_on_case_endpoint_keeps_reporting(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.force[("GET", "/api/v2/cases/")] = 403
    src = (
        "import pytest\nfrom pytest_testy import testy\n@pytest.mark.testy(1156)\n"
        "def test_a():\n    with testy.step('Login'): pass\n"
    )
    result = go(pytester, src, "--testy-steps")
    assert set(posted(server)) == {6156}
    result.stdout.fnmatch_lines(["*cannot read the case*"])


def test_m2_403_on_results_is_an_auth_failure_and_401_anywhere_too(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.force[("POST", "/api/v2/results/")] = 403
    result = go(pytester, THREE)
    result.stdout.fnmatch_lines(["*authentication failed while sending results*"])
    assert server.state.results == []
    server.state.force.clear()
    server.state.force[("POST", "/api/v2/testrun/")] = 401
    result = go(pytester, THREE, "--testy-run-name=n")
    assert server.state.results == [] and "reporting disabled" in result.stdout.str()


# -- M3: upload timeouts ----------------------------------------------------------------------------
def test_m3_upload_read_timeouts_never_trip_the_result_breaker(
    pytester: pytest.Pytester,
    server: FakeServer,
    token_auth: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"n": 0}

    def hang(self: TmsClient, *args: Any, **kwargs: Any) -> list[int]:
        calls["n"] += 1
        raise ReadTimeout("POST /api/v2/attachments/: ReadTimeout: slow")

    monkeypatch.setattr(TmsClient, "upload_attachment", hang)
    result = go(pytester, THREE, "--testy-attach=all")
    assert set(posted(server)) == {6156, 6157, 6158}  # every result still sent, without files
    assert calls["n"] == 1  # attachments were disabled after the first timeout
    result.stdout.fnmatch_lines(["*attachments disabled*results are sent without attachments*"])
    assert "unreachable" not in result.stdout.str()


# -- M4: temp dir ownership -----------------------------------------------------------------------------
def temp_dirs() -> set[str]:
    return set(glob.glob(os.path.join(tempfile.gettempdir(), "testy-attach-*")))


ATTACHING = """
import pytest

@pytest.mark.testy(1156)
def test_a(testy_attach):
    testy_attach(b"bytes-from-worker", name="w.bin")
"""


def test_m4_xdist_temp_files_are_removed_even_when_reporting_is_disabled(
    pytester: pytest.Pytester,
    server: FakeServer,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("xdist")
    monkeypatch.setenv("TESTY_TOKEN", "wrong-token-1234")  # lazy login fails after workers ran
    before = temp_dirs()
    go(pytester, ATTACHING, "-n", "2", "--testy-attach=all")
    assert temp_dirs() == before


def test_m4_rerun_attempts_do_not_leak_temp_copies(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    pytest.importorskip("pytest_rerunfailures")
    src = """
import pytest, pathlib
C = pathlib.Path(__file__).with_name("cnt")

@pytest.mark.testy(1156)
def test_flaky(testy_attach):
    testy_attach(b"attempt", name="a.bin")
    n = int(C.read_text()) if C.exists() else 0
    C.write_text(str(n + 1))
    assert n >= 2
"""
    before = temp_dirs()
    go(pytester, src, "--reruns", "2", "--testy-attach=all")
    assert temp_dirs() == before
    assert [a["name"] for a in server.state.attachments].count("a.bin") == 1


def test_m4_workers_use_the_controllers_directory(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    pytest.importorskip("xdist")
    before = temp_dirs()
    go(pytester, ATTACHING, "-n", "2", "--testy-attach=all")
    assert {a["name"] for a in server.state.attachments} >= {"w.bin"}
    assert temp_dirs() == before


# -- minor 1: non-finite numbers ----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "env",
    [
        {"TESTY_ATTACH_MAX_MB": "nan"},
        {"TESTY_ATTACH_MAX_MB": "inf"},
        {"TESTY_ATTACH_MAX_MB": "1e999"},
        {"TESTY_TIMEOUT": "nan"},
        {"TESTY_TIMEOUT": "inf"},
    ],
)
def test_minor1_non_finite_numbers_disable_with_a_note_never_crash(
    pytester: pytest.Pytester,
    server: FakeServer,
    token_auth: None,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    result = go(pytester, ONE)
    out = result.stdout.str() + result.stderr.str()
    assert result.ret == 0 and "INTERNALERROR" not in out and "Traceback" not in out
    assert "must be a positive number" in out and "reporting disabled" in out
    assert server.state.results == []


# -- minor 2: run ids ----------------------------------------------------------------------------------------------
def test_minor2_run_of_another_project_is_refused(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.runs = [{"id": 77, "name": "Other", "project": 5, "tests": set()}]
    result = go(pytester, ONE, "--testy-run-id=77")
    result.stdout.fnmatch_lines(["*run 77 belongs to project 5*without run_id*"])
    assert all("run_id" not in r for r in server.state.results) and server.state.results
    assert server.state.runs[0]["tests"] == set()  # nothing was added to the foreign run
    assert go(pytester, ONE, "--testy-run-id=77", "--testy-strict").ret == 4


def test_minor2_missing_run_vs_missing_endpoint(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    result = go(pytester, ONE, "--testy-run-id=999")
    result.stdout.fnmatch_lines(["*run 999 not found*"])
    assert "older than 2.2" not in result.stdout.str()
    server.state.testruns_enabled = False
    result = go(pytester, ONE, "--testy-run-id=999")
    result.stdout.fnmatch_lines(["*older than 2.2*"])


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


# -- minor 4: collect-only ----------------------------------------------------------------------------------------------
def test_minor4_collect_only_creates_no_run(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    result = go(pytester, ONE, "--collect-only", "--testy-only-plan", "--testy-run-name=n")
    assert result.ret == 0
    assert server.state.runs == [] and server.state.count("POST", "/api/v2/testrun/") == 0
    assert server.state.results == []


# -- minor 5: nothing to rerun --------------------------------------------------------------------------------------------
def test_minor5_rerun_failed_with_nothing_failed_explains_exit_5(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.last_status = {1156: 2, 1157: 2, 1158: 2}
    result = go(pytester, THREE, "--testy-rerun-failed")
    assert result.ret == 5
    result.stdout.fnmatch_lines(["*no failed cases in plan; 3 tests deselected*code 5*"])


# -- minor 6: shim fixture ---------------------------------------------------------------------------------------------------
def test_minor6_testy_attach_fixture_is_available_via_the_shim(
    pytester: pytest.Pytester,
    server: FakeServer,
    token_auth: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    pytester.makeconftest('pytest_plugins = ["testy_plugin"]\n')
    src = (
        "import pytest\n@pytest.mark.testy(1156)\n"
        "def test_a(testy_attach):\n    testy_attach(b'x', name='s.bin')\n"
    )
    result = go(pytester, src, "--testy-attach=all")
    assert result.ret == 0
    assert "s.bin" in {a["name"] for a in server.state.attachments}


# -- minor 7: redaction of any text -----------------------------------------------------------------------------------------------
def test_minor7_any_utf8_attachment_is_redacted_binary_is_untouched(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    secret = server.state.api_token
    src = f"""
import pytest

@pytest.mark.testy(1156)
def test_a(testy_attach):
    testy_attach(b'{{"auth": "{secret}"}}', name="trace.har")
    testy_attach(b"k: {secret}", name="conf.yaml")
    testy_attach(b"TOKEN={secret}", name=".env")
    testy_attach(b"nameless {secret}")
    testy_attach(b"\\x89PNG\\x00{secret}\\xff", name="img.png", mime="image/png")
"""
    go(pytester, src, "--testy-attach=all")
    files = {a["name"]: a["content"] for a in server.state.attachments}
    for name in ("trace.har", "conf.yaml", ".env", "attachment.bin"):
        assert secret.encode() not in files[name] and b"***" in files[name], name
    assert secret.encode() in files["img.png"]  # binary: left byte-exact


# -- minor 8: explicit attachments on passed cases ------------------------------------------------------------------------------------
def test_minor8_user_files_are_uploaded_on_passed_cases_in_failed_mode(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    src = (
        "import pytest\n@pytest.mark.testy(1156)\n"
        "def test_ok(testy_attach):\n    testy_attach(b'evidence', name='proof.txt')\n"
        "@pytest.mark.testy(1157)\ndef test_ok2(): pass\n"
    )
    go(pytester, src, "--testy-attach=failed")
    names = {a["name"] for a in server.state.attachments}
    assert names == {"proof.txt"}  # no auto failure report for passed cases
    assert "attachments" in posted(server)[6156] and "attachments" not in posted(server)[6157]
    server.state.attachments.clear()
    server.state.results.clear()
    go(pytester, src, "--testy-attach=none")
    assert server.state.attachments == []


# -- nits ------------------------------------------------------------------------------------------------------------------------------
def test_nit_run_name_is_redacted(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    go(pytester, ONE, f"--testy-run-name=run-{server.state.api_token}")
    assert server.state.api_token not in server.state.runs[0]["name"]
    assert server.state.runs[0]["name"] == "run-***"


def test_nit_strict_message_does_not_claim_all_tests_run(
    pytester: pytest.Pytester, server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESTY_TOKEN", "wrong-token-1234")
    result = go(pytester, ONE, "--testy-only-plan", "--testy-strict")
    assert result.ret == 4 and "running all tests" not in result.stderr.str()


def test_nit_xfail_inside_a_step_is_recorded_as_skipped(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    src = (
        "import pytest\nfrom pytest_testy import testy\n@pytest.mark.testy(1156)\n"
        "def test_a():\n    with testy.step('Known'):\n        pytest.xfail('bug')\n"
    )
    go(pytester, src)
    assert "step Known: skipped" in posted(server)[6156]["comment"]


def test_nit_readme_documents_provider_and_exit_code() -> None:
    text = (Path(__file__).parent.parent / "README.md").read_text()
    assert text.count("{provider}") >= 2 and "code 5" in text and "кодом 5" in text
