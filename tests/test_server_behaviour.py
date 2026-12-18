"""Server behaviour that a real TestY cannot be made to show on demand.

These scenarios used to run against a fake HTTP server. They are plain ``responses`` mocks now:
failures (500/429/timeouts), expiring tokens, proxy-style pagination links, endpoints that an
older TestY does not have, and rejections that depend on server configuration. Everything a
real server can do is covered by ``tests/live`` instead.
"""

from __future__ import annotations

import builtins
import json
from collections.abc import Callable
from typing import Any

import pytest
import requests
import responses

from pytest_testy.client import ReadTimeout, TmsClient
from tests.conftest import BASE, STATUS_IDS, Api
from tests.helpers import go

TESTS_URL = f"{BASE}/api/v2/tests/"
RESULTS_URL = f"{BASE}/api/v2/results/"
ATTACH_URL = f"{BASE}/api/v2/attachments/"
RUN_URL = f"{BASE}/api/v2/testrun/"
PLANS_URL = f"{BASE}/api/v2/testplans/"

ONE = "import pytest\n@pytest.mark.testy(1156)\ndef test_a(): pass\n"
THREE = "import pytest\n" + "".join(
    f"@pytest.mark.testy({c})\ndef test_{c}(): assert {c != 1157}\n" for c in (1156, 1157, 1158)
)
CASES = [1156, 1157, 1158]
# Test ids made by ``Api.setup``: 1000 + case id.
T = {c: 1000 + c for c in CASES}


def rows_for(*cases: int, **extra: Any) -> list[dict[str, Any]]:
    return [{"id": 1000 + c, "case": c, **extra} for c in cases]


def page(rows: list[Any], nxt: str | None = None, count: int | None = None) -> dict[str, Any]:
    return {
        "links": {"next": nxt, "previous": None},
        "count": len(rows) if count is None else count,
        "results": rows,
    }


def paged(
    rsps: responses.RequestsMock,
    url: str,
    pages: list[tuple[Any, ...]],
    *,
    plain: bool = False,
) -> None:
    """Serve ``pages`` (a list of ``(payload, status)`` or ``(rows, next, count)``) by ``?page=``.

    Stateless, so the same plugin run can repeat; a page number not in the list is a 404.
    """

    def callback(request: Any) -> tuple[int, dict[str, str], str]:
        number = int(request.params.get("page", "1"))
        if number > len(pages):
            return 404, {}, "{}"
        entry = pages[number - 1]
        if len(entry) == 2:  # (payload, status)
            return entry[1], {}, json.dumps(entry[0])
        rows, nxt, count = entry
        body = page(rows, nxt, count)
        if plain:
            body = {"count": count, "next": nxt, "results": rows}
        return 200, {}, json.dumps(body)

    rsps.add_callback(responses.GET, url, callback=callback, content_type="application/json")


def sent(api: Api) -> dict[int, str]:
    """Case id -> status name of everything POSTed to /results/."""
    return api.status_by_case()


def swap_results(
    rsps: responses.RequestsMock,
    callback: Callable[[Any], tuple[int, dict[str, str], str]],
) -> None:
    rsps.remove(responses.POST, RESULTS_URL)
    rsps.add_callback(
        responses.POST, RESULTS_URL, callback=callback, content_type="application/json"
    )


def recording_results(
    rsps: responses.RequestsMock, reject: Callable[[dict[str, Any], Any], int | None] | None = None
) -> list[dict[str, Any]]:
    """Replace the results stub; `reject(body, request)` may answer with an HTTP error status."""
    accepted: list[dict[str, Any]] = []

    def callback(request: Any) -> tuple[int, dict[str, str], str]:
        body = json.loads(request.body)
        status = reject(body, request) if reject else None
        if status:
            return status, {}, json.dumps({"detail": "refused"})
        accepted.append(body)
        return 201, {}, json.dumps({"id": len(accepted), "status_text": "x"})

    swap_results(rsps, callback)
    return accepted


def use_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TESTY_TOKEN")
    monkeypatch.setenv("TESTY_USERNAME", "user")
    monkeypatch.setenv("TESTY_PASSWORD", "pass-1234567")


# -- authentication ---------------------------------------------------------------------------
def test_jwt_unavailable_falls_back_to_obtain(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    rsps: responses.RequestsMock,
    api: Api,
) -> None:
    """Old TestY without JWT: /api/token/ is 404, /api/token/obtain/ hands out a persistent token."""
    use_password(monkeypatch)
    api.setup(CASES)
    rsps.add(responses.POST, f"{BASE}/api/token/", status=404, json={"detail": "Not found."})
    rsps.add(responses.POST, f"{BASE}/api/token/obtain/", json={"token": "legacy-token-1-abcdef"})
    result = go(pytester, THREE)
    assert sent(api) == {1156: "Passed", 1157: "Failed", 1158: "Passed"}
    obtain = [c for c in rsps.calls if c.request.url.endswith("/api/token/obtain/")]
    assert len(obtain) == 1
    last = rsps.calls[-1].request
    assert last.headers["Authorization"] == "Token legacy-token-1-abcdef"
    result.stdout.fnmatch_lines(["warning: *persistent*TESTY_TOKEN*"])


@pytest.mark.parametrize("code", [401, 403])
def test_jwt_expiry_refreshes_and_continues(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    rsps: responses.RequestsMock,
    api: Api,
    code: int,
) -> None:
    """The first access token expires mid-run (401, or 403 on some proxies): refresh and carry on."""
    use_password(monkeypatch)
    api.setup(CASES)
    rsps.add(responses.POST, f"{BASE}/api/token/", json={"access": "access-1", "refresh": "r-1"})
    rsps.add(responses.POST, f"{BASE}/api/token/refresh/", json={"access": "access-2"})
    accepted = recording_results(
        rsps,
        lambda _body, request: (
            code if request.headers["Authorization"] == "Bearer access-1" else None
        ),
    )
    go(pytester, THREE)
    assert sorted(b["test"] for b in accepted) == sorted(T.values())
    refresh = [c for c in rsps.calls if c.request.url.endswith("/api/token/refresh/")]
    assert len(refresh) >= 1


# -- statuses and pagination ---------------------------------------------------------------------
def test_statuses_missing_uses_legacy_ids(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES)
    rsps.replace(responses.GET, f"{BASE}/api/v2/statuses/", status=404, json={"detail": "x"})
    result = go(pytester, THREE)
    bodies = {api.test_to_case[b["test"]]: b["status"] for b in api.posts}
    assert bodies == {1156: 2, 1157: 1, 1158: 2}  # the legacy ids: Passed 2, Failed 1
    result.stdout.fnmatch_lines(["warning: *legacy status ids*"])


def test_plain_drf_next_is_followed(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    """DRF's own pagination puts ``next`` at the top level instead of under ``links``."""
    api.setup(CASES)
    rsps.remove(responses.GET, TESTS_URL)
    paged(
        rsps,
        TESTS_URL,
        [(rows_for(1156, 1157), f"{TESTS_URL}?page=2", 3), (rows_for(1158), None, 3)],
        plain=True,
    )
    go(pytester, THREE)
    assert len([c for c in rsps.calls if c.request.url.startswith(TESTS_URL)]) == 2
    assert len(api.posts) == 3


def test_proxy_style_next_link_still_loads_the_whole_plan(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    """Regression: DRF behind a proxy emits ``next`` with a wrong scheme/host/prefix."""
    api.setup(CASES)
    rsps.remove(responses.GET, TESTS_URL)
    link = "http://internal.invalid:9/prefix/api/v2/tests/?project=1&page=2&plan=7"
    paged(rsps, TESTS_URL, [(rows_for(1156, 1157), link, 3), (rows_for(1158), None, 3)])
    result = go(pytester, THREE)
    assert sent(api) == {1156: "Passed", 1157: "Failed", 1158: "Passed"}
    result.stdout.fnmatch_lines(["*results sent: 3, failed: 0*"])


def test_later_page_failure_keeps_loaded_plan_and_warns(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES)
    rsps.remove(responses.GET, TESTS_URL)
    link = "http://internal.invalid:9/api/v2/tests/?project=1&page=2&plan=7"
    paged(rsps, TESTS_URL, [(rows_for(1156, 1157), link, 3), ({"detail": "boom"}, 500)])
    result = go(pytester, THREE)
    assert {b["test"] for b in api.posts} == {T[1156], T[1157]}  # page 1 only
    result.stdout.fnmatch_lines(
        ["*loaded 2 of 3 plan tests*", "*case ids not found in plan 7: 1158*"]
    )
    assert go(pytester, THREE, "--testy-strict").ret == 1


def test_partial_plan_is_not_used_for_filtering(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES)
    rsps.remove(responses.GET, TESTS_URL)
    link = "http://internal.invalid:9/api/v2/tests/?project=1&page=2&plan=7"
    paged(rsps, TESTS_URL, [(rows_for(1156), link, 3), ({"detail": "boom"}, 500)])
    result = go(pytester, THREE, "--testy-only-plan")
    result.assert_outcomes(passed=2, failed=1)
    result.stdout.fnmatch_lines(["*loaded only partially*"])


# -- failures when sending ------------------------------------------------------------------------
@pytest.mark.parametrize("code", [500, 429])
def test_results_failure_is_not_retried(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api, code: int
) -> None:
    api.setup([1156], results_status=code)
    result = go(pytester, ONE)
    assert result.ret == 0  # non-strict: the run's own exit code is preserved
    assert len(api.posts) == 1
    result.stdout.fnmatch_lines(
        [f"warning: failed to send results: *HTTP {code}*", "*results sent: 0, failed: 1*"]
    )
    assert go(pytester, ONE, "--testy-strict").ret == 1


def test_hung_server_times_out_and_disables_reporting(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    rsps: responses.RequestsMock,
    api: Api,
) -> None:
    api.setup([1156])
    rsps.replace(responses.GET, TESTS_URL, body=requests.ReadTimeout("hung"))
    result = go(pytester, ONE)
    assert result.ret == 0
    assert api.posts == []
    result.stdout.fnmatch_lines(["*reporting disabled*"])


@pytest.mark.parametrize("timeouts", [1, 2])
def test_one_read_timeout_does_not_trip_the_breaker_but_two_do(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    api: Api,
    monkeypatch: pytest.MonkeyPatch,
    timeouts: int,
) -> None:
    api.setup(CASES)
    original = TmsClient.post_result
    calls = {"n": 0}

    def flaky(self: TmsClient, *args: Any, **kwargs: Any) -> dict[str, Any]:
        calls["n"] += 1
        if calls["n"] <= timeouts:
            raise ReadTimeout("POST /api/v2/results/: ReadTimeout: slow")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(TmsClient, "post_result", flaky)
    result = go(pytester, THREE)
    assert len(api.posts) == (2 if timeouts == 1 else 0)
    assert calls["n"] == (3 if timeouts == 1 else 2)  # never the same POST twice
    if timeouts == 2:
        result.stdout.fnmatch_lines(["*unreachable*"])


def test_upload_read_timeouts_never_trip_the_result_breaker(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    api: Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api.setup(CASES)
    calls = {"n": 0}

    def hang(self: TmsClient, *args: Any, **kwargs: Any) -> list[int]:
        calls["n"] += 1
        raise ReadTimeout("POST /api/v2/attachments/: ReadTimeout: slow")

    monkeypatch.setattr(TmsClient, "upload_attachment", hang)
    result = go(pytester, THREE, "--testy-attach=all")
    assert len(api.posts) == 3  # every result still sent, without files
    assert calls["n"] == 1  # attachments were disabled after the first timeout
    result.stdout.fnmatch_lines(["*attachments disabled*results are sent without attachments*"])
    assert "unreachable" not in result.stdout.str()


def test_results_are_sent_as_soon_as_a_case_is_complete(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    api: Api,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api.setup([1156, 1157])
    monkeypatch.setattr(
        builtins, "_sent_tests", lambda: [b["test"] for b in api.posts], raising=False
    )
    pytester.makepyfile(
        test_m="""
        import builtins, pytest

        @pytest.mark.testy(1156)
        def test_a1():
            assert builtins._sent_tests() == []

        @pytest.mark.testy(1157)
        def test_b():
            assert builtins._sent_tests() == []          # case 1156 still has a pending test

        @pytest.mark.testy(1156)
        def test_a2():
            assert builtins._sent_tests() == [2157]      # case 1157 was flushed right after test_b

        def test_after():
            assert sorted(builtins._sent_tests()) == [2156, 2157]
        """
    )
    result = pytester.runpytest("--testy", "--testy-plan=7")
    assert result.ret == 0
    assert sorted(b["test"] for b in api.posts) == [2156, 2157]


# -- errors on optional endpoints (403 keeps reporting; auth errors do not) -------------------------
def test_403_on_optional_endpoints_keeps_reporting(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES)
    rsps.add(responses.GET, RUN_URL, json=page([]))
    rsps.add(responses.POST, RUN_URL, status=403, json={"detail": "no"})
    rsps.add(responses.POST, ATTACH_URL, status=403, json={"detail": "no"})
    rsps.add(responses.GET, PLANS_URL, status=403, json={"detail": "no"})
    for needle, args in (
        ("test run not set up", ("--testy-run-name=n",)),
        ("no permission to upload", ("--testy-attach=all",)),
        ("child plans not loaded", ("--testy-include-child-plans",)),
    ):
        api.rsps.calls.reset()
        result = go(pytester, THREE, *args)
        assert len(api.posts) == 3
        result.stdout.fnmatch_lines([f"*{needle}*"])
        assert "reporting disabled" not in result.stdout.str()


def test_403_on_case_endpoint_keeps_reporting(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES)
    rsps.add(responses.GET, f"{BASE}/api/v2/cases/1156/", status=403, json={"detail": "no"})
    src = (
        "import pytest\nfrom pytest_testy import testy\n@pytest.mark.testy(1156)\n"
        "def test_a():\n    with testy.step('Login'): pass\n"
    )
    result = go(pytester, src, "--testy-steps")
    assert len(api.posts) == 1
    result.stdout.fnmatch_lines(["*cannot read the case*"])


def test_403_on_results_is_an_auth_failure_and_401_anywhere_too(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES, results_status=403)
    result = go(pytester, THREE)
    result.stdout.fnmatch_lines(["*authentication failed while sending results*"])
    rsps.calls.reset()
    rsps.add(responses.GET, RUN_URL, json=page([]))
    rsps.add(responses.POST, RUN_URL, status=401, json={"detail": "no"})
    swap_results(rsps, lambda _r: (201, {}, '{"id": 1}'))
    result = go(pytester, THREE, "--testy-run-name=n")
    assert not [c for c in rsps.calls if c.request.url.startswith(RESULTS_URL)]
    assert "reporting disabled" in result.stdout.str()


# -- attachments the server cannot take --------------------------------------------------------------
ATTACHING = """
import pytest

@pytest.mark.testy(1156)
def test_ok():
    print("hello")

@pytest.mark.testy(1157)
def test_bad(testy_attach):
    testy_attach(b"PNGDATA", name="shot.png", mime="image/png")
    assert 1 == 2, "boom"
"""


def test_unlinked_tests_record_nothing_and_make_no_calls(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock
) -> None:
    src = "from pytest_testy import testy\ndef test_a(): testy.attach(b'x')\n"
    result = go(pytester, src, "--testy-attach=all")
    assert result.ret == 0 and len(rsps.calls) == 0


def test_unsupported_attachments_are_soft_and_strict_is_an_error(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES)
    rsps.add(responses.POST, ATTACH_URL, status=404, json={"detail": "Not found."})
    result = go(pytester, ATTACHING, "--testy-attach=failed")
    assert len(api.posts) == 2 and all("attachments" not in b for b in api.posts)
    result.stdout.fnmatch_lines(["*attachments are not supported*"])
    assert len([c for c in rsps.calls if c.request.url == ATTACH_URL]) == 1  # not retried per case
    assert go(pytester, ATTACHING, "--testy-attach=failed", "--testy-strict").ret == 1


def test_413_is_noted_per_file(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES)
    rsps.add(responses.POST, ATTACH_URL, status=413, json={"detail": "too large"})
    result = go(pytester, ATTACHING, "--testy-attach=failed")
    assert len(api.posts) == 2
    result.stdout.fnmatch_lines(["*not uploaded*HTTP 413*"])


# -- attributes -----------------------------------------------------------------------------------------
def test_invalid_attr_is_a_config_error(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock
) -> None:
    result = go(pytester, ONE, "--testy-attr=oops")
    result.stdout.fnmatch_lines(["*invalid attribute*reporting disabled*"])
    assert len(rsps.calls) == 0


def test_rejected_attributes_are_retried_without(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup([1156])
    accepted: list[dict[str, Any]] = []

    def callback(request: Any) -> tuple[int, dict[str, str], str]:
        body = json.loads(request.body)
        if "attributes" in body:
            return 400, {}, json.dumps({"attributes": ["not allowed"]})
        accepted.append(body)
        return 201, {}, '{"id": 1}'

    swap_results(rsps, callback)
    result = go(pytester, ONE)
    assert len(accepted) == 1 and "attributes" not in accepted[0]
    result.stdout.fnmatch_lines(["*server rejected result field(s) attributes*"])


def test_rejected_execution_time_is_retried_without_it(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup([1156, 1157])
    accepted: list[dict[str, Any]] = []

    def callback(request: Any) -> tuple[int, dict[str, str], str]:
        body = json.loads(request.body)
        if "execution_time" in body:
            return 400, {}, json.dumps({"execution_time": ["invalid"]})
        accepted.append(body)
        return 201, {}, '{"id": 1}'

    swap_results(rsps, callback)
    src = ONE + "@pytest.mark.testy(1157)\ndef test_b(): assert 0\n"
    result = go(pytester, src, "--testy-send-duration")
    assert len(accepted) == 2 and all("execution_time" not in b for b in accepted)
    result.stdout.fnmatch_lines(["*server rejected result field(s) execution_time*"])


# -- rerun-failed: shapes of ``last_status`` other than TestY 2.2.1's id -------------------------------
RERUN = "import pytest\n" + "".join(
    f"@pytest.mark.testy({c})\ndef test_{c}(): pass\n" for c in CASES
)


@pytest.mark.parametrize("fmt", ["name", "object"])
def test_rerun_failed_reads_last_status_given_as_name_or_object(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    rsps: responses.RequestsMock,
    api: Api,
    fmt: str,
) -> None:
    last = {1156: "Passed", 1157: "Failed", 1158: "Broken"}

    def shaped(name: str) -> Any:
        return name if fmt == "name" else {"id": STATUS_IDS[name], "name": name}

    rows = [{"id": T[c], "case": c, "last_status": shaped(last[c])} for c in CASES]
    api.setup(CASES, rows=rows)
    result = go(pytester, RERUN, "--testy-rerun-failed", "-v")
    assert {b["test"] for b in api.posts} == {T[1157], T[1158]}
    assert len([c for c in rsps.calls if c.request.url.startswith(TESTS_URL)]) == 1
    result.assert_outcomes(passed=2, deselected=1)


def test_rerun_failed_falls_back_to_server_filter_without_row_data(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES)
    rsps.remove(responses.GET, TESTS_URL)
    rsps.add(responses.GET, TESTS_URL, json=page(rows_for(*CASES)))  # rows without last_status
    rsps.add(responses.GET, TESTS_URL, json=page(rows_for(1157)))  # the filtered query
    result = go(pytester, RERUN, "--testy-rerun-failed", "-v")
    assert {b["test"] for b in api.posts} == {T[1157]}
    result.assert_outcomes(passed=1, deselected=2)
    second = [c for c in rsps.calls if c.request.url.startswith(TESTS_URL)][1].request.url
    assert "last_status=" in second


# -- test runs on a TestY without them / run listings -----------------------------------------------------
def test_older_testy_without_testruns_is_soft(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES)
    rsps.add(responses.GET, RUN_URL, status=404, json={"detail": "Not found."})
    rsps.add(responses.POST, RUN_URL, status=404, json={"detail": "Not found."})
    result = go(pytester, THREE, "--testy-run-name=Nightly")
    assert len(api.posts) == 3 and all("run_id" not in b for b in api.posts)
    result.stdout.fnmatch_lines(["*test runs are not available*TestY older than 2.2*"])
    assert go(pytester, THREE, "--testy-run-name=Nightly", "--testy-strict").ret == 4


def test_run_id_on_a_testy_without_testruns_names_the_cause(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup([1156])
    rsps.add(responses.GET, f"{RUN_URL}999/", status=404, json={"detail": "Not found."})
    rsps.add(responses.GET, RUN_URL, status=404, json={"detail": "Not found."})
    result = go(pytester, ONE, "--testy-run-id=999")
    result.stdout.fnmatch_lines(["*older than 2.2*"])


def test_run_found_on_a_later_page_is_reused_and_gets_the_plan_tests(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup(CASES)
    old = [{"id": i, "name": f"old{i}", "project": 1} for i in (1, 2, 3)]
    nxt = f"{RUN_URL}?project=1&page=2"
    last = [{"id": 4, "name": "Nightly", "project": 1}]
    paged(rsps, RUN_URL, [(old, nxt, 4), (last, None, 4)])
    rsps.add(responses.POST, RUN_URL, json={"id": 4, "name": "Nightly", "project": 1})
    result = go(pytester, THREE, "--testy-run-name=Nightly")
    result.stdout.fnmatch_lines(["*test run used: Nightly (id 4)*"])
    (post,) = [
        json.loads(c.request.body)
        for c in rsps.calls
        if c.request.method == "POST" and c.request.url == RUN_URL
    ]
    assert post["add_to_existing_run"] is True and sorted(post["included_tests"]) == sorted(
        T.values()
    )
    assert {b["run_id"] for b in api.posts} == {4}


@pytest.mark.parametrize(
    ("args", "needle"),
    [
        (("--testy-run-name=a", "--testy-run-id=1"), "*either --testy-run-name or --testy-run-id*"),
        (("--testy-run-name={plan.x}",), "*invalid template*"),
    ],
)
def test_run_option_mistakes_are_config_errors_without_network(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    rsps: responses.RequestsMock,
    args: tuple[str, ...],
    needle: str,
) -> None:
    result = go(pytester, ONE, *args)
    result.stdout.fnmatch_lines([needle])
    assert len(rsps.calls) == 0


# -- steps ------------------------------------------------------------------------------------------------
STEPS_SRC = """
import pytest
from pytest_testy import testy

@pytest.mark.testy(1156)
def test_flow():
    with testy.step("login"):
        pass
"""


def test_steps_are_in_the_comment_without_the_flag_and_cost_no_requests(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup([1156])
    go(pytester, STEPS_SRC)
    (body,) = api.posts
    assert "steps_results" not in body and "step login: passed" in body["comment"]
    assert not [c for c in rsps.calls if "/api/v2/cases/" in c.request.url]


def test_case_without_the_endpoint_is_soft(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup([1156])
    rsps.add(responses.GET, f"{BASE}/api/v2/cases/1156/", status=404, json={"detail": "x"})
    result = go(pytester, STEPS_SRC, "--testy-steps")
    (body,) = api.posts
    assert "steps_results" not in body
    result.stdout.fnmatch_lines(["*cannot read the case*"])


# -- child plans -----------------------------------------------------------------------------------------------
CHILDREN = {7: [8, 9], 8: [10], 10: [7]}  # 10 points back at 7: a cycle
PLAN_CASES = {7: [1156], 8: [1157], 9: [1158], 10: [1159]}


def test_include_child_plans_collects_descendants_once(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    all_cases = [1156, 1157, 1158, 1159]
    api.setup(all_cases)

    def plans_cb(request: Any) -> tuple[int, dict[str, str], str]:
        parent = int(request.params["parent"])
        rows = [{"id": k, "parent": parent} for k in CHILDREN.get(parent, [])]
        return 200, {}, json.dumps(page(rows))

    def tests_cb(request: Any) -> tuple[int, dict[str, str], str]:
        wanted = [int(p) for p in request.params.get("plan", "").split(",") if p]
        cases = sorted({c for p in wanted for c in PLAN_CASES.get(p, [])})
        return 200, {}, json.dumps(page(rows_for(*cases)))

    rsps.remove(responses.GET, TESTS_URL)
    rsps.add_callback(responses.GET, TESTS_URL, callback=tests_cb, content_type="application/json")
    rsps.add_callback(responses.GET, PLANS_URL, callback=plans_cb, content_type="application/json")
    src = "import pytest\n" + "".join(
        f"@pytest.mark.testy({c})\ndef test_{c}(): pass\n" for c in all_cases
    )
    go(pytester, src)
    assert {b["test"] for b in api.posts} == {1156 + 1000}  # default: the plan only
    assert not [c for c in rsps.calls if c.request.url.startswith(PLANS_URL)]
    rsps.calls.reset()
    go(pytester, src, "--testy-include-child-plans")
    assert {b["test"] for b in api.posts} == {1000 + c for c in all_cases}
    listings = [c for c in rsps.calls if c.request.url.startswith(PLANS_URL)]
    assert len(listings) == 4  # plans 7, 8, 9, 10: the loop back to 7 is not followed


def test_child_plans_unsupported_falls_back_to_the_plan(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock, api: Api
) -> None:
    api.setup([1156])
    rsps.add(responses.GET, PLANS_URL, status=404, json={"detail": "Not found."})
    result = go(pytester, ONE, "--testy-include-child-plans")
    assert {b["test"] for b in api.posts} == {T[1156]}
    result.stdout.fnmatch_lines(["*child plans not loaded*using plan 7 only*"])


# -- nothing linked: the plugin must stay silent and offline ------------------------------------------------
def test_nothing_linked_prints_no_separator_and_makes_no_calls(
    pytester: pytest.Pytester, testy_env: dict[str, str], rsps: responses.RequestsMock
) -> None:
    result = go(pytester, "def test_a(): pass\n")
    assert "TestY" not in result.stdout.str() and len(rsps.calls) == 0


def test_xdist_nothing_linked_does_not_log_in(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    rsps: responses.RequestsMock,
) -> None:
    pytest.importorskip("xdist")
    use_password(monkeypatch)
    go(pytester, "def test_a(): pass\n", "-n", "2")
    assert len(rsps.calls) == 0


# -- invalid numbers: a note and no crash ------------------------------------------------------------------------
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
def test_non_finite_numbers_disable_with_a_note_never_crash(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    rsps: responses.RequestsMock,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
) -> None:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    result = go(pytester, ONE)
    out = result.stdout.str() + result.stderr.str()
    assert result.ret == 0 and "INTERNALERROR" not in out and "Traceback" not in out
    assert "must be a positive number" in out and "reporting disabled" in out
    assert len(rsps.calls) == 0
