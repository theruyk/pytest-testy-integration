from __future__ import annotations

import pytest
import responses

from pytest_testy.client import TmsClient
from pytest_testy.status import LEGACY_STATUS_IDS, StatusResolver, parse_status_entries
from tests.conftest import BASE, STATUS_IDS


def client() -> TmsClient:
    return TmsClient(BASE, token="t")


def test_resolves_by_name_case_insensitively(rsps: responses.RequestsMock) -> None:
    rsps.add(
        responses.GET,
        f"{BASE}/api/v2/statuses/",
        json=[{"id": i, "name": n} for n, i in STATUS_IDS.items()],
    )
    resolver = StatusResolver.from_client(client(), 1)
    assert resolver.id_for("passed") == 10 and resolver.id_for("BROKEN") == 13
    assert not resolver.legacy and resolver.check(["Passed", "Nope"]) == ["Nope"]


def test_paginated_dict_response(rsps: responses.RequestsMock) -> None:
    rsps.add(
        responses.GET,
        f"{BASE}/api/v2/statuses/",
        json={"links": {"next": None}, "results": [{"id": 7, "name": "Passed"}]},
    )
    assert StatusResolver.from_client(client(), 1).id_for("Passed") == 7


@pytest.mark.parametrize("status", [404, 405])
def test_errors_fall_back_to_legacy_ids(
    rsps: responses.RequestsMock, status: int, caplog: pytest.LogCaptureFixture
) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", status=status, json={})
    resolver = StatusResolver.from_client(TmsClient(BASE, token="t", retries=0), 1)
    assert resolver.legacy
    assert resolver.id_for("Failed") == 1 and resolver.id_for("Passed") == 2
    assert resolver.id_for("Broken") == LEGACY_STATUS_IDS["broken"]
    assert "legacy" in caplog.text


@pytest.mark.parametrize("status", [401, 403, 500, 503])
def test_n2_auth_and_server_errors_are_not_masked_as_legacy(
    rsps: responses.RequestsMock, status: int
) -> None:
    """N2: only a 404 or a bad shape means "old TestY"; everything else is a real error."""
    from pytest_testy.client import ApiError

    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", status=status, json={})
    with pytest.raises(ApiError):
        StatusResolver.from_client(TmsClient(BASE, token="t", retries=0), 1)


def test_n2_network_error_is_reraised_after_few_attempts(rsps: responses.RequestsMock) -> None:
    import requests

    from pytest_testy.client import NetworkError

    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", body=requests.ConnectionError("down"))
    with pytest.raises(NetworkError):
        StatusResolver.from_client(client(), 1)
    assert len(rsps.calls) <= 2  # was 4 per request: a hung server cost minutes


def test_unexpected_shape_falls_back(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.GET, f"{BASE}/api/v2/statuses/", json=[{"nope": 1}])
    assert StatusResolver.from_client(client(), 1).legacy


def test_parse_entries() -> None:
    assert parse_status_entries(["Error = Blocked"]) == {"error": "Blocked"}
    with pytest.raises(ValueError, match="unknown outcome"):
        parse_status_entries(["weird=Passed"])
