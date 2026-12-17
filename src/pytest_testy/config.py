"""Configuration: CLI options > environment variables > ini options."""

from __future__ import annotations

import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

import pytest
from dotenv import dotenv_values

from pytest_testy.ci import parse_attrs, render_template, split_env_attrs
from pytest_testy.status import DEFAULT_STATUS_MAP, merge_status_map, parse_status_entries

T = TypeVar("T")

DEFAULT_TIMEOUT = 30.0
DEFAULT_MAX_COMMENT_LENGTH = 4000
DEFAULT_ATTACH_MAX_MB = 20.0
ATTACH_MODES = ("none", "failed", "all")
REPORT_MODES = ("live", "session")
DURATION_UNITS = ("s", "ms")

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


class ConfigError(ValueError):
    """Invalid or incomplete plugin configuration."""


LEGACY_COPY_MESSAGE = (
    "a second plugin tried to register the same --testy options. This usually means a "
    "copied 1.x `testy_plugin.py` is still in your project: delete that file (and keep or "
    "remove `pytest_plugins = ['testy_plugin']`; the installed package provides a compatible "
    "`testy_plugin` module)."
)


def _guard_duplicates(group: pytest.OptionGroup) -> None:
    original = group.addoption

    def guarded(*names: str, **kwargs: Any) -> None:
        try:
            original(*names, **kwargs)
        except ValueError as exc:
            if "already added" in str(exc):
                raise pytest.UsageError(f"pytest-testy-integration: {LEGACY_COPY_MESSAGE}") from exc
            raise

    group.addoption = guarded  # type: ignore[method-assign]


def add_options(parser: pytest.Parser) -> None:
    group = parser.getgroup("testy", "TestY TMS integration")
    _guard_duplicates(group)  # before the first addoption: `-p testy_plugin` loads a 1.x copy first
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
    group.addoption(
        "--testy-attach",
        dest="testy_attach",
        default=None,
        metavar="none|failed|all",
        help="Attach the failure report and testy.attach files to results (default none)",
    )
    group.addoption(
        "--testy-attach-max-mb",
        dest="testy_attach_max_mb",
        default=None,
        help=f"Skip attachments larger than this (default {DEFAULT_ATTACH_MAX_MB:g})",
    )
    group.addoption(
        "--testy-only-plan",
        dest="testy_only_plan",
        action="store_true",
        default=None,
        help="Run only tests linked to cases of the plan (deselect the rest)",
    )
    group.addoption(
        "--testy-rerun-failed",
        dest="testy_rerun_failed",
        action="store_true",
        default=None,
        help="Run only tests whose case's last status in the plan is Failed/Broken",
    )
    group.addoption(
        "--testy-failed-statuses",
        dest="testy_failed_statuses",
        default=None,
        metavar="NAME,NAME",
        help="Status names counted as failed by --testy-rerun-failed (default Failed,Broken)",
    )
    group.addoption(
        "--testy-no-ci-meta",
        dest="testy_no_ci_meta",
        action="store_true",
        default=None,
        help="Do not send CI metadata (build url, commit, branch...) in result attributes",
    )
    group.addoption(
        "--testy-attr",
        dest="testy_attr",
        action="append",
        default=None,
        metavar="KEY=VALUE",
        help="Extra result attribute (repeatable)",
    )
    group.addoption(
        "--testy-report-mode",
        dest="testy_report_mode",
        default=None,
        metavar="live|session",
        help="live: send each case when done (default); session: send everything at the end",
    )
    group.addoption(
        "--testy-run-name",
        dest="testy_run_name",
        default=None,
        help="Report into the test run with this name (created if missing; TestY 2.2+). "
        "Supports {plan}, {date}, {build}, {commit}, {branch}, {job}, {environment}, {provider}",
    )
    group.addoption(
        "--testy-run-id", dest="testy_run_id", default=None, help="Report into this test run id"
    )
    group.addoption(
        "--testy-steps",
        dest="testy_steps",
        action="store_true",
        default=None,
        help="Send testy.step outcomes as steps_results (matched to the case's steps)",
    )
    group.addoption(
        "--testy-send-duration",
        dest="testy_send_duration",
        action="store_true",
        default=None,
        help="Send execution_time (TestY defines no unit; seconds by default)",
    )
    group.addoption(
        "--testy-duration-unit",
        dest="testy_duration_unit",
        default=None,
        metavar="s|ms",
        help="Unit of execution_time (default s)",
    )
    group.addoption(
        "--testy-include-child-plans",
        dest="testy_include_child_plans",
        action="store_true",
        default=None,
        help="Also load tests of the plan's descendant plans",
    )
    group.addoption(
        "--testy-allure-url",
        dest="testy_allure_url",
        default=None,
        help="Link template added to comments when allure-pytest is active (e.g. {build})",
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
    parser.addini("testy_attach", "none, failed or all")
    parser.addini("testy_attach_max_mb", "Maximum attachment size in MB")
    parser.addini("testy_only_plan", "true/false")
    parser.addini("testy_rerun_failed", "true/false")
    parser.addini("testy_failed_statuses", "Status names for --testy-rerun-failed (comma list)")
    parser.addini("testy_ci_meta", "true/false (default true)")
    parser.addini("testy_attrs", "Extra result attributes (key=value)", type="linelist")
    parser.addini("testy_report_mode", "live or session")
    parser.addini("testy_run_name", "Test run name template")
    parser.addini("testy_run_id", "Test run id")
    parser.addini("testy_steps", "true/false")
    parser.addini("testy_send_duration", "true/false")
    parser.addini("testy_duration_unit", "s or ms")
    parser.addini("testy_include_child_plans", "true/false")
    parser.addini("testy_allure_url", "Allure link template")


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


def _search_roots(config: pytest.Config) -> list[Path]:
    roots = [Path(str(config.rootpath))]
    base = Path(str(config.invocation_params.dir))
    for arg in config.args:
        candidate = base / arg.split("::")[0]
        if candidate.exists():
            roots.append(candidate if candidate.is_dir() else candidate.parent)
    roots.append(Path.cwd())
    return list(dict.fromkeys(roots))


def _project_dirs(start: Path) -> list[Path]:
    """Directories whose ``.env`` may be used for ``start``: up to the first VCS root.

    The walk stops at a VCS root (``.git``/``.hg``) and never includes ``$HOME`` or anything
    above it. Without a VCS root only ``start`` itself counts (nothing at all if that is
    ``$HOME``), so a ``.env`` planted in a parent directory cannot reconfigure a project.
    """
    home = Path.home()
    chain: list[Path] = []
    for directory in (start, *start.parents):
        if directory == home:
            break
        chain.append(directory)
        if (directory / ".git").exists() or (directory / ".hg").exists():
            return chain
    return [] if start == home else [start]


def find_dotenv(config: pytest.Config) -> tuple[Path | None, list[Path]]:
    """First ``.env`` found walking upward from rootdir, test paths, then cwd (bounded, see above).

    Returns (file or None, the directories the search started from).
    """
    roots = _search_roots(config)
    for root in roots:
        for directory in _project_dirs(root):
            candidate = directory / ".env"
            if candidate.is_file():
                return candidate, roots
    return None, roots


class Environ(dict[str, str]):
    """``os.environ`` merged over ``.env``; ``from_dotenv`` lists keys only the ``.env`` set."""

    from_dotenv: frozenset[str] = frozenset()


def build_environ(config: pytest.Config) -> tuple[dict[str, str], str]:
    """Environment merged over ``.env`` values (real variables win, ``os.environ`` is untouched).

    Also returns a short description of which ``.env`` was used or searched, for messages.
    """
    found, roots = find_dotenv(config)
    if found is None:
        searched = ", ".join(str(r) for r in roots)
        return dict(os.environ), f".env: none found searching upward from {searched}"
    values = {k: v for k, v in dotenv_values(found).items() if v is not None}
    merged = Environ({**values, **os.environ})
    merged.from_dotenv = frozenset(k for k in values if k not in os.environ)
    return merged, f".env: loaded {found}"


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
    status_overrides: dict[str, str] = field(default_factory=dict)
    dry_run: bool = False
    strict: bool = False
    attach: str = "none"
    attach_max_bytes: int = int(DEFAULT_ATTACH_MAX_MB * 1024 * 1024)
    only_plan: bool = False
    rerun_failed: bool = False
    failed_statuses: list[str] = field(default_factory=list)
    ci_meta: bool = True
    attrs: dict[str, str] = field(default_factory=dict)
    report_mode: str = "live"
    run_name: str = ""
    run_id: int | None = None
    steps: bool = False
    send_duration: bool = False
    duration_unit: str = "s"
    include_child_plans: bool = False
    allure_url: str = ""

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

        # The server URL decides where the token is sent: a value from a `.env` file ranks below
        # the project's own ini, so a stray `.env` can never redirect credentials.
        dotenv_keys: frozenset[str] = getattr(environ, "from_dotenv", frozenset())
        url_env = {k: v for k, v in environ.items() if k not in dotenv_keys or k != "TESTY_URL"}
        url = _pick(config, url_env, "testy_url", "TESTY_URL", "testy_url")
        if not url:
            url = environ.get("TESTY_URL", "").strip()
        url = url.rstrip("/")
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
                if timeout <= 0 or not math.isfinite(timeout):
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
        overrides: dict[str, str] = {}
        try:
            layers = [
                parse_status_entries(config.getini("testy_status_map") or []),
                parse_status_entries(
                    [e for e in environ.get("TESTY_STATUS_MAP", "").split(",") if e.strip()]
                ),
                parse_status_entries(config.getoption("testy_status", default=None) or []),
            ]
            for layer in layers:
                overrides.update(layer)
            status_map = merge_status_map(*layers)
        except ValueError as exc:
            errors.append(str(exc))

        def flag(opt: str, env: str) -> bool:
            return bool(attempt(opt, lambda: resolve_bool(config, environ, opt, env, opt)))

        def choice(opt: str, env: str, allowed: tuple[str, ...], default: str) -> str:
            raw = _pick(config, environ, opt, env, opt).lower()
            if not raw:
                return default
            if raw not in allowed:
                errors.append(f"{env} must be one of {', '.join(allowed)}, got {raw!r}")
                return default
            return raw

        attach = choice("testy_attach", "TESTY_ATTACH", ATTACH_MODES, "none")
        report_mode = choice("testy_report_mode", "TESTY_REPORT_MODE", REPORT_MODES, "live")
        duration_unit = choice("testy_duration_unit", "TESTY_DURATION_UNIT", DURATION_UNITS, "s")
        max_mb = DEFAULT_ATTACH_MAX_MB
        mb_raw = _pick(
            config, environ, "testy_attach_max_mb", "TESTY_ATTACH_MAX_MB", "testy_attach_max_mb"
        )
        if mb_raw:
            try:
                max_mb = float(mb_raw)
                if max_mb <= 0 or not math.isfinite(max_mb):
                    raise ValueError
                int(max_mb * 1024 * 1024)  # may overflow for absurd values
            except (ValueError, OverflowError):
                errors.append(f"TESTY_ATTACH_MAX_MB must be a positive number, got {mb_raw!r}")
                max_mb = DEFAULT_ATTACH_MAX_MB

        only_plan = flag("testy_only_plan", "TESTY_ONLY_PLAN")
        rerun_failed = flag("testy_rerun_failed", "TESTY_RERUN_FAILED")
        failed_raw = _pick(
            config,
            environ,
            "testy_failed_statuses",
            "TESTY_FAILED_STATUSES",
            "testy_failed_statuses",
        )
        failed_statuses = [n.strip() for n in failed_raw.split(",") if n.strip()]
        steps = flag("testy_steps", "TESTY_STEPS")
        send_duration = flag("testy_send_duration", "TESTY_SEND_DURATION")
        include_child_plans = flag("testy_include_child_plans", "TESTY_INCLUDE_CHILD_PLANS")

        ci_meta = True
        if config.getoption("testy_no_ci_meta", default=None):
            ci_meta = False
        else:
            ci_raw = environ.get("TESTY_CI_META", "").strip() or _ini(config, "testy_ci_meta")
            if ci_raw:
                parsed_ci = attempt("ci_meta", lambda: parse_bool(ci_raw, "TESTY_CI_META"))
                ci_meta = True if parsed_ci is None else parsed_ci

        attrs: dict[str, str] = {}
        try:
            for entries in (
                config.getini("testy_attrs") or [],
                split_env_attrs(environ.get("TESTY_ATTRS", "")),
                config.getoption("testy_attr", default=None) or [],
            ):
                attrs.update(parse_attrs(entries))
        except ValueError as exc:
            errors.append(str(exc))

        run_name = _pick(config, environ, "testy_run_name", "TESTY_RUN_NAME", "testy_run_name")
        run_id_raw = _pick(config, environ, "testy_run_id", "TESTY_RUN_ID", "testy_run_id")
        run_id = None
        if run_id_raw:
            run_id = attempt("run_id", lambda: _parse_positive_int(run_id_raw, "TESTY_RUN_ID"))
        if run_name and run_id_raw:
            errors.append("use either --testy-run-name or --testy-run-id, not both")
        allure_url = _pick(
            config, environ, "testy_allure_url", "TESTY_ALLURE_URL", "testy_allure_url"
        )
        for label, template in (("run name", run_name), ("TESTY_ALLURE_URL", allure_url)):
            if template:
                try:
                    render_template(template, {}, label)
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
            status_overrides=overrides,
            dry_run=dry_run,
            strict=strict,
            attach=attach,
            attach_max_bytes=int(max_mb * 1024 * 1024),
            only_plan=only_plan,
            rerun_failed=rerun_failed,
            failed_statuses=failed_statuses,
            ci_meta=ci_meta,
            attrs=attrs,
            report_mode=report_mode,
            run_name=run_name,
            run_id=run_id,
            steps=steps,
            send_duration=send_duration,
            duration_unit=duration_unit,
            include_child_plans=include_child_plans,
            allure_url=allure_url,
        )
