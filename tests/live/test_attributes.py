"""CI metadata, ``--testy-attr`` and projects that require a result attribute."""

from __future__ import annotations

import pytest

from tests.live.conftest import Live, RequiredWorld, World

ONE = "import pytest\n@pytest.mark.testy($c1)\ndef test_a(): pass\n"
GITHUB = {
    "GITHUB_ACTIONS": "true",
    "GITHUB_SERVER_URL": "https://github.com",
    "GITHUB_REPOSITORY": "o/r",
    "GITHUB_RUN_ID": "42",
    "GITHUB_JOB": "build",
    "GITHUB_SHA": "abc123",
    "GITHUB_REF_NAME": "main",
    "GITHUB_TOKEN": "ghs_NEVER_READ",
}


def attrs(live: Live, world: World, *args: str) -> dict[str, str]:
    return dict(live.run(ONE, *args).one(world.cases["c1"])["attributes"])


def test_ci_meta_is_sent_by_default_and_can_be_disabled(
    live: Live, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in GITHUB.items():
        monkeypatch.setenv(key, value)
    sent = attrs(live, world)
    assert sent["ci_build_url"] == "https://github.com/o/r/actions/runs/42"
    assert sent["ci_commit_sha"] == "abc123" and sent["ci_provider"] == "github"
    assert sent["pytest_nodeids"]
    assert "ghs_NEVER_READ" not in str(sent)  # CI tokens are never read
    assert list(attrs(live, world, "--testy-no-ci-meta")) == ["pytest_nodeids"]


def test_user_attrs_from_cli_env_ini_and_redaction(
    live: Live, world: World, monkeypatch: pytest.MonkeyPatch, token: str
) -> None:
    monkeypatch.setenv("TESTY_ATTRS", "team=qa,stand=blue,green")
    live.pytester.makeini("[pytest]\ntesty_attrs =\n    owner=ini\n    team=ini\n")
    sent = attrs(live, world, "--testy-attr", "bad,key=1", f"--testy-attr=url=https://x/?t={token}")
    assert sent["team"] == "qa" and sent["owner"] == "ini"  # env beats ini
    assert sent["stand"] == "blue,green"
    assert sent["bad_key"] == "1"  # commas are not allowed in keys
    assert token not in sent["url"] and "***" in sent["url"]


def test_nodeids_in_attributes_are_redacted(live: Live, world: World, token: str) -> None:
    src = f'import pytest\n@pytest.mark.testy($c1)\n@pytest.mark.parametrize("v", ["{token}"])\ndef test_a(v): pass\n'
    sent = dict(live.run(src).one(world.cases["c1"])["attributes"])
    assert token not in str(sent) and "***" in str(sent)


# -- a project that requires an attribute ---------------------------------------------------------------
def required_source(rw: RequiredWorld) -> str:
    return f"import pytest\n@pytest.mark.testy({rw.cases[0]})\ndef test_a(): pass\n"


def test_required_attribute_missing_fails_the_send_and_says_how_to_fix_it(
    live: Live, required_world: RequiredWorld
) -> None:
    rw = required_world
    out = live.run(required_source(rw), plan=rw.plan, project=rw.project)
    assert out.stored == []  # TestY refused the result
    out.result.stdout.fnmatch_lines(
        [
            "*project requires result attributes build_owner*--testy-attr*",
            "*results sent: 0, failed: 1*",
        ]
    )
    assert out.result.ret == 0  # non-strict: the run's own exit code is kept
    strict = live.run(required_source(rw), "--testy-strict", plan=rw.plan, project=rw.project)
    assert strict.result.ret == 1 and strict.stored == []


def test_required_attribute_given_with_testy_attr_is_stored(
    live: Live, required_world: RequiredWorld
) -> None:
    rw = required_world
    out = live.run(
        required_source(rw), "--testy-attr=build_owner=ci-team", plan=rw.plan, project=rw.project
    )
    (stored,) = out.stored
    assert stored["attributes"]["build_owner"] == "ci-team" and stored.status == "Passed"
    out.result.stdout.fnmatch_lines(["*results sent: 1, failed: 0*"])


def test_required_attribute_given_with_the_environment(
    live: Live, required_world: RequiredWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    rw = required_world
    monkeypatch.setenv("TESTY_ATTRS", "build_owner=from-env")
    out = live.run(required_source(rw), plan=rw.plan, project=rw.project)
    assert [s["attributes"]["build_owner"] for s in out.stored] == ["from-env"]


def test_invalid_attr_is_a_config_error(live: Live, world: World) -> None:
    out = live.run(ONE, "--testy-attr=oops")
    out.result.stdout.fnmatch_lines(["*invalid attribute*reporting disabled*"])
    assert out.stored == []
