"""Configuration: CLI options > environment variables > ini options."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlsplit

import pytest

from pytest_testy.status import DEFAULT_STATUS_MAP, merge_status_map, parse_status_entries

T = TypeVar("T")

DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_COMMENT_LENGTH = 4000

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class ConfigError(ValueError):
    """Invalid or incomplete plugin configuration."""


def add_options(parser: pytest.Parser) -> None:
    group = parser.getgroup("testy", "TestY TMS integration")
    group.addoption("--testy", action="store_true", default=False, help="Report results to TestY")
    group.addoption("--testy-plan", dest="testy_plan", default=None, help="TestY test plan id")
    group.addoption("--testy-url", dest="testy_url", default=None, help="TestY base URL")
    group.addoption("--testy-project", dest="testy_project", default=None, help="TestY project id")
    group.addoption(
        "--testy-verify-ssl",
        dest="testy_verify_ssl",
        default=None,
        help="true, false or a path to a CA bundle",
    )
    group.addoption("--testy-timeout", dest="testy_timeout", default=None, help="HTTP timeout, s")
    group.addoption(
        "--testy-max-comment",
        dest="testy_max_comment",
        default=None,
        help=f"Maximum comment length (default {DEFAULT_MAX_COMMENT_LENGTH})",
    )
    group.addoption(
        "--testy-status",
        dest="testy_status",
        action="append",
        default=None,
        metavar="KEY=NAME",
        help="Override outcome->status mapping, e.g. error=Blocked (repeatable)",
    )
    group.addoption(
        "--testy-dry-run",
        dest="testy_dry_run",
        action="store_true",
        default=None,
        help="Log what would be sent; make no network calls",
    )
    group.addoption(
        "--testy-strict",
        dest="testy_strict",
        action="store_true",
        default=None,
        help="Fail the session on configuration, authentication or network errors",
    )
    parser.addini("testy_url", "TestY base URL")
    parser.addini("testy_project_id", "TestY project id")
    parser.addini("testy_plan", "TestY test plan id")
    parser.addini("testy_verify_ssl", "true, false or a path to a CA bundle")
    parser.addini("testy_timeout", "HTTP timeout in seconds")
    parser.addini("testy_max_comment_length", "Maximum result comment length")
    parser.addini(
        "testy_status_map", "Outcome to status name overrides (key=Name)", type="linelist"
    )
    parser.addini("testy_dry_run", "true/false")
    parser.addini("testy_strict", "true/false")


def parse_bool(value: str, name: str) -> bool:
    lowered = value.strip().lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise ConfigError(f"{name}: expected true/false, got {value!r}")


def _ini(config: pytest.Config, name: str) -> str:
    value = config.getini(name)
    return str(value).strip() if value else ""


def _pick(config: pytest.Config, environ: Mapping[str, str], opt: str, env: str, ini: str) -> str:
    """First non-empty value of CLI option, env var, ini option."""
    cli = config.getoption(opt, default=None)
    if cli is not None and str(cli).strip():
        return str(cli).strip()
    from_env = environ.get(env, "").strip()
    if from_env:
        return from_env
    return _ini(config, ini)


def resolve_bool(
    config: pytest.Config, environ: Mapping[str, str], opt: str, env: str, ini: str
) -> bool:
    cli = config.getoption(opt, default=None)
    if cli is not None:
        return bool(cli)
    raw = environ.get(env, "").strip() or _ini(config, ini)
    return parse_bool(raw, env) if raw else False


def load_dotenv_values(config: pytest.Config) -> dict[str, str]:
    """Read ``.env`` (rootdir, then cwd) without touching ``os.environ``.

    Equivalent to ``load_dotenv(override=False)`` for this plugin's purposes: real
    environment variables always win. Returns {} if python-dotenv is not installed.
    """
    try:
        from dotenv import dotenv_values
    except ImportError:
        return {}
    for directory in (Path(str(config.rootpath)), Path.cwd()):
        candidate = directory / ".env"
        if candidate.is_file():
            return {k: v for k, v in dotenv_values(candidate).items() if v is not None}
    return {}


def build_environ(config: pytest.Config) -> dict[str, str]:
    return {**load_dotenv_values(config), **os.environ}


def _parse_positive_int(value: str, name: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {value!r}") from None
    if number <= 0:
        raise ConfigError(f"{name} must be positive, got {number}")
    return number


def _parse_verify(value: str) -> bool | str:
    if not value:
        return True
    lowered = value.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    if os.path.exists(value):
        return value
    raise ConfigError(
        f"TESTY_VERIFY_SSL must be true, false or an existing CA bundle path, got {value!r}"
    )


@dataclass
class PluginConfig:
    url: str = ""
    project_id: int | None = None
    plan_id: int | None = None
    token: str | None = field(default=None, repr=False)
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    verify: bool | str = True
    timeout: float = DEFAULT_TIMEOUT
    max_comment_length: int = DEFAULT_MAX_COMMENT_LENGTH
    status_map: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_STATUS_MAP))
    dry_run: bool = False
    strict: bool = False

    @property
    def auth_mode(self) -> str:
        return "token" if self.token else "jwt"

    @property
    def secrets(self) -> list[str]:
        return [s for s in (self.token, self.password) if s]

    @classmethod
    def from_pytest(cls, config: pytest.Config, environ: Mapping[str, str]) -> PluginConfig:
        """Resolve and validate. Raises :class:`ConfigError` listing every problem found."""
        errors: list[str] = []

        def attempt(_label: str, fn: Callable[[], T]) -> T | None:
            try:
                return fn()
            except ConfigError as exc:
                errors.append(str(exc))
                return None

        dry_run = bool(
            attempt(
                "dry_run",
                lambda: resolve_bool(
                    config, environ, "testy_dry_run", "TESTY_DRY_RUN", "testy_dry_run"
                ),
            )
        )
        strict = bool(
            attempt(
                "strict",
                lambda: resolve_bool(
                    config, environ, "testy_strict", "TESTY_STRICT", "testy_strict"
                ),
            )
        )

        url = _pick(config, environ, "testy_url", "TESTY_URL", "testy_url").rstrip("/")
        project_raw = _pick(
            config, environ, "testy_project", "TESTY_PROJECT_ID", "testy_project_id"
        )
        plan_raw = _pick(config, environ, "testy_plan", "TESTY_PLAN_ID", "testy_plan")
        token = environ.get("TESTY_TOKEN", "").strip() or None
        username = environ.get("TESTY_USERNAME", "").strip() or None
        password = environ.get("TESTY_PASSWORD") or None

        if url:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                errors.append(f"TESTY_URL must be an http(s) URL, got {url!r}")
            elif parts.username or parts.password:
                errors.append("TESTY_URL must not contain credentials")

        project_id = plan_id = None
        if project_raw:
            project_id = attempt(
                "project", lambda: _parse_positive_int(project_raw, "TESTY_PROJECT_ID")
            )
        if plan_raw:
            plan_id = attempt("plan", lambda: _parse_positive_int(plan_raw, "--testy-plan"))

        timeout = DEFAULT_TIMEOUT
        timeout_raw = _pick(config, environ, "testy_timeout", "TESTY_TIMEOUT", "testy_timeout")
        if timeout_raw:
            try:
                timeout = float(timeout_raw)
                if timeout <= 0:
                    raise ValueError
            except ValueError:
                errors.append(f"TESTY_TIMEOUT must be a positive number, got {timeout_raw!r}")
                timeout = DEFAULT_TIMEOUT

        max_len = DEFAULT_MAX_COMMENT_LENGTH
        max_raw = _pick(
            config,
            environ,
            "testy_max_comment",
            "TESTY_MAX_COMMENT_LENGTH",
            "testy_max_comment_length",
        )
        if max_raw:
            parsed = attempt(
                "max", lambda: _parse_positive_int(max_raw, "TESTY_MAX_COMMENT_LENGTH")
            )
            if parsed is not None:
                max_len = parsed

        verify: bool | str = True
        verify_raw = _pick(
            config, environ, "testy_verify_ssl", "TESTY_VERIFY_SSL", "testy_verify_ssl"
        )
        if verify_raw:
            parsed_verify = attempt("verify", lambda: _parse_verify(verify_raw))
            if parsed_verify is not None:
                verify = parsed_verify

        status_map = dict(DEFAULT_STATUS_MAP)
        try:
            status_map = merge_status_map(
                parse_status_entries(config.getini("testy_status_map") or []),
                parse_status_entries(
                    [e for e in environ.get("TESTY_STATUS_MAP", "").split(",") if e.strip()]
                ),
                parse_status_entries(config.getoption("testy_status", default=None) or []),
            )
        except ValueError as exc:
            errors.append(str(exc))

        if not dry_run:
            if not url:
                errors.append("TESTY_URL (or --testy-url) is required")
            if project_id is None and not project_raw:
                errors.append("TESTY_PROJECT_ID (or --testy-project) is required")
            if plan_id is None and not plan_raw:
                errors.append("--testy-plan (or TESTY_PLAN_ID) is required")
            if not token and not (username and password):
                errors.append("set TESTY_TOKEN, or both TESTY_USERNAME and TESTY_PASSWORD")

        if errors:
            raise ConfigError("; ".join(errors))

        return cls(
            url=url,
            project_id=project_id,
            plan_id=plan_id,
            token=token,
            username=username,
            password=password,
            verify=verify,
            timeout=timeout,
            max_comment_length=max_len,
            status_map=status_map,
            dry_run=dry_run,
            strict=strict,
        )
