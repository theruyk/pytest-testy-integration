"""pytest plugin entry point (``pytest11``): thin hooks plus the runtime plugin class."""

from __future__ import annotations

import logging
import sys
from collections.abc import Generator
from typing import Any
from urllib.parse import urlsplit

import pytest

from pytest_testy.client import ApiError, AuthError, NetworkError, TmsClient
from pytest_testy.config import ConfigError, PluginConfig, add_options, build_environ, resolve_bool
from pytest_testy.markers import ids_for_item, register_marker
from pytest_testy.redact import Redactor, secrets_from_env
from pytest_testy.results import (
    PROPERTY_NAME,
    CaseResult,
    NodeRecord,
    aggregate,
    build_comment,
    ids_from_report,
)
from pytest_testy.status import StatusResolver

logger = logging.getLogger("pytest_testy")

PLUGIN_NAME = "testy-runtime"
MAX_NOTES = 15
_SKIP_OPTIONS = ("collectonly", "showfixtures", "setupplan", "setuponly", "help")


def _case_id(row: dict[str, Any]) -> int | None:
    """``case`` is an int in TestY 2.x; tolerate an embedded object with an ``id``."""
    case = row.get("case")
    if isinstance(case, dict):
        case = case.get("id")
    try:
        return int(case)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


class ResultsPlugin:
    """Collects outcomes and reports them to TestY.

    Under pytest-xdist every process gets one instance, but only the controller (the
    process without ``config.workerinput``) talks to TestY. Workers just tag their reports
    with the case ids so the controller can aggregate without collecting items.
    """

    def __init__(self, config: pytest.Config) -> None:
        self.config = config
        self.controller = not hasattr(config, "workerinput")
        self.active = True
        self.cfg: PluginConfig | None = None
        self.client: TmsClient | None = None
        self.status_ids: dict[str, int | None] = {}
        self.redactor = Redactor()
        self.dotenv_note = ""
        self.plan: dict[int, list[int]] = {}
        self.nodes: dict[str, NodeRecord] = {}
        self.expected: dict[int, set[str]] = {}
        self.done: set[str] = set()
        self.reported: set[int] = set()
        self.notes: list[str] = []
        self.suppressed = 0
        self.planned: list[str] = []
        self.partial: list[str] = []
        self.sent = 0
        self.failed = 0
        self.unsent = 0
        self.degraded = False
        self.aborted = False
        self.incomplete = 0
        self.unmatched: list[int] = []
        self.connected = False
        self.xdist = False
        if self.controller:
            self._configure()

    # -- notes ---------------------------------------------------------------------
    def note(self, message: str) -> None:
        """Warning shown in the terminal summary (deduplicated and capped)."""
        if message in self.notes:
            return
        if len(self.notes) >= MAX_NOTES:
            self.suppressed += 1
            return
        self.notes.append(message)

    def _collect_client_notes(self) -> None:
        if self.client:
            for warning in self.client.warnings:
                self.note(warning)

    def _problem(self, message: str, strict: bool) -> None:
        if strict:
            raise pytest.UsageError(f"TestY: {message}")
        logger.warning("%s; TestY reporting disabled", message)
        self.note(f"{message}; reporting disabled")
        self.active = False

    # -- setup -------------------------------------------------------------------
    def _configure(self) -> None:
        environ, self.dotenv_note = build_environ(self.config)
        try:
            strict = resolve_bool(
                self.config, environ, "testy_strict", "TESTY_STRICT", "testy_strict"
            )
        except ConfigError:
            strict = False
        try:
            self.cfg = PluginConfig.from_pytest(self.config, environ)
        except ConfigError as exc:
            self._problem(f"{exc} [{self.dotenv_note}]", strict)
            return
        self.redactor = Redactor([*self.cfg.secrets, *secrets_from_env(environ)])
        if self.cfg.verify is False:
            self.note("TLS verification is disabled (TESTY_VERIFY_SSL=false)")

    def _skip_run(self) -> bool:
        return any(getattr(self.config.option, name, False) for name in _SKIP_OPTIONS)

    def _check_legacy_module(self) -> None:
        legacy = sys.modules.get("testy_plugin")
        if legacy is not None and not getattr(legacy, "__testy_shim__", False):
            where = getattr(legacy, "__file__", "?")
            self.note(
                f"a copied 1.x testy_plugin.py ({where}) shadows the installed compatibility "
                "module; its @testy.id decorators are ignored. Delete that file."
            )

    def _connect(self) -> None:
        """Authenticate, resolve statuses and load the plan (controller only, once)."""
        cfg = self.cfg
        if self.connected or not (self.controller and self.active and cfg) or cfg.dry_run:
            return
        self.connected = True
        if self._skip_run():
            self.active = False
            return
        try:
            self._connect_inner(cfg)
        except pytest.UsageError:
            raise
        except Exception as exc:  # noqa: BLE001 - never break the test run in non-strict mode
            self._problem(
                f"unexpected {type(exc).__name__} while loading the plan: {exc}", cfg.strict
            )

    def _connect_inner(self, cfg: PluginConfig) -> None:
        assert cfg.project_id is not None and cfg.plan_id is not None
        if urlsplit(cfg.url).scheme == "http":
            self.note("TESTY_URL uses plain http://; credentials are sent unencrypted")
        try:
            client = TmsClient(
                cfg.url,
                token=cfg.token,
                username=cfg.username,
                password=cfg.password,
                verify=cfg.verify,
                timeout=cfg.timeout,
            )
            self.client = client
            client.login()
            resolver = StatusResolver.from_client(client, cfg.project_id)
            try:
                self.status_ids, status_notes = resolver.resolve_map(
                    cfg.status_map, cfg.status_overrides
                )
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc
            for text in status_notes:
                self.note(text)
            if resolver.legacy:
                self.note("statuses could not be resolved by name; using legacy status ids")
            rows = client.get_tests(cfg.project_id, cfg.plan_id)
        except (ApiError, ConfigError) as exc:
            self.client = None
            self._collect_client_notes()
            self._problem(str(exc), cfg.strict)
            return
        malformed = 0
        for row in rows:
            case_id = _case_id(row)
            try:
                test_id = int(row["id"])
            except (KeyError, TypeError, ValueError):
                test_id = None
            if case_id is None or test_id is None:
                malformed += 1
                continue
            self.plan.setdefault(case_id, []).append(test_id)
        if malformed:
            self.note(f"{malformed} plan entries had an unexpected shape and were ignored")
        if rows.error:
            self.degraded = True
            total = rows.total if rows.total is not None else "?"
            self.note(
                f"loaded {len(rows)} of {total} plan tests; later pages failed ({rows.error})"
            )
        self._collect_client_notes()
        logger.info("TestY: %d case(s) loaded from plan %s", len(self.plan), cfg.plan_id)

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        self.xdist = getattr(self.config.option, "dist", "no") != "no"
        if self.controller and self.active:
            self._check_legacy_module()
            if self.xdist:
                # The controller never collects; it cannot know whether anything is linked.
                self._connect()

    # -- collection / reporting ------------------------------------------------------
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        if not self.active:
            return
        for item in items:
            try:
                ids_for_item(item)
            except (TypeError, ValueError) as exc:
                raise pytest.UsageError(f"{item.nodeid}: invalid testy marker: {exc}") from exc

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        if not (self.controller and self.active) or self.xdist:
            return
        for item in session.items:
            try:
                case_ids = ids_for_item(item)
            except (TypeError, ValueError):
                continue  # reported as a usage error by pytest_collection_modifyitems
            for case_id in case_ids:
                self.expected.setdefault(case_id, set()).add(item.nodeid)
        self._check_legacy_module()
        if not self.expected or self._skip_run():
            self.active = False  # nothing linked to TestY: no auth, no fetching
            return
        self._connect()

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(
        self, item: pytest.Item, call: pytest.CallInfo[None]
    ) -> Generator[None, Any, None]:
        outcome = yield
        report: pytest.TestReport = outcome.get_result()
        try:
            ids = ids_for_item(item)
        except (TypeError, ValueError):
            return
        if ids:
            report.user_properties.append((PROPERTY_NAME, list(ids)))

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if not (self.controller and self.active) or str(report.outcome) == "rerun":
            return
        ids = ids_from_report(report)
        if not ids:
            return
        record = self.nodes.setdefault(report.nodeid, NodeRecord(report.nodeid, ids))
        if report.when == "setup":
            record.reset()  # a fresh attempt (reruns): drop stale phases and details
        record.add(report)
        if report.when == "teardown":
            self.done.add(report.nodeid)
            self._flush_ready(record)

    # -- sending ---------------------------------------------------------------------
    def _flush_ready(self, record: NodeRecord) -> None:
        """Send each case as soon as every linked item has finished (survives CI kills)."""
        if not (self.client and self.connected) or self.cfg is None or self.cfg.dry_run:
            return
        for case_id in record.case_ids:
            expected = self.expected.get(case_id)
            if expected and expected <= self.done and case_id not in self.reported:
                try:
                    self._dispatch(self._case_result(case_id), len(expected))
                except Exception as exc:  # noqa: BLE001 - reporting must never break a test
                    self.failed += 1
                    self.note(f"unexpected {type(exc).__name__} while sending results: {exc}")

    def _case_result(self, case_id: int) -> CaseResult | None:
        results, _ = aggregate(
            self.nodes[n] for n in self.expected.get(case_id, ()) if n in self.nodes
        )
        return next((r for r in results if r.case_id == case_id), None)

    def _dispatch(self, res: CaseResult | None, expected_total: int = 0) -> None:
        """Decide whether to report a case and send it."""
        cfg = self.cfg
        if res is None or cfg is None or res.case_id in self.reported:
            return
        missing = max(0, expected_total - len(res.nodes))
        if missing and res.key not in ("failed", "error"):
            # Some linked tests never ran (-x, Ctrl-C): a green verdict would be misleading.
            self.reported.add(res.case_id)
            self.partial.append(
                f"case {res.case_id}: only {len(res.nodes)} of {expected_total} linked tests ran; "
                "not reported"
            )
            return
        self.reported.add(res.case_id)
        test_ids = self.plan.get(res.case_id)
        if not test_ids:
            self.unmatched.append(res.case_id)
            return
        if self.aborted:
            self.unsent += len(test_ids)
            return
        assert self.client is not None and cfg.project_id is not None
        name = cfg.status_map[res.key]
        status_id = self.status_ids.get(res.key)
        if status_id is None:
            self.failed += len(test_ids)
            self.note(f"no status id for outcome {res.key!r} ({name!r}); results not sent")
            return
        redactor = self.redactor.extended(self.client.secrets)
        comment = build_comment(res, name, redactor, cfg.max_comment_length, missing)
        attributes = {"pytest_nodeids": [redactor.redact(n.nodeid) for n in res.nodes]}
        for index, test_id in enumerate(test_ids):
            try:
                reply = self.client.post_result(
                    cfg.project_id, test_id, status_id, comment, attributes
                )
            except NetworkError as exc:
                self.aborted = True
                self.failed += 1
                self.unsent += len(test_ids) - index - 1
                self.note(f"TestY is unreachable, remaining results are not sent: {exc}")
                break
            except AuthError as exc:
                self.aborted = True
                self.failed += 1
                self.unsent += len(test_ids) - index - 1
                self.note(f"authentication failed while sending results: {exc}")
                break
            except ApiError as exc:
                self.failed += 1
                self.note(f"failed to send results: {exc}")
            else:
                self.sent += 1
                logger.info(
                    "TestY: case %s (test %s) -> %s",
                    res.case_id,
                    test_id,
                    reply.get("status_text", name),
                )
        self._collect_client_notes()

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        cfg = self.cfg
        if not (self.controller and self.active and cfg):
            return
        try:
            self._finish(cfg)
        except Exception as exc:  # noqa: BLE001 - reporting must never crash the run
            self.failed += 1
            self.note(f"unexpected {type(exc).__name__} while sending results: {exc}")
        if cfg.strict and self._problems() and session.exitstatus == 0:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def _problems(self) -> bool:
        return bool(self.failed or self.unmatched or self.unsent or self.degraded)

    def _finish(self, cfg: PluginConfig) -> None:
        results, self.incomplete = aggregate(self.nodes.values())
        if cfg.dry_run:
            for res in results:
                self.planned.append(
                    f"case {res.case_id} -> {cfg.status_map[res.key]} "
                    f"({', '.join(n.nodeid for n in res.nodes)})"
                )
            return
        if not self.client:
            return
        for res in results:
            self._dispatch(res, len(self.expected.get(res.case_id, ())))
        self._collect_client_notes()

    # -- summary -----------------------------------------------------------------------
    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        cfg = self.cfg
        if not (self.controller and (self.notes or self.nodes or not self.active)):
            return
        tr = terminalreporter
        tr.write_sep("-", "TestY")
        for text in self.notes:
            tr.write_line(f"warning: {text}", yellow=True)
        if self.suppressed:
            tr.write_line(f"warning: {self.suppressed} more warning(s) suppressed", yellow=True)
        if not self.active or not cfg:
            return
        if cfg.dry_run:
            tr.write_line(f"dry run: nothing sent, {len(self.planned)} case result(s) planned")
            for line in self.planned:
                tr.write_line(f"  {line}")
        else:
            line = (
                f"results sent: {self.sent}, failed: {self.failed}, "
                f"cases not in plan: {len(self.unmatched)}"
            )
            if self.unsent:
                line += f", not sent (connection/auth failure): {self.unsent}"
            tr.write_line(line)
        for text in self.partial:
            tr.write_line(text, yellow=True)
        if self.unmatched:
            tr.write_line(
                f"case ids not found in plan {cfg.plan_id}: {', '.join(map(str, self.unmatched))}",
                yellow=True,
            )
        if self.incomplete:
            tr.write_line(f"{self.incomplete} test(s) did not finish and were not reported")


# -- entry-point hooks ----------------------------------------------------------
def pytest_addoption(parser: pytest.Parser) -> None:
    add_options(parser)


def pytest_configure(config: pytest.Config) -> None:
    register_marker(config)
    if not config.getoption("testy", default=False):
        return
    if config.pluginmanager.has_plugin(PLUGIN_NAME):
        return
    config.pluginmanager.register(ResultsPlugin(config), PLUGIN_NAME)


def pytest_unconfigure(config: pytest.Config) -> None:
    plugin = config.pluginmanager.get_plugin(PLUGIN_NAME)
    if plugin is not None:
        config.pluginmanager.unregister(plugin)
