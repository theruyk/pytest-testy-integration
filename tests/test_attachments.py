"""Attachments: failure report upload, testy.attach / testy_attach, caps, soft-fail, xdist."""

from __future__ import annotations

import glob
import os
import tempfile
from typing import Any

import pytest
import responses

from pytest_testy.client import TmsClient
from tests.conftest import BASE
from tests.fake_testy import FakeServer
from tests.helpers import go, posted

SRC = """
import sys
import pytest

@pytest.mark.testy(1156)
def test_ok():
    print("hello stdout")

@pytest.mark.testy(1157)
def test_bad(testy_attach):
    print("captured out", file=sys.stdout)
    print("TOKEN=personal-token-123456")
    testy_attach(b"PNGDATA", name="shot.png", mime="image/png")
    assert 1 == 2, "boom"
"""


def by_name(server: FakeServer) -> dict[str, dict[str, Any]]:
    return {a["name"]: a for a in server.state.attachments}


def test_default_mode_uploads_nothing(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    go(pytester, SRC)
    assert server.state.attachments == []
    assert all("attachments" not in r for r in server.state.results)


def test_failed_mode_attaches_redacted_untruncated_report_and_user_files(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    result = go(pytester, SRC, "--testy-attach=failed", "--testy-max-comment=50")
    files = by_name(server)
    assert set(files) == {"testy-case-1157.txt", "shot.png"}  # passed case: nothing
    report = files["testy-case-1157.txt"]
    text = report["content"].decode()
    assert report["content_type"] == "text/plain" and report["project"] == "1"
    assert "assert 1 == 2" in text and "boom" in text and "captured out" in text
    assert "personal-token-123456" not in text and "TOKEN=***" in text
    assert (
        files["shot.png"]["content"] == b"PNGDATA"
        and files["shot.png"]["content_type"] == "image/png"
    )
    rows = posted(server)
    assert sorted(rows[6157]["attachments"]) == [1, 2]
    assert "attachments" not in rows[6156]
    result.stdout.fnmatch_lines(["*attachments uploaded: 2*"])


def test_all_mode_attaches_every_case(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    go(pytester, SRC, "--testy-attach=all")
    assert {"testy-case-1156.txt", "testy-case-1157.txt"} <= set(by_name(server))
    assert "hello stdout" in by_name(server)["testy-case-1156.txt"]["content"].decode()


def test_module_level_attach_path_and_mime_fallback(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    src = """
import pytest
from pytest_testy import testy

@pytest.mark.testy(1156)
def test_a(tmp_path):
    f = tmp_path / "page.unknownext"
    f.write_text("<html/>")
    testy.attach(f)
    testy.attach(str(tmp_path / "missing.txt"))  # ignored, never breaks the test
    testy.attach(b"raw")  # nameless bytes
    g = tmp_path / "notes.txt"
    g.write_text("password personal-token-123456")
    testy.attach(g, name="n.txt")
"""
    go(pytester, src, "--testy-attach=all")
    files = by_name(server)
    assert files["page.unknownext"]["content_type"] == "application/octet-stream"
    assert files["attachment.bin"]["content"] == b"raw"
    assert b"personal-token" not in files["n.txt"]["content"]  # text files are redacted too
    assert files["n.txt"]["content_type"] == "text/plain"


def test_screenshot_on_failure_recipe_in_conftest(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    conftest = """
import pytest
from pytest_testy import testy

@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call" and report.failed:
        testy.attach(b"\\x89PNG fake", name=f"{item.name}.png", mime="image/png")
"""
    pytester.makeconftest(conftest)
    go(
        pytester,
        "import pytest\n@pytest.mark.testy(1157)\ndef test_ui(): assert 0\n",
        "--testy-attach=failed",
    )
    assert "test_ui.png" in by_name(server)


def test_unlinked_tests_record_nothing(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    src = "from pytest_testy import testy\ndef test_a(): testy.attach(b'x')\n"
    result = go(pytester, src, "--testy-attach=all")
    assert result.ret == 0 and server.state.attachments == []


def test_size_cap_skips_with_note_and_still_sends(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    src = """
import pytest
@pytest.mark.testy(1157)
def test_big(testy_attach):
    testy_attach(b"x" * 5000, name="big.bin")
    assert 0
"""
    result = go(pytester, src, "--testy-attach=failed", "--testy-attach-max-mb=0.002")
    assert "big.bin" not in by_name(server)
    assert "testy-case-1157.txt" in by_name(server)  # small enough
    assert len(server.state.results) == 1
    result.stdout.fnmatch_lines(["*big.bin*over*"])


def test_unsupported_server_is_soft_and_strict_is_an_error(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.attachments_enabled = False
    result = go(pytester, SRC, "--testy-attach=failed")
    assert len(server.state.results) == 2
    assert all("attachments" not in r for r in server.state.results)
    result.stdout.fnmatch_lines(["*attachments are not supported*"])
    assert server.state.count("POST", "/api/v2/attachments/") == 1  # not retried per case
    assert go(pytester, SRC, "--testy-attach=failed", "--testy-strict").ret == 1


def test_413_is_noted_per_file(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.max_attachment_bytes = 10
    result = go(pytester, SRC, "--testy-attach=failed")
    assert len(server.state.results) == 2
    result.stdout.fnmatch_lines(["*not uploaded*HTTP 413*"])


def test_xdist_worker_attachments_reach_controller_and_temp_is_cleaned(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    pytest.importorskip("xdist")
    before = set(glob.glob(os.path.join(tempfile.gettempdir(), "testy-attach-*")))
    src = """
import pytest

@pytest.mark.testy(1156)
def test_a(tmp_path, testy_attach):
    p = tmp_path / "log.txt"
    p.write_text("from worker path")
    testy_attach(p)
    testy_attach(b"from worker bytes", name="bytes.bin")

@pytest.mark.testy(1157)
def test_b(testy_attach):
    testy_attach(b"b-bytes", name="b.bin")
    assert 0
"""
    go(pytester, src, "-n", "2", "--testy-attach=all")
    files = by_name(server)
    assert files["log.txt"]["content"] == b"from worker path"
    assert files["bytes.bin"]["content"] == b"from worker bytes" and "b.bin" in files
    assert "testy-case-1157.txt" in files
    assert set(glob.glob(os.path.join(tempfile.gettempdir(), "testy-attach-*"))) == before
    assert server.state.count("GET", "/api/v2/tests/") == 2  # controller-only fetch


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
