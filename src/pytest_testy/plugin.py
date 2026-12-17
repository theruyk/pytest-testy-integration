"""pytest plugin entry point (``pytest11``): thin hooks plus the runtime plugin class."""

from __future__ import annotations

import logging
from collections.abc import Generator
from typing import Any
from urllib.parse import urlsplit

import pytest

from pytest_testy.client import ApiError, AuthError, TmsClient
from pytest_testy.config import ConfigError, PluginConfig, add_options, build_environ, resolve_bool
from pytest_testy.markers import ids_for_item, register_marker
from pytest_testy.redact import Redactor, secrets_from_env
from pytest_testy.results import (
    PROPERTY_NAME,
    NodeRecord,
    aggregate,
    build_comment,
    ids_from_report,
)
from pytest_testy.status import StatusResolver

logger = logging.getLogger("pytest_testy")

PLUGIN_NAME = "testy-runtime"


class ResultsPlugin:
    """Collects outcomes and reports them to TestY at the end of the session.

    Under pytest-xdist every process gets one instance, but only the controller (the
    process without ``config.workerinput``) talks to TestY. Workers just tag their
    reports with the case ids so the controller can aggregate without collecting items.
    """

    def __init__(self, config: pytest.Config) -> None:
        self.config = config
        self.controller = not hasattr(config, "workerinput")
        self.active = True
        self.cfg: PluginConfig | None = None
        self.client: TmsClient | None = None
        self.resolver: StatusResolver | None = None
        self.redactor = Redactor()
        self.plan: dict[int, list[int]] = {}
        self.nodes: dict[str, NodeRecord] = {}
        self.notes: list[str] = []
        self.planned: list[str] = []
        self.sent = 0
        self.failed = 0
        self.incomplete = 0
        self.unmatched: list[int] = []
        if self.controller:
            self._configure()

    # -- setup -------------------------------------------------------------------
    def _problem(self, message: str, strict: bool) -> None:
        if strict:
            raise pytest.UsageError(f"TestY: {message}")
        logger.warning("%s; TestY reporting disabled", message)
        self.notes.append(f"{message}; reporting disabled")
        self.active = False

    def _configure(self) -> None:
        environ = build_environ(self.config)
        try:
            strict = resolve_bool(
                self.config, environ, "testy_strict", "TESTY_STRICT", "testy_strict"
            )
        except ConfigError:
            strict = False
        try:
            self.cfg = PluginConfig.from_pytest(self.config, environ)
        except ConfigError as exc:
            self._problem(str(exc), strict)
            return
        self.redactor = Redactor([*self.cfg.secrets, *secrets_from_env(environ)])
        if self.cfg.verify is False:
            logger.warning("TLS verification is disabled (TESTY_VERIFY_SSL=false)")

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        cfg = self.cfg
        if not (self.controller and self.active and cfg) or cfg.dry_run:
            return
        if self.config.option.collectonly or self.config.option.help:
            self.active = False
            return
        assert cfg.project_id is not None and cfg.plan_id is not None
        if urlsplit(cfg.url).scheme == "http":
            logger.warning("TESTY_URL uses plain http://: credentials are sent unencrypted")
            self.notes.append("TESTY_URL uses plain http://; credentials are sent unencrypted")
        try:
            client = TmsClient(
                cfg.url,
                token=cfg.token,
                username=cfg.username,
                password=cfg.password,
                verify=cfg.verify,
                timeout=cfg.timeout,
            )
            client.login()
            resolver = StatusResolver.from_client(client, cfg.project_id)
            missing = resolver.check(cfg.status_map.values())
            if missing:
                raise ConfigError(
                    f"status name(s) not found in project {cfg.project_id}: {missing}"
                )
            if resolver.legacy:
                self.notes.append("statuses could not be resolved by name; using legacy status ids")
            for test in client.get_tests(cfg.project_id, cfg.plan_id):
                if "case" in test and "id" in test:
                    self.plan.setdefault(int(test["case"]), []).append(int(test["id"]))
        except (ApiError, ConfigError) as exc:
            self._problem(str(exc), cfg.strict)
            return
        self.client, self.resolver = client, resolver
        logger.info("TestY: %d test(s) loaded from plan %s", len(self.plan), cfg.plan_id)

    # -- collection / reporting ----------------------------------------------------
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        if not self.active:
            return
        for item in items:
            try:
                ids_for_item(item)
            except (TypeError, ValueError) as exc:
                raise pytest.UsageError(f"{item.nodeid}: invalid testy marker: {exc}") from exc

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
        if not (self.controller and self.active):
            return
        ids = ids_from_report(report)
        if ids:
            self.nodes.setdefault(report.nodeid, NodeRecord(report.nodeid, ids)).add(report)

    # -- reporting to TestY --------------------------------------------------------
    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        cfg = self.cfg
        if not (self.controller and self.active and cfg):
            return
        results, self.incomplete = aggregate(self.nodes.values())
        if cfg.dry_run:
            for res in results:
                name = cfg.status_map[res.key]
                self.planned.append(
                    f"case {res.case_id} -> {name} ({', '.join(n.nodeid for n in res.nodes)})"
                )
            return
        if not (self.client and self.resolver):
            return
        assert cfg.project_id is not None
        redactor = self.redactor.extended(self.client.secrets)
        aborted = False
        for res in results:
            test_ids = self.plan.get(res.case_id)
            if not test_ids:
                self.unmatched.append(res.case_id)
                continue
            name = cfg.status_map[res.key]
            status_id = self.resolver.id_for(name)
            assert status_id is not None
            if aborted:
                self.failed += len(test_ids)
                continue
            # Redactor must also cover tokens issued/refreshed during the run.
            redactor = self.redactor.extended(self.client.secrets)
            comment = build_comment(res, name, redactor, cfg.max_comment_length)
            attributes = {"pytest_nodeids": [n.nodeid for n in res.nodes]}
            for test_id in test_ids:
                try:
                    reply = self.client.post_result(
                        cfg.project_id, test_id, status_id, comment, attributes
                    )
                except AuthError as exc:
                    logger.warning("TestY: authentication failed, aborting: %s", exc)
                    self.notes.append(f"authentication failed while sending results: {exc}")
                    self.failed += 1
                    aborted = True
                    break
                except ApiError as exc:
                    logger.warning("TestY: failed to send case %s: %s", res.case_id, exc)
                    self.failed += 1
                else:
                    self.sent += 1
                    logger.info(
                        "TestY: case %s (test %s) -> %s",
                        res.case_id,
                        test_id,
                        reply.get("status_text", name),
                    )
        if cfg.strict and (self.failed or self.unmatched) and session.exitstatus == 0:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        cfg = self.cfg
        if not (self.controller and (self.notes or self.nodes or not self.active)):
            return
        tr = terminalreporter
        tr.write_sep("-", "TestY")
        for note in self.notes:
            tr.write_line(f"warning: {note}", yellow=True)
        if not self.active or not cfg:
            return
        if cfg.dry_run:
            tr.write_line(f"dry run: nothing sent, {len(self.planned)} case result(s) planned")
            for line in self.planned:
                tr.write_line(f"  {line}")
        else:
            tr.write_line(
                f"results sent: {self.sent}, failed: {self.failed}, "
                f"cases not in plan: {len(self.unmatched)}"
            )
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
