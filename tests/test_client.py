from __future__ import annotations

import json

import pytest
import requests
import responses

from pytest_testy.client import ApiError, AuthError, NetworkError, TmsClient
from tests.conftest import BASE


def jwt_client(**kw: object) -> TmsClient:
    return TmsClient(BASE, username="u", password="pw-secret", **kw)  # type: ignore[arg-type]


def auth_header(call: responses.Call) -> str | None:
    return call.request.headers.get("Authorization")


def test_token_auth_sends_token_header_and_never_logs_in(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", json=[])
    client = TmsClient(BASE + "/", token="tok")  # trailing slash tolerated
    client.login()
    client.get_statuses(1)
    assert [auth_header(c) for c in rsps.calls] == ["Token tok"]
    assert rsps.calls[0].request.url == f"{BASE}/api/v2/statuses/?project=1"


def test_jwt_login_uses_bearer(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/token/", json={"access": "A1", "refresh": "R1"})
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", json=[])
    client = jwt_client()
    client.login()
    client.get_statuses(1)
    assert json.loads(rsps.calls[0].request.body) == {"username": "u", "password": "pw-secret"}
    assert auth_header(rsps.calls[1]) == "Bearer A1"
    assert {"A1", "R1", "pw-secret"} <= set(client.secrets)


def test_401_triggers_refresh_and_single_retry(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/token/", json={"access": "A1", "refresh": "R1"})
    rsps.add(responses.POST, f"{BASE}/api/token/refresh/", json={"access": "A2"})
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", status=401, json={})
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", status=201, json={"status_text": "Passed"})
    client = jwt_client()
    client.login()
    reply = client.post_result(1, 10, 2, "c")
    assert reply["status_text"] == "Passed"
    posts = [c for c in rsps.calls if c.request.url.startswith(f"{BASE}/api/v2/results/")]
    assert [auth_header(c) for c in posts] == ["Bearer A1", "Bearer A2"]
    assert json.loads(rsps.calls[2].request.body) == {"refresh": "R1"}


def test_refresh_failure_falls_back_to_login(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/token/", json={"access": "A1", "refresh": "R1"})
    rsps.add(responses.POST, f"{BASE}/api/token/refresh/", status=401, json={})
    rsps.add(responses.POST, f"{BASE}/api/token/", json={"access": "A3", "refresh": "R3"})
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", status=401, json={})
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", json=[{"id": 1, "name": "Passed"}])
    client = jwt_client()
    client.login()
    assert client.get_statuses(1) == [{"id": 1, "name": "Passed"}]
    assert auth_header(rsps.calls[-1]) == "Bearer A3"


def test_persistent_401_is_not_retried_forever(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/token/", json={"access": "A1", "refresh": "R1"})
    rsps.add(responses.POST, f"{BASE}/api/token/refresh/", json={"access": "A2"})
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", status=401, json={})
    client = jwt_client()
    client.login()
    with pytest.raises(AuthError):
        client.get_statuses(1)
    assert len([c for c in rsps.calls if c.request.method == "GET"]) == 2


def test_personal_token_401_is_auth_error(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", status=401, json={})
    with pytest.raises(AuthError):
        TmsClient(BASE, token="bad").get_statuses(1)
    assert len(rsps.calls) == 1


def test_bad_jwt_credentials(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/token/", status=401, json={})
    with pytest.raises(AuthError):
        jwt_client().login()


@pytest.mark.parametrize(
    "reply",
    [
        {"status": 404},
        {"status": 405},
        {"status": 200, "json": {}},
        {"status": 200, "body": "<html>login</html>", "content_type": "text/html"},
        {"status": 400, "json": {"detail": "x"}},
        {"status": 403, "json": {}},
    ],
)
def test_login_falls_back_to_obtain_on_any_non_success(
    rsps: responses.RequestsMock, reply: dict[str, object]
) -> None:
    rsps.add(responses.POST, f"{BASE}/api/token/", **reply)  # type: ignore[arg-type]
    rsps.add(responses.POST, f"{BASE}/api/token/obtain/", json={"token": "legacy-key"})
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", json=[])
    client = jwt_client(retries=0)
    client.login()
    client.get_statuses(1)
    assert auth_header(rsps.calls[-1]) == "Token legacy-key"
    assert any("persistent" in w and "TESTY_TOKEN" in w for w in client.warnings)


def test_login_redirect_falls_back_to_obtain(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/token/", status=302, headers={"Location": "/login/"})
    rsps.add(responses.POST, f"{BASE}/api/token/obtain/", json={"token": "k"})
    client = jwt_client()
    client.login()
    assert client.secrets.count("k") == 1


def test_bad_credentials_401_does_not_fall_back(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/token/", status=401, json={})
    with pytest.raises(AuthError, match="invalid username or password"):
        jwt_client().login()
    assert len(rsps.calls) == 1


def test_403_triggers_refresh_in_jwt_mode(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/token/", json={"access": "A1", "refresh": "R1"})
    rsps.add(responses.POST, f"{BASE}/api/token/refresh/", json={"access": "A2"})
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", status=403, json={})
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", json=[{"id": 1, "name": "Passed"}])
    client = jwt_client()
    client.login()
    assert client.get_statuses(1) == [{"id": 1, "name": "Passed"}]
    assert auth_header(rsps.calls[-1]) == "Bearer A2"


def test_403_with_personal_token_is_auth_error_without_retry(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", status=403, json={})
    with pytest.raises(AuthError):
        TmsClient(BASE, token="t").get_statuses(1)
    assert len(rsps.calls) == 1


def page(results: list[int], nxt: str | None, key: str = "links") -> dict[str, object]:
    rows = [{"id": i, "case": i} for i in results]
    if key == "links":
        return {"links": {"next": nxt, "previous": None}, "results": rows}
    return {"next": nxt, "results": rows}


@pytest.mark.parametrize("key", ["links", "top"])
def test_pagination_follows_next(rsps: responses.RequestsMock, key: str) -> None:
    rsps.add(
        responses.GET, f"{BASE}/api/v2/tests/", json=page([1], f"{BASE}/api/v2/tests/?page=2", key)
    )
    rsps.add(
        responses.GET,
        f"{BASE}/api/v2/tests/",
        json=page([2], f"{BASE}/api/v2/tests/?page=3", key),
    )
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", json=page([3], None, key))
    tests = TmsClient(BASE, token="t").get_tests(1, 2)
    assert [t["id"] for t in tests] == [1, 2, 3]
    assert "page_size=1000" in rsps.calls[0].request.url and "plan=2" in rsps.calls[0].request.url
    assert "page=2" in rsps.calls[1].request.url
    assert "page=3" in rsps.calls[2].request.url


@pytest.mark.parametrize(
    "link",
    [
        "https://evil.example.net/api/v2/tests/?page=2",
        "http://testy.example.com/x?page=2",
        "http://internal:8000/prefix/api/v2/tests/?page=2",
        "/other/path/?page=2",
    ],
)
def test_next_link_host_scheme_and_path_are_ignored(
    rsps: responses.RequestsMock, link: str
) -> None:
    """Proxy-style or hostile `next`: only its query is used, requests stay on our origin."""
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", json=page([1], link))
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", json=page([2], None))
    tests = TmsClient(f"{BASE}", token="secret-token").get_tests(1, 2)
    assert [t["id"] for t in tests] == [1, 2] and tests.error is None
    urls = [c.request.url for c in rsps.calls]
    assert all(u.startswith(f"{BASE}/api/v2/tests/?") for u in urls)
    assert "page=2" in urls[1] and "project=1" in urls[1] and "plan=2" in urls[1]


def test_next_query_is_appended_to_our_subpath_url(rsps: responses.RequestsMock) -> None:
    rsps.add(
        responses.GET,
        f"{BASE}/testy/api/v2/tests/",
        json=page([1], "http://internal/api/v2/tests/?page=2&plan=2"),
    )
    rsps.add(responses.GET, f"{BASE}/testy/api/v2/tests/", json=page([2], None))
    TmsClient(f"{BASE}/testy", token="t").get_tests(1, 2)
    assert rsps.calls[1].request.url == (
        f"{BASE}/testy/api/v2/tests/?page=2&plan=2&project=1&page_size=1000"
    )


def test_partial_pagination_keeps_loaded_rows(rsps: responses.RequestsMock) -> None:
    first = page([1, 2], f"{BASE}/api/v2/tests/?page=2")
    first["count"] = 5
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", json=first)
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", status=500, json={})
    tests = TmsClient(BASE, token="t", retries=0).get_tests(1, 2)
    assert [t["id"] for t in tests] == [1, 2]
    assert tests.total == 5 and tests.error and "500" in tests.error


def test_first_page_failure_still_raises(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", status=500, json={})
    with pytest.raises(ApiError):
        TmsClient(BASE, token="t", retries=0).get_tests(1, 2)


def test_pagination_loop_detected(rsps: responses.RequestsMock) -> None:
    url = f"{BASE}/api/v2/tests/?page=2"
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", json=page([1], url))
    rsps.add(responses.GET, f"{BASE}/api/v2/tests/", json=page([2], url))
    tests = TmsClient(BASE, token="t").get_tests(1, 2)
    assert [t["id"] for t in tests] == [1, 2]
    assert tests.error and "loop" in tests.error


def test_plain_list_response_accepted(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", json=[{"id": 1, "name": "A"}])
    assert TmsClient(BASE, token="t").get_statuses(1) == [{"id": 1, "name": "A"}]


def test_timeout_passed_on_every_request(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", json=[])
    TmsClient(BASE, token="t", timeout=7).get_statuses(1)
    assert rsps.calls[0].request.req_kwargs["timeout"] == 7  # type: ignore[attr-defined]


def test_retry_policy_is_idempotent_only() -> None:
    client = TmsClient(BASE, token="t")
    retry = client.session.get_adapter(BASE).max_retries
    assert "POST" not in retry.allowed_methods and "GET" in retry.allowed_methods  # type: ignore[operator]
    assert {429, 500, 502, 503, 504} <= set(retry.status_forcelist)  # type: ignore[arg-type]
    assert retry.backoff_factor > 0


def test_redirect_is_an_error(rsps: responses.RequestsMock) -> None:
    rsps.add(
        responses.GET, f"{BASE}/api/v2/statuses/", status=301, headers={"Location": "https://x/"}
    )
    with pytest.raises(ApiError, match="redirect"):
        TmsClient(BASE, token="t").get_statuses(1)


def test_post_result_body_and_project_param(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", json={"status_text": "Passed"})
    TmsClient(BASE, token="t").post_result(4, 9, 2, "hi", {"pytest_nodeids": ["a::b"]})
    call = rsps.calls[0].request
    assert call.url.endswith("/api/v2/results/?project=4")
    body = json.loads(call.body)
    assert body == {
        "test": 9,
        "status": 2,
        "comment": "hi",
        "attributes": {"pytest_nodeids": ["a::b"]},
    }
    assert "execution_time" not in body


def test_verify_is_passed_per_request_not_via_session(
    rsps: responses.RequestsMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/env/ca.pem")
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", json=[])
    TmsClient(BASE, token="t", verify=False).get_statuses(1)
    assert rsps.calls[0].request.req_kwargs["verify"] is False  # type: ignore[attr-defined]


def test_post_has_no_urllib3_retries_at_all() -> None:
    client = TmsClient(BASE, token="t")
    retry = client.post_session.get_adapter(BASE).max_retries
    assert retry.total == 0 and retry.connect == 0
    assert client.session.get_adapter(BASE).max_retries.total == 2


def test_connection_errors_are_network_errors(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", body=requests.ConnectionError("refused"))
    with pytest.raises(NetworkError):
        TmsClient(BASE, token="t").post_result(1, 2, 3, "c")
    assert len(rsps.calls) == 1


def test_400_retries_without_attributes_once(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", status=400, json={"attributes": ["bad"]})
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", json={"status_text": "Passed"})
    client = TmsClient(BASE, token="t")
    assert client.post_result(1, 2, 3, "c", {"pytest_nodeids": ["a"]})["status_text"] == "Passed"
    bodies = [json.loads(c.request.body) for c in rsps.calls]
    assert "attributes" in bodies[0] and "attributes" not in bodies[1]
    assert any("attributes" in w for w in client.warnings)


def test_400_without_attributes_is_not_retried(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/v2/results/", status=400, json={})
    with pytest.raises(ApiError):
        TmsClient(BASE, token="t").post_result(1, 2, 3, "c")
    assert len(rsps.calls) == 1
