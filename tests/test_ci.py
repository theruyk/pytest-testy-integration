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
