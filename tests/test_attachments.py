"""Attachments: failure report upload, testy.attach / testy_attach, caps, soft-fail, xdist."""

from __future__ import annotations

import pytest
import responses

from pytest_testy.client import TmsClient
from tests.conftest import BASE


def test_client_upload_sends_multipart_with_mime_and_project(rsps: responses.RequestsMock) -> None:
    rsps.add(responses.POST, f"{BASE}/api/v2/attachments/", json=[{"id": 4}, {"id": 5}], status=201)
    ids = TmsClient(BASE, token="t").upload_attachment(3, "a.txt", b"data", "text/plain")
    assert ids == [4, 5]
    request = rsps.calls[0].request
    assert b'name="project"' in request.body and b"text/plain" in request.body
    assert b'filename="a.txt"' in request.body
    rsps.add(responses.POST, f"{BASE}/api/v2/attachments/", json=[], status=201)
    from pytest_testy.client import ApiError

    with pytest.raises(ApiError, match="no attachment id"):
        TmsClient(BASE, token="t").upload_attachment(3, "a", b"", "x/y")
