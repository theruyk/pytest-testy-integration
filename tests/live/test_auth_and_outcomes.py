"""Logging in (token, JWT, wrong password) and how pytest outcomes map to TestY statuses."""

from __future__ import annotations

import pytest

from tests.live.conftest import LIVE_USER, Live, World

SAMPLE = """
import pytest

@pytest.mark.testy($c1)
def test_passes():
    pass

@pytest.mark.testy($c2)
def test_fails():
    assert 1 == 2

@pytest.mark.testy($c3)
@pytest.mark.parametrize("n", [1, 2])
def test_param(n):
    if n == 2:
        pytest.skip("nope")

def test_unlinked():
    pass
"""
PASSING = "import pytest\n@pytest.mark.testy($c1)\ndef test_ok():\n    pass\n"


def test_personal_token_full_flow(live: Live, world: World) -> None:
    out = live.run(SAMPLE, auth="token")
    c = world.cases
    assert out.result.ret == 1  # test_fails keeps its own exit code
    # Failed beats Skipped beats Passed for a case that has several tests
    assert out.statuses() == {c["c1"]: "Passed", c["c2"]: "Failed", c["c3"]: "Skipped"}
    assert all(s.comment.startswith("pytest:") for s in out.stored)
    assert all(s["project"] == world.project for s in out.stored)
    out.result.stdout.fnmatch_lines(["*results sent: 3, failed: 0, cases not in plan: 0*"])


def test_jwt_login(live: Live, world: World) -> None:
    out = live.run(SAMPLE, auth="jwt")
    c = world.cases
    assert out.statuses() == {c["c1"]: "Passed", c["c2"]: "Failed", c["c3"]: "Skipped"}
    assert "persistent" not in out.out  # no fallback to /api/token/obtain/ was needed
    assert all(s["username"] == LIVE_USER for s in out.stored)  # stored as the logged-in user


def test_token_and_jwt_store_the_same_thing(live: Live, world: World) -> None:
    a = live.run(PASSING, auth="token")
    b = live.run(PASSING, auth="jwt")
    assert a.statuses() == b.statuses() == {world.cases["c1"]: "Passed"}


def test_wrong_password_nonstrict_keeps_exit_code_and_sends_nothing(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    live.configure("jwt")
    monkeypatch.setenv("TESTY_PASSWORD", "wrong-password-xyz")
    live.pytester.makepyfile(test_sample=live.world.sub(PASSING))
    before = live.api.last_result_id(live.project)
    result = live.pytester.runpytest("--testy", f"--testy-plan={live.world.plan}")
    assert result.ret == 0
    assert "wrong-password-xyz" not in result.stdout.str() + result.stderr.str()
    assert live.stored_since(before) == []


def test_wrong_password_strict_is_a_usage_error(
    live: Live, monkeypatch: pytest.MonkeyPatch
) -> None:
    live.configure("jwt")
    monkeypatch.setenv("TESTY_PASSWORD", "wrong-password-xyz")
    live.pytester.makepyfile(test_sample=live.world.sub(PASSING))
    result = live.pytester.runpytest("--testy", f"--testy-plan={live.world.plan}", "--testy-strict")
    assert result.ret == 4


def test_wrong_token_nonstrict_vs_strict(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    live.configure("token")
    monkeypatch.setenv("TESTY_TOKEN", "0123456789abcdef-not-a-token")
    live.pytester.makepyfile(test_sample=live.world.sub(PASSING))
    args = ("--testy", f"--testy-plan={live.world.plan}")
    assert live.pytester.runpytest(*args).ret == 0
    assert live.pytester.runpytest(*args, "--testy-strict").ret == 4


# -- outcome mapping -------------------------------------------------------------------------------
OUTCOMES = """
import pytest

@pytest.fixture
def bad_setup():
    raise RuntimeError("setup boom")

@pytest.fixture
def bad_teardown():
    yield
    raise RuntimeError("teardown boom")

@pytest.mark.testy($c1)
def test_pass(): pass

@pytest.mark.testy($c2)
def test_fail(): assert False, "call boom"

@pytest.mark.testy($c3)
def test_setup_error(bad_setup): pass

@pytest.mark.testy($c4)
def test_teardown_error(bad_teardown): pass

@pytest.mark.testy($c5)
def test_skip(): pytest.skip("not today")

@pytest.mark.testy($c6)
@pytest.mark.xfail(reason="known bug")
def test_xfail(): assert False
"""


def test_outcome_mapping(live: Live, world: World) -> None:
    out = live.run(OUTCOMES)
    c = world.cases
    assert out.statuses() == {
        c["c1"]: "Passed",
        c["c2"]: "Failed",
        c["c3"]: "Broken",  # an error in setup is not a failed assertion
        c["c4"]: "Broken",
        c["c5"]: "Skipped",
        c["c6"]: "Skipped",  # xfail counts as skipped
    }
    assert "call boom" in out.one(c["c2"]).comment
    assert "setup boom" in out.one(c["c3"]).comment
    assert "not today" in out.one(c["c5"]).comment


def test_xpass_and_strict_xpass(live: Live, world: World) -> None:
    src = """
import pytest

@pytest.mark.testy($c1)
@pytest.mark.xfail(reason="fixed already")
def test_xpass(): pass

@pytest.mark.testy($c2)
@pytest.mark.xfail(reason="fixed already", strict=True)
def test_xpass_strict(): pass
"""
    out = live.run(src)
    assert out.statuses() == {world.cases["c1"]: "Passed", world.cases["c2"]: "Failed"}


def test_status_map_override(live: Live, world: World) -> None:
    src = """
import pytest

@pytest.fixture
def boom():
    raise RuntimeError("x")

@pytest.mark.testy($c1)
def test_a(boom): pass
"""
    live.configure("token")
    live.monkeypatch.setenv("TESTY_STATUS_MAP", "error=Blocked")
    out = live.run(src)
    assert out.statuses() == {world.cases["c1"]: "Blocked"}


def test_parametrized_tests_and_a_case_shared_between_tests(live: Live, world: World) -> None:
    src = """
import pytest

@pytest.mark.testy($c1)
@pytest.mark.parametrize("n", [1, 2, 3])
def test_param(n):
    assert n != 2

@pytest.mark.testy($c2)
def test_shared_a(): pass

@pytest.mark.testy($c2)
def test_shared_b(): assert 0

@pytest.mark.testy($c3)
class TestGroup:
    def test_one(self): pass
    def test_two(self): pytest.skip("later")

@pytest.mark.testy($c4)
@pytest.mark.testy($c5)
def test_one_test_two_cases(): pass
"""
    out = live.run(src)
    c = world.cases
    assert out.statuses() == {
        c["c1"]: "Failed",  # one of three parametrized runs failed
        c["c2"]: "Failed",  # a case shared between tests: the worst outcome wins, sent once
        c["c3"]: "Skipped",
        c["c4"]: "Passed",
        c["c5"]: "Passed",
    }
    assert "test_param[2]" in out.one(c["c1"]).comment  # the comment names the failing run
    out.result.stdout.fnmatch_lines(["*results sent: 5, failed: 0*"])


def test_case_missing_from_plan_is_reported(live: Live, world: World) -> None:
    src = """
import pytest

@pytest.mark.testy($c1)
def test_in_plan(): pass

@pytest.mark.testy($out)
def test_not_in_plan(): pass
"""
    out = live.run(src)
    assert out.statuses() == {world.cases["c1"]: "Passed"}
    out.result.stdout.fnmatch_lines(
        [f"*case ids not found in plan {world.plan}: {world.cases['out']}*"]
    )
    assert out.result.ret == 0
