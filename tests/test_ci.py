"""CI metadata, --testy-attr and result attributes."""

from __future__ import annotations

import pytest

from pytest_testy.ci import (
    detect_ci,
    parse_attrs,
    render_template,
    sanitize_key,
    split_env_attrs,
    template_vars,
)
from tests.fake_testy import FakeServer
from tests.helpers import go, posted

ONE = "import pytest\n@pytest.mark.testy(1156)\ndef test_a(): pass\n"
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


def test_detects_github_and_never_reads_tokens() -> None:
    info = detect_ci(GITHUB)
    assert info.attributes() == {
        "ci_provider": "github",
        "ci_build_url": "https://github.com/o/r/actions/runs/42",
        "ci_job_id": "build",
        "ci_pipeline_id": "42",
        "ci_commit_sha": "abc123",
        "ci_branch": "main",
    }
    assert "ghs_NEVER_READ" not in str(info.attributes())


def test_detects_gitlab_jenkins_teamcity_and_generic() -> None:
    gl = detect_ci(
        {
            "GITLAB_CI": "true",
            "CI_JOB_URL": "https://gl/j/1",
            "CI_JOB_ID": "1",
            "CI_PIPELINE_ID": "9",
            "CI_COMMIT_SHA": "d",
            "CI_COMMIT_BRANCH": "dev",
            "CI_ENVIRONMENT_NAME": "staging",
        }
    )
    assert (gl.provider, gl.build_id, gl.branch, gl.environment) == (
        "gitlab",
        "9",
        "dev",
        "staging",
    )
    jk = detect_ci(
        {"JENKINS_URL": "https://j", "BUILD_URL": "https://j/1/", "BUILD_NUMBER": "1",
         "GIT_COMMIT": "c", "GIT_BRANCH": "origin/x", "JOB_NAME": "job"}
    )  # fmt: skip
    assert (jk.provider, jk.build_url, jk.job_id, jk.branch) == (
        "jenkins",
        "https://j/1/",
        "job",
        "origin/x",
    )
    tc = detect_ci({"TEAMCITY_VERSION": "2024", "BUILD_NUMBER": "7", "BUILD_VCS_NUMBER": "sha"})
    assert (tc.provider, tc.build_id, tc.commit) == ("teamcity", "7", "sha")
    generic = detect_ci({"CI": "true", "CI_COMMIT_SHA": "z", "TESTY_ENVIRONMENT": "qa"})
    assert (generic.provider, generic.commit, generic.environment) == ("ci", "z", "qa")
    assert detect_ci({}).attributes() == {}


def test_attr_parsing_and_comma_free_keys() -> None:
    assert parse_attrs(["a=1", "b = x=y"]) == {"a": "1", "b": "x=y"}
    assert parse_attrs(["a,b=1"]) == {"a_b": "1"}
    assert sanitize_key("x,y") == "x_y"
    with pytest.raises(ValueError, match="key=value"):
        parse_attrs(["novalue"])
    assert split_env_attrs("a=1,b=x,y,c=3") == ["a=1", "b=x,y", "c=3"]


def test_templates_use_ci_vars_and_forgive_unknown() -> None:
    variables = template_vars(GITHUB, 7)
    assert render_template("p{plan}-b{build}-{nope}", variables, "n") == "p7-b42-"
    with pytest.raises(ValueError, match="invalid template"):
        render_template("{}", variables, "n")
    with pytest.raises(ValueError, match="invalid template"):
        render_template("{plan.__class__}", variables, "n")


def test_ci_meta_is_sent_by_default_and_can_be_disabled(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key, value in GITHUB.items():
        monkeypatch.setenv(key, value)
    go(pytester, ONE)
    attrs = posted(server)[6156]["attributes"]
    assert attrs["ci_build_url"] == "https://github.com/o/r/actions/runs/42"
    assert attrs["ci_commit_sha"] == "abc123" and attrs["pytest_nodeids"]
    assert "ci_token" not in attrs and "ghs_NEVER_READ" not in str(attrs)
    server.state.results.clear()
    go(pytester, ONE, "--testy-no-ci-meta")
    assert list(posted(server)[6156]["attributes"]) == ["pytest_nodeids"]


def test_user_attrs_from_cli_env_ini_and_redaction(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TESTY_ATTRS", "team=qa,stand=blue,green")
    pytester.makeini("[pytest]\ntesty_attrs =\n    owner=ini\n    team=ini\n")
    leak = f"--testy-attr=url=https://x/?t={server.state.api_token}"
    go(pytester, ONE, "--testy-attr", "bad,key=1", leak)
    attrs = posted(server)[6156]["attributes"]
    assert attrs["team"] == "qa" and attrs["owner"] == "ini"  # env beats ini
    assert attrs["stand"] == "blue,green"
    assert attrs["bad_key"] == "1"
    assert server.state.api_token not in attrs["url"] and "***" in attrs["url"]


def test_invalid_attr_is_a_config_error(pytester: pytest.Pytester, server: FakeServer) -> None:
    result = go(pytester, ONE, "--testy-attr=oops")
    result.stdout.fnmatch_lines(["*invalid attribute*reporting disabled*"])


def test_rejected_attributes_are_retried_without(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.reject_attributes = True
    result = go(pytester, ONE)
    assert "attributes" not in posted(server)[6156]
    result.stdout.fnmatch_lines(["*server rejected result field(s) attributes*"])


def test_required_attributes_missing_fails_the_send_but_cli_attr_fixes_it(
    pytester: pytest.Pytester, server: FakeServer, token_auth: None
) -> None:
    server.state.required_attributes = ["stand"]
    result = go(pytester, ONE)
    assert server.state.results == []
    result.stdout.fnmatch_lines(
        ["*project requires result attributes stand*--testy-attr*", "*results sent: 0, failed: 1*"]
    )
    assert go(pytester, ONE, "--testy-strict").ret == 1
    go(pytester, ONE, "--testy-attr=stand=blue")
    assert posted(server)[6156]["attributes"]["stand"] == "blue"
