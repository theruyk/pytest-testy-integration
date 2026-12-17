"""pytest plugin entry point (``pytest11``): thin hooks plus the runtime plugin class."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Generator
from typing import Any
from urllib.parse import urlsplit

import pytest

from pytest_testy import context
from pytest_testy.attach import Upload, build_uploads
from pytest_testy.ci import detect_ci, render_template, sanitize_key, template_vars
from pytest_testy.client import ApiError, AuthError, NetworkError, ReadTimeout, TmsClient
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
from pytest_testy.runs import RunInfo, ensure_run_by_name, use_run_by_id
from pytest_testy.status import StatusResolver
from pytest_testy.steps import case_steps, match_steps

logger = logging.getLogger("pytest_testy")

PLUGIN_NAME = "testy-runtime"
MAX_NOTES = 15
_SKIP_OPTIONS = ("collectonly", "showfixtures", "setupplan", "setuponly", "help")
MAX_PLAN_DEPTH = 10
MAX_PLANS = 500
MAX_ATTR_LENGTH = 500
ALLOWED_KEY = "testy_allowed_cases"
ATTACH_KEY = "testy_attach"


def _case_id(row: dict[str, Any]) -> int | None:
    """``case`` is an int in TestY 2.x; tolerate an embedded object with an ``id``."""
    case = row.get("case")
    if isinstance(case, dict):
        case = case.get("id")
    try:
        return int(case)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _status_matches(raw: Any, ids: set[int], names: set[str]) -> bool:
    """A row's ``last_status`` may be an id, a name or an object holding either."""
    if isinstance(raw, dict):
        return _status_matches(raw.get("id"), ids, names) or _status_matches(
            raw.get("name"), ids, names
        )
    if isinstance(raw, bool) or raw is None:
        return False
    if isinstance(raw, int):
        return raw in ids
    text = str(raw).strip()
    return text.casefold() in names or (text.isdecimal() and int(text) in ids)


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
        self.rerunning: set[str] = set()
        self.reported_nodes: dict[int, set[str]] = {}
        self.stopped = False
        self.read_timeouts = 0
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
        self.environ: dict[str, str] = {}
        self.resolver: StatusResolver | None = None
        self.plan_ids: list[int] = []
        self.last_status: dict[int, list[Any]] = {}
        self.has_last_status = False
        self.run: RunInfo | None = None
        self.case_steps: dict[int, list[tuple[int, str]] | None] = {}
        self.uploaded = 0
        self.feature_errors = 0
        self.attach_disabled = False
        self.attach_mode = "none"
        self.filtered = 0
        self._allowed: set[int] | None = None
        self._allowed_done = False
        if self.controller:
            self._configure()
        else:
            worker_input: dict[str, Any] = getattr(config, "workerinput", None) or {}
            self._set_attach_mode(str(worker_input.get(ATTACH_KEY, "none")))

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

    def _setup_problem(self, message: str) -> None:
        """An optional feature failed while preparing the run: note it, or fail when strict."""
        if self.cfg is not None and self.cfg.strict:
            safe = self.redactor.extended(self.client.secrets if self.client else ())
            raise pytest.UsageError(f"TestY: {safe.redact(message)}")
        self.note(message)

    def _feature_problem(self, message: str) -> None:
        """An optional feature failed while sending: note it (strict also fails the session)."""
        self.feature_errors += 1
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
            self.plan_ids = self._plan_ids(client, cfg)
            rows = client.get_tests(cfg.project_id, self.plan_ids)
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
            if "last_status" in row:
                self.has_last_status = True
                self.last_status.setdefault(case_id, []).append(row["last_status"])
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
        self._setup_run(client, cfg)

    def _plan_ids(self, client: TmsClient, cfg: PluginConfig) -> list[int]:
        """The plan plus (opt-in) all descendant plans; all-or-nothing, with cycle/depth guards."""
        assert cfg.project_id is not None and cfg.plan_id is not None
        ids = [cfg.plan_id]
        if not cfg.include_child_plans:
            return ids
        seen = {cfg.plan_id}
        frontier = [cfg.plan_id]
        try:
            for _ in range(MAX_PLAN_DEPTH):
                children: list[int] = []
                for parent in frontier:
                    rows = client.get_child_plans(cfg.project_id, parent)
                    if rows.error:
                        raise ApiError(rows.error)
                    for row in rows:
                        pid = row.get("id")
                        # An old server may ignore ?parent= and list every plan: check the link.
                        if "parent" in row and _case_id({"case": row["parent"]}) != parent:
                            continue
                        if isinstance(pid, int) and pid not in seen:
                            seen.add(pid)
                            children.append(pid)
                ids.extend(children)
                if len(ids) > MAX_PLANS:
                    raise ApiError(f"more than {MAX_PLANS} descendant plans")
                frontier = children
                if not frontier:
                    return ids
            self.note(f"child plans deeper than {MAX_PLAN_DEPTH} levels were not loaded")
        except AuthError:
            raise
        except ApiError as exc:
            self._setup_problem(f"child plans not loaded ({exc}); using plan {cfg.plan_id} only")
            return [cfg.plan_id]
        return ids

    def _setup_run(self, client: TmsClient, cfg: PluginConfig) -> None:
        """Find/create the test run and make sure it contains the plan's tests (TestY >= 2.2)."""
        if not (cfg.run_name or cfg.run_id) or cfg.project_id is None:
            return
        test_ids = sorted({t for ids in self.plan.values() for t in ids})
        try:
            if cfg.run_id is not None:
                info, warning = use_run_by_id(client, cfg.project_id, cfg.run_id, test_ids)
            else:
                name = render_template(
                    cfg.run_name, template_vars(self.environ, cfg.plan_id), "run name"
                )
                if not name:
                    raise ConfigError("the test run name is empty after formatting")
                info, warning = ensure_run_by_name(client, cfg.project_id, name, test_ids)
        except AuthError:
            raise
        except (ApiError, ConfigError, ValueError) as exc:
            if isinstance(exc, ApiError) and exc.status_code == 404:
                self._setup_problem(
                    "test runs are not available (TestY older than 2.2?); results are sent "
                    "without run_id"
                )
            else:
                self._setup_problem(f"test run not set up ({exc}); results are sent without it")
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
            self._setup_problem(f"{flags}: the plan is not available; running all tests")
            return None
        if self.degraded:
            self._setup_problem(f"{flags}: the plan was loaded only partially; running all tests")
            return None
        allowed = set(self.plan)
        if cfg.rerun_failed:
            failed = self._failed_cases(self.client, cfg)
            if failed is None:
                self._setup_problem("--testy-rerun-failed ignored: no usable last_status data")
                if not cfg.only_plan:
                    return None
            else:
                allowed &= failed
        self._allowed = allowed
        return allowed

    def _failed_cases(self, client: TmsClient, cfg: PluginConfig) -> set[int] | None:
        assert cfg.project_id is not None and self.resolver is not None
        names = cfg.failed_statuses or [cfg.status_map["failed"], cfg.status_map["error"]]
        ids = {sid for n in names if (sid := self.resolver.id_for(n)) is not None}
        missing = self.resolver.check(names)
        if missing:
            self.note(f"--testy-rerun-failed: status(es) not found in the project: {missing}")
        if not ids:
            return None
        lowered = {n.casefold() for n in names}
        if self.has_last_status:
            return {
                case
                for case, values in self.last_status.items()
                if any(_status_matches(v, ids, lowered) for v in values)
            }
        # The plan rows carry no `last_status`: ask the server to filter instead.
        try:
            rows = client.get_tests(
                cfg.project_id, self.plan_ids, last_status=",".join(str(i) for i in sorted(ids))
            )
        except ApiError as exc:
            self.note(f"--testy-rerun-failed: could not filter by last_status ({exc})")
            return None
        if rows.error:
            self.note(f"--testy-rerun-failed: last_status filter incomplete ({rows.error})")
            return None
        return {c for r in rows if (c := _case_id(r)) is not None}

    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node: Any) -> None:
        """xdist: the controller fetches the plan once and hands workers the allowed cases.

        Workers never touch the network; they only deselect against this list.
        """
        if not self.controller:
            return
        node.workerinput[ATTACH_KEY] = self.attach_mode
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
        if not (self.client and self.connected) or self.cfg is None or self.cfg.dry_run:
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
                    self.failed += 1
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

    def _abort(self, exc: ApiError, unsent: int) -> None:
        self.aborted = True
        self.failed += 1
        self.unsent += unsent
        if isinstance(exc, AuthError):
            self.note(f"authentication failed while sending results: {exc}")
        else:
            self.note(f"TestY is unreachable, remaining results are not sent: {exc}")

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
        comment = build_comment(
            res, name, redactor, cfg.max_comment_length, missing, self._allure_line(redactor)
        )
        attributes = {
            **self._extra_attributes(redactor),
            "pytest_nodeids": [redactor.redact(n.nodeid) for n in res.nodes],
        }
        uploads = build_uploads(
            res, name, cfg.attach, redactor, cfg.attach_max_bytes, self._feature_problem
        )
        try:
            extra = self._extra_fields(res, redactor)
        except (NetworkError, AuthError) as exc:
            self._abort(exc, len(test_ids) - 1)
            return
        for index, test_id in enumerate(test_ids):
            body_extra = dict(extra)
            try:
                attachment_ids = self._upload(uploads, cfg.project_id)
                if attachment_ids:
                    body_extra["attachments"] = attachment_ids
                reply = self.client.post_result(
                    cfg.project_id, test_id, status_id, comment, attributes, body_extra
                )
            except ReadTimeout as exc:
                # The POST may or may not have been processed: never resend it (duplicate), but
                # one slow answer does not prove the server is gone. A second one trips.
                self.read_timeouts += 1
                if self.read_timeouts >= 2:
                    self._abort(exc, len(test_ids) - index - 1)
                    break
                self.failed += 1
                self.note(f"result not confirmed (read timeout, not resent): {exc}")
            except (NetworkError, AuthError) as exc:
                self._abort(exc, len(test_ids) - index - 1)
                break
            except ApiError as exc:
                self.failed += 1
                self.note(f"failed to send results: {exc}")
            else:
                self.read_timeouts = 0
                self.sent += 1
                logger.info(
                    "TestY: case %s (test %s) -> %s",
                    res.case_id,
                    test_id,
                    reply.get("status_text", name),
                )
        self._collect_client_notes()

    def _extra_attributes(self, redactor: Redactor) -> dict[str, str]:
        """CI metadata and ``--testy-attr`` pairs: comma-free keys, redacted values."""
        cfg = self.cfg
        assert cfg is not None
        pairs: dict[str, str] = {}
        if cfg.ci_meta:
            pairs.update(detect_ci(self.environ).attributes())
        pairs.update(cfg.attrs)
        return {
            sanitize_key(k): redactor.redact(v)[:MAX_ATTR_LENGTH]
            for k, v in pairs.items()
            if sanitize_key(k) and k != "pytest_nodeids"
        }

    def _allure_line(self, redactor: Redactor) -> str:
        cfg = self.cfg
        if cfg is None or not cfg.allure_url:
            return ""
        if not getattr(self.config.option, "allure_report_dir", None):
            return ""  # allure-pytest is not active: do not link to a report that is not made
        try:
            url = render_template(
                cfg.allure_url, template_vars(self.environ, cfg.plan_id), "allure url"
            )
        except ValueError:
            return ""
        return f"Allure: {redactor.redact(url)}" if url else ""

    def _extra_fields(self, res: CaseResult, redactor: Redactor) -> dict[str, Any]:
        """Optional result fields: run id, duration and step results."""
        cfg = self.cfg
        assert cfg is not None
        extra: dict[str, Any] = {}
        if self.run is not None:
            extra["run_id"] = self.run.run_id
        if cfg.send_duration:
            seconds = sum(n.duration for n in res.nodes)
            extra["execution_time"] = max(
                1, round(seconds * (1000 if cfg.duration_unit == "ms" else 1))
            )
        steps_results = self._steps_results(res)
        if steps_results:
            extra["steps_results"] = steps_results
        return extra

    def _upload(self, uploads: list[Upload], project_id: int) -> list[int]:
        """Upload files for one result (one set per test: an attachment belongs to one result)."""
        ids: list[int] = []
        if self.attach_disabled or self.client is None:
            return ids
        for up in uploads:
            try:
                ids.extend(self.client.upload_attachment(project_id, up.name, up.data, up.mime))
                self.uploaded += 1
            except (NetworkError, AuthError):
                raise
            except ApiError as exc:
                if exc.status_code == 404:
                    self.attach_disabled = True
                    self._feature_problem(
                        "attachments are not supported by this TestY (HTTP 404); "
                        "results are sent without attachments"
                    )
                    break
                self._feature_problem(f"attachment {up.name!r} not uploaded: {exc}")
        return ids

    def _case_steps(self, case_id: int) -> list[tuple[int, str]] | None:
        """Steps of a case, fetched once; ``None`` if they are unavailable."""
        if case_id in self.case_steps:
            return self.case_steps[case_id]
        assert self.client is not None
        try:
            steps: list[tuple[int, str]] | None = case_steps(self.client.get_case(case_id))
        except (NetworkError, AuthError):
            raise
        except ApiError as exc:
            self._feature_problem(f"case {case_id}: steps not sent, cannot read the case ({exc})")
            steps = None
        self.case_steps[case_id] = steps
        return steps

    def _steps_results(self, res: CaseResult) -> list[dict[str, int]]:
        cfg = self.cfg
        assert cfg is not None
        recorded = [step for node in res.nodes for step in node.steps]
        if not (cfg.steps and recorded):
            return []
        steps = self._case_steps(res.case_id)
        if steps is None:
            return []
        outcome, problems = match_steps(recorded, steps)
        if problems:
            self._feature_problem(
                f"case {res.case_id}: steps not matched to the TestY case: {', '.join(problems)}"
            )
        results: list[dict[str, int]] = []
        for step_id, key in outcome.items():
            status_id = self.status_ids.get(key)
            if status_id is None:
                self._feature_problem(f"no status id for step outcome {key!r}; step not sent")
                continue
            results.append({"step": step_id, "status": status_id})
        return results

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
            context.cleanup_tempdir()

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
            self.failed += 1
            self.note(f"unexpected {type(exc).__name__} while sending results: {exc}")
        if cfg.strict and self._problems() and session.exitstatus == 0:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def _problems(self) -> bool:
        return bool(
            self.failed or self.unmatched or self.unsent or self.degraded or self.feature_errors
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
        if not self.client:
            return
        for res in results:
            self._dispatch(res, len(self.expected.get(res.case_id, ())))
        self._collect_client_notes()

    # -- summary -----------------------------------------------------------------------
    def pytest_terminal_summary(self, terminalreporter: pytest.TerminalReporter) -> None:
        cfg = self.cfg
        if not (self.controller and (self.notes or self.nodes)):
            return  # nothing to say: no empty "TestY" separator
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
            if self.run is not None:
                created = "created" if self.run.created else "used"
                tr.write_line(f"test run {created}: {self.run.name or '-'} (id {self.run.run_id})")
            if cfg.attach != "none" and not self.attach_disabled:
                tr.write_line(f"attachments uploaded: {self.uploaded}")
            if self.filtered:
                tr.write_line(
                    f"deselected by --testy-only-plan/--testy-rerun-failed: {self.filtered}"
                )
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
    plugin = config.pluginmanager.get_plugin(PLUGIN_NAME)
    if plugin is not None:
        config.pluginmanager.unregister(plugin)
