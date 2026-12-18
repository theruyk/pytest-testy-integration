"""CI metadata (read from environment variables only) and user-defined result attributes."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from string import Formatter
from typing import Any

MAX_VALUE_LENGTH = 500
_TRUTHY = {"1", "true", "yes", "on"}


@dataclass
class CiInfo:
    provider: str = ""
    build_url: str = ""
    job_id: str = ""
    build_id: str = ""
    commit: str = ""
    branch: str = ""
    environment: str = ""

    def attributes(self) -> dict[str, str]:
        pairs = {
            "ci_provider": self.provider,
            "ci_build_url": self.build_url,
            "ci_job_id": self.job_id,
            "ci_pipeline_id": self.build_id,
            "ci_commit_sha": self.commit,
            "ci_branch": self.branch,
            "ci_environment": self.environment,
        }
        return {k: v for k, v in pairs.items() if v}


def _first(environ: Mapping[str, str], *names: str) -> str:
    for name in names:
        value = environ.get(name, "").strip()
        if value:
            return value[:MAX_VALUE_LENGTH]
    return ""


def detect_ci(environ: Mapping[str, str]) -> CiInfo:
    """Recognise GitHub Actions, GitLab CI, Jenkins and TeamCity, else a generic fallback.

    Only a fixed list of non-secret variable names is read; tokens are never touched.
    """
    env = environ
    environment = _first(env, "TESTY_ENVIRONMENT", "CI_ENVIRONMENT_NAME")
    generic_url = _first(env, "CI_BUILD_URL", "BUILD_URL")
    generic_commit = _first(env, "CI_COMMIT_SHA", "GIT_COMMIT", "COMMIT_SHA")
    generic_branch = _first(env, "BRANCH_NAME", "GIT_BRANCH")
    if env.get("GITHUB_ACTIONS", "").lower() == "true":
        server, repo, run = (
            _first(env, "GITHUB_SERVER_URL"),
            _first(env, "GITHUB_REPOSITORY"),
            _first(env, "GITHUB_RUN_ID"),
        )
        url = f"{server}/{repo}/actions/runs/{run}" if server and repo and run else ""
        return CiInfo(
            "github",
            url,
            _first(env, "GITHUB_JOB"),
            run,
            _first(env, "GITHUB_SHA"),
            _first(env, "GITHUB_HEAD_REF", "GITHUB_REF_NAME"),
            environment,
        )
    if env.get("GITLAB_CI", "").strip():
        return CiInfo(
            "gitlab",
            _first(env, "CI_JOB_URL", "CI_PIPELINE_URL"),
            _first(env, "CI_JOB_ID"),
            _first(env, "CI_PIPELINE_ID"),
            _first(env, "CI_COMMIT_SHA"),
            _first(
                env, "CI_COMMIT_BRANCH", "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME", "CI_COMMIT_REF_NAME"
            ),
            environment,
        )
    if env.get("JENKINS_URL", "").strip():
        return CiInfo(
            "jenkins",
            _first(env, "BUILD_URL"),
            _first(env, "JOB_NAME"),
            _first(env, "BUILD_NUMBER"),
            _first(env, "GIT_COMMIT"),
            _first(env, "CHANGE_BRANCH", "BRANCH_NAME", "GIT_BRANCH"),
            environment,
        )
    if env.get("TEAMCITY_VERSION", "").strip():
        return CiInfo(
            "teamcity",
            generic_url,
            _first(env, "TEAMCITY_BUILDCONF_NAME"),
            _first(env, "BUILD_NUMBER"),
            _first(env, "BUILD_VCS_NUMBER", "GIT_COMMIT"),
            generic_branch,
            environment,
        )
    generic = CiInfo(
        "ci" if env.get("CI", "").strip().lower() in _TRUTHY else "",
        generic_url,
        _first(env, "CI_JOB_ID", "JOB_ID"),
        _first(env, "CI_PIPELINE_ID", "BUILD_ID", "BUILD_NUMBER"),
        generic_commit,
        generic_branch,
        environment,
    )
    if not (generic.provider or generic.attributes()):
        return CiInfo()
    return generic


def sanitize_key(key: str) -> str:
    """TestY rejects attribute keys that contain a comma."""
    return key.replace(",", "_").strip()


def parse_attrs(entries: Iterable[str]) -> dict[str, str]:
    """Parse ``key=value`` strings. Raises ``ValueError`` on a malformed entry."""
    result: dict[str, str] = {}
    for entry in entries:
        key, sep, value = entry.partition("=")
        key = sanitize_key(key)
        if not sep or not key:
            raise ValueError(f"invalid attribute {entry!r}, expected key=value")
        result[key] = value.strip()
    return result


def split_env_attrs(text: str) -> list[str]:
    """``a=1,b=x,y`` -> ``["a=1", "b=x,y"]`` (a piece without ``=`` continues the last value)."""
    entries: list[str] = []
    for piece in text.split(","):
        if "=" in piece or not entries:
            entries.append(piece)
        else:
            entries[-1] += "," + piece
    return [e for e in entries if e.strip()]


class _SafeVars(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return ""


def template_vars(environ: Mapping[str, str], plan_id: int | None) -> dict[str, str]:
    ci = detect_ci(environ)
    return {
        "plan": str(plan_id or ""),
        "date": date.today().isoformat(),
        "build": ci.build_id,
        "build_url": ci.build_url,
        "job": ci.job_id,
        "commit": ci.commit,
        "branch": ci.branch,
        "environment": ci.environment,
        "provider": ci.provider,
    }


def render_template(template: str, variables: Mapping[str, Any], name: str) -> str:
    """Format ``{plan}``/``{date}``/``{build}``... Unknown or unset variables become empty."""
    try:
        for _, field, _, _ in Formatter().parse(template):
            if field is not None and not re.fullmatch(r"\w*", field):
                raise ValueError(f"unsupported field {{{field}}}")
        return template.format_map(_SafeVars({k: str(v) for k, v in variables.items()})).strip()
    except (ValueError, IndexError, KeyError) as exc:
        raise ValueError(f"{name}: invalid template {template!r} ({exc})") from None
