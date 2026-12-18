"""pytest plugin entry point (``pytest11``): thin hooks plus the runtime plugin class."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Generator
from typing import Any
from urllib.parse import urlsplit

import pytest

from pytest_testy import context
from pytest_testy.ci import render_template, template_vars
from pytest_testy.client import ApiError, AuthError, TmsClient
from pytest_testy.config import ConfigError, PluginConfig, add_options, build_environ, resolve_bool
from pytest_testy.errors import raise_if_auth
from pytest_testy.markers import ids_for_item, register_marker
from pytest_testy.planload import PlanData, failed_cases, plan_and_descendants
from pytest_testy.redact import Redactor, secrets_from_env
from pytest_testy.results import (
    PROPERTY_NAME,
    CaseResult,
    NodeRecord,
    aggregate,
    ids_from_report,
)
from pytest_testy.runs import RunInfo, RunUnusable, ensure_run_by_name, use_run_by_id
from pytest_testy.sender import Sender, Stats
from pytest_testy.status import StatusResolver

logger = logging.getLogger("pytest_testy")

PLUGIN_NAME = "testy-runtime"
MAX_NOTES = 15
_SKIP_OPTIONS = ("collectonly", "showfixtures", "setupplan", "setuponly", "help")
ALLOWED_KEY = "testy_allowed_cases"
ATTACH_KEY = "testy_attach"
TMPDIR_KEY = "testy_tmpdir"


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
        self.data = PlanData()
        self.stats = Stats()
        self.sender: Sender | None = None
        self.nodes: dict[str, NodeRecord] = {}
        self.expected: dict[int, set[str]] = {}
        self.done: set[str] = set()
        self.rerunning: set[str] = set()
        self.reported_nodes: dict[int, set[str]] = {}
        self.stopped = False
        self.reported: set[int] = set()
        self.notes: list[str] = []
        self.suppressed = 0
        self.planned: list[str] = []
        self.partial: list[str] = []
        self.degraded = False
        self.incomplete = 0
        self.unmatched: list[int] = []
        self.connected = False
        self.xdist = False
        self.environ: dict[str, str] = {}
        self.resolver: StatusResolver | None = None
        self.run: RunInfo | None = None
        self.attach_mode = "none"
        self.filtered = 0
        self._allowed: set[int] | None = None
        self._allowed_done = False
        if self.controller:
            self._configure()
        else:
            worker_input: dict[str, Any] = getattr(config, "workerinput", None) or {}
            self._set_attach_mode(str(worker_input.get(ATTACH_KEY, "none")))
            if worker_input.get(TMPDIR_KEY):
                context.use_tempdir(str(worker_input[TMPDIR_KEY]))  # owned by the controller

    # Counters live in `stats` (shared with the sender); a few read-only views for convenience.
    @property
    def plan(self) -> dict[int, list[int]]:
        return self.data.plan

    @property
    def sent(self) -> int:
        return self.stats.sent

    def _set_attach_mode(self, mode: str) -> None:
        self.attach_mode = mode
        context.state.attach_mode = mode

    # -- notes ---------------------------------------------------------------------
    def note(self, message: str) -> None:
        """Warning shown in the terminal summary (deduplicated and capped)."""
        message = self.redactor.extended(self.client.secrets if self.client else ()).redact(message)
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
        message = self.redactor.extended(self.client.secrets if self.client else ()).redact(message)
        if strict:
            raise pytest.UsageError(f"TestY: {message}")
        logger.warning("%s; TestY reporting disabled", message)
        self.note(f"{message}; reporting disabled")
        self.active = False
        self._set_attach_mode("none")

    def _setup_problem(self, message: str, fallback: str = "") -> None:
        """An optional feature failed while preparing the run: note it, or fail when strict."""
        if self.cfg is not None and self.cfg.strict:
            safe = self.redactor.extended(self.client.secrets if self.client else ())
            raise pytest.UsageError(f"TestY: {safe.redact(message)}")
        self.note(f"{message}; {fallback}" if fallback else message)

    def _feature_problem(self, message: str) -> None:
        """An optional feature failed while sending: note it (strict also fails the session)."""
        self.stats.feature_errors += 1
        self.note(message)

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
        self.environ = environ
        self.redactor = Redactor([*self.cfg.secrets, *secrets_from_env(environ)])
        self._set_attach_mode(self.cfg.attach)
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

    def _connect(self, allow_collect_only: bool = False) -> None:
        """Authenticate, resolve statuses and load the plan (controller only, once)."""
        cfg = self.cfg
        if self.connected or not (self.controller and self.active and cfg) or cfg.dry_run:
            return
        self.connected = True
        if self._skip_run() and not allow_collect_only:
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
            self.resolver = resolver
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
            self.data.plan_ids = self._plan_ids(client, cfg)
            rows = client.get_tests(cfg.project_id, self.data.plan_ids)
        except (ApiError, ConfigError) as exc:
            self.client = None
            self._collect_client_notes()
            self._problem(str(exc), cfg.strict)
            return
        self.data.add_rows(rows)
        if self.data.malformed:
            self.note(
                f"{self.data.malformed} plan entries had an unexpected shape and were ignored"
            )
        if rows.error:
            self.degraded = True
            total = rows.total if rows.total is not None else "?"
            self.note(
                f"loaded {len(rows)} of {total} plan tests; later pages failed ({rows.error})"
            )
        self._collect_client_notes()
        logger.info("TestY: %d case(s) loaded from plan %s", len(self.plan), cfg.plan_id)
        try:
            if not self._skip_run():  # --collect-only and friends must not create anything
                self._setup_run(client, cfg)
        except AuthError as exc:
            self._problem(str(exc), cfg.strict)
            return
        self.sender = Sender(
            client,
            cfg,
            self.status_ids,
            self.redactor,
            self.environ,
            self.stats,
            self.note,
            self._feature_problem,
            self.run,
            bool(getattr(self.config.option, "allure_report_dir", None)),
        )

    def _plan_ids(self, client: TmsClient, cfg: PluginConfig) -> list[int]:
        """The plan plus (opt-in) all descendant plans; all-or-nothing."""
        assert cfg.project_id is not None and cfg.plan_id is not None
        if not cfg.include_child_plans:
            return [cfg.plan_id]
        try:
            return plan_and_descendants(client, cfg.project_id, cfg.plan_id, self.note)
        except ApiError as exc:
            raise_if_auth(exc)
            self._setup_problem(f"child plans not loaded ({exc})", f"using plan {cfg.plan_id} only")
            return [cfg.plan_id]

    def _setup_run(self, client: TmsClient, cfg: PluginConfig) -> None:
        """Find/create the test run and make sure it contains the plan's tests (TestY >= 2.2)."""
        if not (cfg.run_name or cfg.run_id) or cfg.project_id is None:
            return
        test_ids = sorted({t for ids in self.plan.values() for t in ids})
        fallback = "results are sent without run_id"
        try:
            if cfg.run_id is not None:
                info, warning = use_run_by_id(client, cfg.project_id, cfg.run_id, test_ids)
            else:
                name = self.redactor.redact(
                    render_template(
                        cfg.run_name, template_vars(self.environ, cfg.plan_id), "run name"
                    )
                )
                if not name:
                    raise ConfigError("the test run name is empty after formatting")
                info, warning = ensure_run_by_name(client, cfg.project_id, name, test_ids)
        except RunUnusable as exc:
            self._setup_problem(str(exc), fallback)
            return
        except (ApiError, ConfigError, ValueError) as exc:
            if isinstance(exc, ApiError):
                raise_if_auth(exc)
            if isinstance(exc, ApiError) and exc.status_code == 404:
                self._setup_problem("test runs are not available (TestY older than 2.2?)", fallback)
            else:
                self._setup_problem(f"test run not set up ({exc})", fallback)
            self._collect_client_notes()
            return
        if warning:
            self.note(warning)
        self.run = info
        self._collect_client_notes()

    def pytest_sessionstart(self, session: pytest.Session) -> None:
        self.xdist = getattr(self.config.option, "dist", "no") != "no"
        if self.controller and self.active:
            self._check_legacy_module()
            cfg = self.cfg
            if self.xdist and cfg and (cfg.strict or cfg.only_plan or cfg.rerun_failed):
                # The controller never collects, so it cannot know whether anything is linked.
                # Strict runs fail fast and plan filtering needs the plan before the workers
                # start; otherwise connecting waits for the first linked report (below).
                self._connect()

    # -- collection / reporting ------------------------------------------------------
    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item]
    ) -> None:
        if not self.active:
            return
        for item in items:
            try:
                ids_for_item(item)
            except (TypeError, ValueError) as exc:
                raise pytest.UsageError(f"{item.nodeid}: invalid testy marker: {exc}") from exc
        if self.controller:
            allowed = self._allowed_cases()
        else:
            raw = (getattr(config, "workerinput", None) or {}).get(ALLOWED_KEY)
            allowed = None if raw is None else {int(c) for c in raw}
        if allowed is None:
            return
        keep: list[pytest.Item] = []
        dropped: list[pytest.Item] = []
        for item in items:
            wanted = any(c in allowed for c in ids_for_item(item))
            (keep if wanted else dropped).append(item)
        if dropped:
            config.hook.pytest_deselected(items=dropped)
            items[:] = keep
            self.filtered += len(dropped)

    # -- plan filtering (--testy-only-plan / --testy-rerun-failed) -----------------------
    def _allowed_cases(self) -> set[int] | None:
        """Case ids that may run, or ``None`` (run everything) if the plan is unavailable."""
        if self._allowed_done:
            return self._allowed
        self._allowed_done = True
        cfg = self.cfg
        if cfg is None or not (cfg.only_plan or cfg.rerun_failed):
            return None
        flags = " and ".join(
            flag
            for flag, on in (
                ("--testy-only-plan", cfg.only_plan),
                ("--testy-rerun-failed", cfg.rerun_failed),
            )
            if on
        )
        self._connect(allow_collect_only=True)
        if not (self.client and self.connected and self.active):
            self._setup_problem(f"{flags}: the plan is not available", "running all tests")
            return None
        if self.degraded:
            self._setup_problem(f"{flags}: the plan was loaded only partially", "running all tests")
            return None
        allowed = set(self.plan)
        if cfg.rerun_failed:
            assert cfg.project_id is not None and self.resolver is not None
            names = cfg.failed_statuses or [cfg.status_map["failed"], cfg.status_map["error"]]
            try:
                failed = failed_cases(
                    self.client, cfg.project_id, self.data, self.resolver, names, self.note
                )
            except AuthError as exc:
                self._problem(str(exc), cfg.strict)
                return None
            if failed is None:
                self._setup_problem("--testy-rerun-failed: no usable last_status data", "ignored")
                if not cfg.only_plan:
                    return None
            else:
                allowed &= failed
        self._allowed = allowed
        return allowed

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node: Any) -> None:
        """xdist: the controller fetches the plan once and hands workers the allowed cases.

        Workers never touch the network; they only deselect against this list.
        """
        if not self.controller:
            return
        node.workerinput[ATTACH_KEY] = self.attach_mode
        if self.attach_mode != "none":
            # The controller owns the temp dir and deletes it at the end, whatever happens.
            node.workerinput[TMPDIR_KEY] = context.ensure_tempdir()
        cfg = self.cfg
        if cfg and self.active and (cfg.only_plan or cfg.rerun_failed):
            allowed = self._allowed_cases()
            if allowed is not None:
                node.workerinput[ALLOWED_KEY] = sorted(allowed)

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
    def pytest_runtest_protocol(self, item: pytest.Item) -> Generator[None, Any, None]:
        context.set_current(item)
        try:
            yield
        finally:
            context.set_current(None)

    # tryfirst: outermost wrapper, so steps/attachments added by other makereport hooks
    # (e.g. a screenshot on failure in conftest.py) are already recorded when we drain them.
    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_makereport(
        self, item: pytest.Item, call: pytest.CallInfo[None]
    ) -> Generator[None, Any, None]:
        outcome = yield
        report: pytest.TestReport = outcome.get_result()
        recorded = context.drain(item)
        try:
            ids = ids_for_item(item)
        except (TypeError, ValueError):
            return
        if ids:
            report.user_properties.append((PROPERTY_NAME, list(ids)))
            report.user_properties.extend(recorded)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if not (self.controller and self.active):
            return
        if str(report.outcome) == "rerun":
            # pytest-rerunfailures logs the whole failed attempt (setup, call, teardown) before
            # the next one: this attempt is not final, so its teardown must not flush the case.
            self.rerunning.add(report.nodeid)
            return
        ids = ids_from_report(report)
        if not ids:
            return
        if self.xdist and not self.connected:
            self._connect()  # first linked test seen: only now is a login worthwhile
            if not self.active:
                return
        record = self.nodes.setdefault(report.nodeid, NodeRecord(report.nodeid, ids))
        if report.when == "setup":
            record.reset()  # a fresh attempt (reruns): drop stale phases and details
            self.rerunning.discard(report.nodeid)
            self.done.discard(report.nodeid)
        record.add(report, self.attach_mode)
        if not self.xdist:
            for case_id in ids:  # markers added at run time (request.node.add_marker)
                self.expected.setdefault(case_id, set()).add(report.nodeid)
        if report.when == "teardown" and report.nodeid not in self.rerunning:
            self.done.add(report.nodeid)
            self._flush_ready(record)

    # -- sending ---------------------------------------------------------------------
    def _flush_ready(self, record: NodeRecord) -> None:
        """Send each case as soon as every linked item has finished (survives CI kills)."""
        if not (self.sender and self.connected) or self.cfg is None or self.cfg.dry_run:
            return
        if self.cfg.report_mode == "session":
            return
        for case_id in record.case_ids:
            expected = self.expected.get(case_id)
            if (
                case_id in self.reported
                and record.nodeid not in self.reported_nodes.get(case_id, ())
                and case_id in self.plan
            ):
                # A test linked this case at run time after it was reported: report it again
                # (TestY keeps the latest result) instead of losing that outcome.
                self.reported.discard(case_id)
                self.note(f"case {case_id}: re-reported, {record.nodeid} linked it at run time")
            ready = bool(
                expected
                and expected <= self.done
                and all(n in self.nodes and self.nodes[n].complete for n in expected)
            )
            if expected and ready and case_id not in self.reported:
                try:
                    self._dispatch(self._case_result(case_id), len(expected))
                except Exception as exc:  # noqa: BLE001 - reporting must never break a test
                    self.stats.failed += 1
                    self.note(f"unexpected {type(exc).__name__} while sending results: {exc}")

    def _case_result(self, case_id: int) -> CaseResult | None:
        results, _ = aggregate(
            self.nodes[n] for n in self.expected.get(case_id, ()) if n in self.nodes
        )
        return next((r for r in results if r.case_id == case_id), None)

    def _dispatch(self, res: CaseResult | None, expected_total: int = 0) -> None:
        """Decide whether to report a case and send it; its temp attachment copies are dropped."""
        try:
            self._dispatch_case(res, expected_total)
        finally:
            if res is not None:
                for node in res.nodes:
                    for record in node.files:
                        context.discard(record)

    def _dispatch_case(self, res: CaseResult | None, expected_total: int = 0) -> None:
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
        if self.stopped and not expected_total and res.key not in ("failed", "error"):
            # xdist: the controller does not know how many tests a case has, and the run was
            # stopped early (-x, Ctrl-C), so some of them may never have run.
            self.reported.add(res.case_id)
            self.partial.append(
                f"case {res.case_id}: the run was stopped early; not reported as {res.key}"
            )
            return
        self.reported.add(res.case_id)
        self.reported_nodes[res.case_id] = {n.nodeid for n in res.nodes}
        test_ids = self.plan.get(res.case_id)
        if not test_ids:
            self.unmatched.append(res.case_id)
            return
        if self.stats.aborted:
            self.stats.unsent += len(test_ids)
            return
        assert self.sender is not None
        name = cfg.status_map[res.key]
        status_id = self.status_ids.get(res.key)
        if status_id is None:
            self.stats.failed += len(test_ids)
            self.note(f"no status id for outcome {res.key!r} ({name!r}); results not sent")
            return
        self.sender.send(res, name, status_id, test_ids, missing)

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session: pytest.Session, exitstatus: int) -> None:
        if not self.controller:
            return
        try:
            self._sessionfinish(session)
        finally:
            for node in self.nodes.values():
                for record in node.files:
                    context.discard(record)
            context.cleanup_tempdir()  # also when the plugin went inactive: nothing may leak

    def _sessionfinish(self, session: pytest.Session) -> None:
        cfg = self.cfg
        if not (self.controller and self.active and cfg):
            return
        self.stopped = bool(
            getattr(session, "shouldstop", False) or getattr(session, "shouldfail", False)
        )
        try:
            self._finish(cfg)
        except Exception as exc:  # noqa: BLE001 - reporting must never crash the run
            self.stats.failed += 1
            self.note(f"unexpected {type(exc).__name__} while sending results: {exc}")
        if cfg.strict and self._problems() and session.exitstatus == 0:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def _problems(self) -> bool:
        return bool(
            self.stats.failed
            or self.unmatched
            or self.stats.unsent
            or self.degraded
            or self.stats.feature_errors
        )

    def _finish(self, cfg: PluginConfig) -> None:
        results, self.incomplete = aggregate(self.nodes.values())
        if cfg.dry_run:
            for res in results:
                self.planned.append(
                    f"case {res.case_id} -> {cfg.status_map[res.key]} "
                    f"({', '.join(n.nodeid for n in res.nodes)})"
                )
            return
        if not self.sender:
            return
        for res in results:
            self._dispatch(res, len(self.expected.get(res.case_id, ())))
        self._collect_client_notes()

    # -- summary -----------------------------------------------------------------------
    def _filter_lines(self) -> list[str]:
        """What --testy-only-plan/--testy-rerun-failed did (also when nothing is left to run)."""
        cfg = self.cfg
        if not (cfg and (cfg.only_plan or cfg.rerun_failed)) or self._allowed is None:
            return []
        empty = not self._allowed
        if cfg.rerun_failed and empty:
            count = f"{self.filtered} tests" if self.filtered else "all tests"
            return [
                f"no failed cases in plan; {count} deselected (pytest exits with code 5: "
                "no tests collected)"
            ]
        if self.filtered:
            return [f"deselected by --testy-only-plan/--testy-rerun-failed: {self.filtered}"]
        return []

    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        cfg = self.cfg
        filter_lines = self._filter_lines() if self.controller else []
        if not (self.controller and (self.notes or self.nodes or filter_lines)):
            return  # nothing to say: no empty "TestY" separator
        tr = terminalreporter
        tr.write_sep("-", "TestY")
        for text in self.notes:
            tr.write_line(f"warning: {text}", yellow=True)
        if self.suppressed:
            tr.write_line(f"warning: {self.suppressed} more warning(s) suppressed", yellow=True)
        for text in filter_lines:
            tr.write_line(text)
        if not self.active or not cfg:
            return
        stats = self.stats
        if cfg.dry_run:
            tr.write_line(f"dry run: nothing sent, {len(self.planned)} case result(s) planned")
            for line in self.planned:
                tr.write_line(f"  {line}")
        else:
            line = (
                f"results sent: {stats.sent}, failed: {stats.failed}, "
                f"cases not in plan: {len(self.unmatched)}"
            )
            if stats.unsent:
                line += f", not sent (connection/auth failure): {stats.unsent}"
            tr.write_line(line)
            if self.run is not None:
                created = "created" if self.run.created else "used"
                tr.write_line(f"test run {created}: {self.run.name or '-'} (id {self.run.run_id})")
            if cfg.attach != "none" and not stats.attach_disabled:
                tr.write_line(f"attachments uploaded: {stats.uploaded}")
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


@pytest.fixture
def testy_attach() -> Callable[..., None]:
    """``testy_attach(path_or_bytes, name=None, mime=None)``: attach a file to the TestY result."""
    return context.attach


def pytest_configure(config: pytest.Config) -> None:
    register_marker(config)
    if not config.getoption("testy", default=False):
        return
    if config.pluginmanager.has_plugin(PLUGIN_NAME):
        return
    config.pluginmanager.register(ResultsPlugin(config), PLUGIN_NAME)


def pytest_unconfigure(config: pytest.Config) -> None:
    context.state.attach_mode = "none"
    context.set_current(None)
    context.cleanup_tempdir()
    plugin = config.pluginmanager.get_plugin(PLUGIN_NAME)
    if plugin is not None:
        config.pluginmanager.unregister(plugin)
