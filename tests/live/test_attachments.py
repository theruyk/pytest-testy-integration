"""Attachments: failure report upload, ``testy.attach`` / ``testy_attach``, size cap, xdist."""

from __future__ import annotations

import glob
import os
import tempfile

import pytest

from tests.live.conftest import Live, Outcome, World

# A valid 1x1 PNG: TestY looks at the file, so "fake" bytes would not be a fair user file.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360f8cfc0f01f0005000201a5f645400000000049454e44ae426082"
)
SRC = """
import sys
import pytest

@pytest.mark.testy($c1)
def test_ok():
    print("hello stdout")

@pytest.mark.testy($c2)
def test_bad(testy_attach):
    print("captured out", file=sys.stdout)
    print("secret: PASSWORD_PLACEHOLDER")
    testy_attach(bytes.fromhex("PNG_HEX"), name="shot.png", mime="image/png")
    assert 1 == 2, "boom"
"""


def names(out: Outcome, case: int) -> set[str]:
    return set(out.one(case).files())


def sample(token: str) -> str:
    return SRC.replace("PASSWORD_PLACEHOLDER", token).replace("PNG_HEX", PNG.hex())


def test_default_mode_uploads_nothing(live: Live, world: World, token: str) -> None:
    out = live.run(sample(token))
    assert all(not s["attachments"] for s in out.stored)


def test_failed_mode_attaches_redacted_untruncated_report_and_user_png(
    live: Live, world: World, token: str
) -> None:
    out = live.run(sample(token), "--testy-attach=failed", "--testy-max-comment=50")
    c = world.cases
    assert out.one(c["c1"])["attachments"] == []  # a passed case gets nothing
    files = out.one(c["c2"]).files()
    assert set(files) == {f"testy-case-{c['c2']}.txt", "shot.png"}
    report, _ = files[f"testy-case-{c['c2']}.txt"]
    text = report.decode()
    assert "assert 1 == 2" in text and "boom" in text and "captured out" in text
    assert token not in text and "secret: ***" in text  # redacted
    assert len(out.one(c["c2"]).comment) <= 50 + 80  # the comment is cut, the report is not
    png, ctype = files["shot.png"]
    assert png == PNG and "png" in ctype  # the user's PNG, byte for byte
    out.result.stdout.fnmatch_lines(["*attachments uploaded: 2*"])


def test_all_mode_attaches_every_case(live: Live, world: World, token: str) -> None:
    out = live.run(sample(token), "--testy-attach=all")
    c = world.cases
    assert f"testy-case-{c['c1']}.txt" in names(out, c["c1"])
    assert "hello stdout" in out.one(c["c1"]).files()[f"testy-case-{c['c1']}.txt"][0].decode()
    assert {f"testy-case-{c['c2']}.txt", "shot.png"} <= names(out, c["c2"])


def test_module_level_attach_path_and_mime_fallback(live: Live, world: World, token: str) -> None:
    src = """
import pytest
from pytest_testy import testy

@pytest.mark.testy($c1)
def test_a(tmp_path):
    f = tmp_path / "page.unknownext"
    f.write_text("<html/>")
    testy.attach(f)
    testy.attach(str(tmp_path / "missing.txt"))  # ignored, never breaks the test
    testy.attach(b"raw")  # nameless bytes
    g = tmp_path / "notes.txt"
    g.write_text("password TOKEN_PLACEHOLDER")
    testy.attach(g, name="n.txt")
""".replace("TOKEN_PLACEHOLDER", token)
    out = live.run(src, "--testy-attach=all")
    files = out.one(world.cases["c1"]).files()
    assert files["page.unknownext"][0] == b"<html/>"
    assert files["attachment.bin"][0] == b"raw"
    assert token.encode() not in files["n.txt"][0] and b"***" in files["n.txt"][0]
    assert out.result.ret == 0


def test_screenshot_on_failure_recipe_in_conftest(live: Live, world: World) -> None:
    conftest = f"""
import pytest
from pytest_testy import testy

@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if report.when == "call" and report.failed:
        testy.attach(bytes.fromhex("{PNG.hex()}"), name=f"{{item.name}}.png", mime="image/png")
"""
    live.pytester.makeconftest(conftest)
    out = live.run(
        "import pytest\n@pytest.mark.testy($c1)\ndef test_ui(): assert 0\n", "--testy-attach=failed"
    )
    assert out.one(world.cases["c1"]).files()["test_ui.png"][0] == PNG


def test_unlinked_tests_record_nothing(live: Live, world: World) -> None:
    src = "from pytest_testy import testy\ndef test_a(): testy.attach(b'x')\n"
    out = live.run(src, "--testy-attach=all")
    assert out.result.ret == 0 and out.stored == []


def test_size_cap_skips_with_note_and_still_sends(live: Live, world: World) -> None:
    src = """
import pytest
@pytest.mark.testy($c2)
def test_big(testy_attach):
    testy_attach(b"x" * 5000, name="big.bin")
    assert 0
"""
    out = live.run(src, "--testy-attach=failed", "--testy-attach-max-mb=0.002")
    files = names(out, world.cases["c2"])
    assert "big.bin" not in files and f"testy-case-{world.cases['c2']}.txt" in files
    out.result.stdout.fnmatch_lines(["*big.bin*over*"])


def test_user_files_are_uploaded_on_passed_cases_in_failed_mode(live: Live, world: World) -> None:
    src = """
import pytest
@pytest.mark.testy($c1)
def test_ok(testy_attach):
    testy_attach(b'evidence', name='proof.txt')

@pytest.mark.testy($c2)
def test_ok2(): pass
"""
    out = live.run(src, "--testy-attach=failed")
    c = world.cases
    assert names(out, c["c1"]) == {"proof.txt"}  # no auto failure report for passed cases
    assert out.one(c["c2"])["attachments"] == []
    assert live.run(src, "--testy-attach=none").stored[0]["attachments"] == []


def test_any_utf8_attachment_is_redacted_binary_is_untouched(
    live: Live, world: World, token: str
) -> None:
    src = f"""
import pytest

@pytest.mark.testy($c1)
def test_a(testy_attach):
    testy_attach(b'{{"auth": "{token}"}}', name="trace.har")
    testy_attach(b"k: {token}", name="conf.yaml")
    testy_attach(b"TOKEN={token}", name=".env")
    testy_attach(b"nameless {token}")
    testy_attach(b"\\x89PNG\\x00{token}\\xff", name="img.png", mime="image/png")
"""
    files = live.run(src, "--testy-attach=all").one(world.cases["c1"]).files()
    for name in ("trace.har", "conf.yaml", ".env", "attachment.bin"):
        assert token.encode() not in files[name][0] and b"***" in files[name][0], name
    assert token.encode() in files["img.png"][0]  # binary: left byte-exact


def test_testy_attach_fixture_is_available_via_the_shim(
    live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    live.pytester.makeconftest('pytest_plugins = ["testy_plugin"]\n')
    src = "import pytest\n@pytest.mark.testy($c1)\ndef test_a(testy_attach):\n    testy_attach(b'x', name='s.bin')\n"
    out = live.run(src, "--testy-attach=all")
    assert out.result.ret == 0
    assert "s.bin" in out.one(world.cases["c1"]).files()


def temp_dirs() -> set[str]:
    return set(glob.glob(os.path.join(tempfile.gettempdir(), "testy-attach-*")))


def test_xdist_worker_attachments_reach_controller_and_temp_is_cleaned(
    live: Live, world: World
) -> None:
    pytest.importorskip("xdist")
    before = temp_dirs()
    src = """
import pytest

@pytest.mark.testy($c1)
def test_a(tmp_path, testy_attach):
    p = tmp_path / "log.txt"
    p.write_text("from worker path")
    testy_attach(p)
    testy_attach(b"from worker bytes", name="bytes.bin")

@pytest.mark.testy($c2)
def test_b(testy_attach):
    testy_attach(b"b-bytes", name="b.bin")
    assert 0
"""
    out = live.run(src, "-n", "2", "--testy-attach=all")
    c = world.cases
    first, second = out.one(c["c1"]).files(), out.one(c["c2"]).files()
    assert first["log.txt"][0] == b"from worker path"
    assert first["bytes.bin"][0] == b"from worker bytes" and "b.bin" in second
    assert f"testy-case-{c['c2']}.txt" in second
    assert temp_dirs() == before


def test_xdist_temp_files_are_removed_even_when_reporting_is_disabled(
    live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("xdist")
    before = temp_dirs()
    live.configure("token")
    monkeypatch.setenv("TESTY_TOKEN", "wrong-token-1234")  # the login fails after workers ran
    live.pytester.makepyfile(
        test_sample=world.sub(
            "import pytest\n@pytest.mark.testy($c1)\ndef test_a(testy_attach):\n"
            "    testy_attach(b'bytes-from-worker', name='w.bin')\n"
        )
    )
    live.pytester.runpytest(
        "--testy", f"--testy-plan={world.plan}", "-n", "2", "--testy-attach=all"
    )
    assert temp_dirs() == before


def test_rerun_attempts_do_not_leak_temp_copies_or_duplicate_files(
    live: Live, world: World
) -> None:
    pytest.importorskip("pytest_rerunfailures")
    src = """
import pytest, pathlib
C = pathlib.Path(__file__).with_name("cnt")

@pytest.mark.testy($c1)
def test_flaky(testy_attach):
    testy_attach(b"attempt", name="a.bin")
    n = int(C.read_text()) if C.exists() else 0
    C.write_text(str(n + 1))
    assert n >= 2
"""
    before = temp_dirs()
    out = live.run(src, "--reruns", "2", "--testy-attach=all")
    assert temp_dirs() == before
    stored = out.one(world.cases["c1"])
    assert stored.status == "Passed"
    assert [a["filename"] for a in stored["attachments"]].count("a.bin") == 1
