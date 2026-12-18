"""Sending one case: comment, attributes, attachments, step results and the circuit breaker."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pytest_testy.attach import Upload, build_uploads
from pytest_testy.ci import detect_ci, render_template, sanitize_key, template_vars
from pytest_testy.client import ApiError, AuthError, NetworkError, ReadTimeout, TmsClient
from pytest_testy.config import PluginConfig
from pytest_testy.errors import Kind, classify, raise_if_auth
from pytest_testy.redact import Redactor
from pytest_testy.results import CaseResult, build_comment
from pytest_testy.runs import RunInfo
from pytest_testy.steps import case_steps, match_steps

logger = logging.getLogger("pytest_testy")

MAX_ATTR_LENGTH = 500


@dataclass
class Stats:
    """Counters shown in the summary (shared between the plugin and the sender)."""

    sent: int = 0
    failed: int = 0
    unsent: int = 0
    uploaded: int = 0
    feature_errors: int = 0
    read_timeouts: int = 0
    aborted: bool = False
    attach_disabled: bool = False


class Sender:
    def __init__(
        self,
        client: TmsClient,
        cfg: PluginConfig,
        status_ids: Mapping[str, int | None],
        redactor: Redactor,
        environ: Mapping[str, str],
        stats: Stats,
        note: Callable[[str], None],
        feature_problem: Callable[[str], None],
        run: RunInfo | None = None,
        allure_active: bool = False,
    ) -> None:
        self.client = client
        self.cfg = cfg
        self.status_ids = status_ids
        self.base_redactor = redactor
        self.environ = environ
        self.stats = stats
        self.note = note
        self.feature_problem = feature_problem
        self.run = run
        self.allure_active = allure_active
        self.case_step_cache: dict[int, list[tuple[int, str]] | None] = {}

    # -- circuit breaker ----------------------------------------------------------------
    def abort(self, exc: ApiError, unsent: int) -> None:
        self.stats.aborted = True
        self.stats.failed += 1
        self.stats.unsent += unsent
        if isinstance(exc, AuthError):
            self.note(f"authentication failed while sending results: {exc}")
        else:
            self.note(f"TestY is unreachable, remaining results are not sent: {exc}")

    # -- one case ------------------------------------------------------------------------
    def send(
        self,
        res: CaseResult,
        status_name: str,
        status_id: int,
        test_ids: list[int],
        missing: int,
    ) -> None:
        cfg, stats = self.cfg, self.stats
        assert cfg.project_id is not None
        redactor = self.base_redactor.extended(self.client.secrets)
        comment = build_comment(
            res, status_name, redactor, cfg.max_comment_length, missing, self._allure_line(redactor)
        )
        attributes = {
            **self._extra_attributes(redactor),
            "pytest_nodeids": [redactor.redact(n.nodeid) for n in res.nodes],
        }
        uploads = build_uploads(
            res, status_name, cfg.attach, redactor, cfg.attach_max_bytes, self.feature_problem
        )
        try:
            # Uploads and step lookups are optional features: their failures never count towards
            # the result-POST breaker (only a rejected credential stops everything).
            attachment_ids = self._upload(uploads, cfg.project_id)
            extra = self._extra_fields(res)
        except AuthError as exc:
            self.abort(exc, len(test_ids) - 1)
            return
        if attachment_ids:
            extra["attachments"] = attachment_ids  # the server copies an id per result
        for index, test_id in enumerate(test_ids):
            try:
                reply = self.client.post_result(
                    cfg.project_id, test_id, status_id, comment, attributes, dict(extra)
                )
            except ReadTimeout as exc:
                # The POST may or may not have been processed: never resend it (duplicate), but
                # one slow answer does not prove the server is gone. A second one trips.
                stats.read_timeouts += 1
                if stats.read_timeouts >= 2:
                    self.abort(exc, len(test_ids) - index - 1)
                    break
                stats.failed += 1
                self.note(f"result not confirmed (read timeout, not resent): {exc}")
            except (NetworkError, AuthError) as exc:
                self.abort(exc, len(test_ids) - index - 1)
                break
            except ApiError as exc:
                stats.failed += 1
                self.note(f"failed to send results: {exc}")
            else:
                stats.read_timeouts = 0
                stats.sent += 1
                logger.info(
                    "TestY: case %s (test %s) -> %s",
                    res.case_id,
                    test_id,
                    reply.get("status_text", status_name),
                )
        for warning in self.client.warnings:
            self.note(warning)

    # -- result content --------------------------------------------------------------------
    def _extra_attributes(self, redactor: Redactor) -> dict[str, str]:
        """CI metadata and ``--testy-attr`` pairs: comma-free keys, redacted values."""
        pairs: dict[str, str] = {}
        if self.cfg.ci_meta:
            pairs.update(detect_ci(self.environ).attributes())
        pairs.update(self.cfg.attrs)
        return {
            sanitize_key(k): redactor.redact(v)[:MAX_ATTR_LENGTH]
            for k, v in pairs.items()
            if sanitize_key(k) and k != "pytest_nodeids"
        }

    def _allure_line(self, redactor: Redactor) -> str:
        if not (self.cfg.allure_url and self.allure_active):
            return ""  # allure-pytest is not active: do not link to a report that is not made
        try:
            url = render_template(
                self.cfg.allure_url, template_vars(self.environ, self.cfg.plan_id), "allure url"
            )
        except ValueError:
            return ""
        return f"Allure: {redactor.redact(url)}" if url else ""

    def _extra_fields(self, res: CaseResult) -> dict[str, Any]:
        """Optional result fields: run id, duration and step results."""
        extra: dict[str, Any] = {}
        if self.run is not None:
            extra["run_id"] = self.run.run_id
        if self.cfg.send_duration:
            seconds = sum(n.duration for n in res.nodes)
            extra["execution_time"] = max(
                1, round(seconds * (1000 if self.cfg.duration_unit == "ms" else 1))
            )
        steps_results = self._steps_results(res)
        if steps_results:
            extra["steps_results"] = steps_results
        return extra

    # -- attachments ---------------------------------------------------------------------------
    def _upload(self, uploads: list[Upload], project_id: int) -> list[int]:
        """Upload a case's files once; every failure is a feature problem, never fatal."""
        ids: list[int] = []
        if self.stats.attach_disabled:
            return ids
        for up in uploads:
            try:
                ids.extend(self.client.upload_attachment(project_id, up.name, up.data, up.mime))
                self.stats.uploaded += 1
            except ApiError as exc:
                raise_if_auth(exc)
                kind = classify(exc)
                if kind in (Kind.TIMEOUT, Kind.NETWORK) or exc.status_code in (403, 404):
                    # Not supported / not permitted / hanging: stop trying, keep reporting.
                    self.stats.attach_disabled = True
                    if exc.status_code == 404:
                        why = "attachments are not supported by this TestY (HTTP 404)"
                    elif exc.status_code == 403:
                        why = "no permission to upload attachments (HTTP 403)"
                    else:
                        why = f"attachment upload failed ({exc}); attachments disabled"
                    self.feature_problem(f"{why}; results are sent without attachments")
                    break
                self.feature_problem(f"attachment {up.name!r} not uploaded: {exc}")
        return ids

    # -- steps -----------------------------------------------------------------------------------
    def _case_steps(self, case_id: int) -> list[tuple[int, str]] | None:
        """Steps of a case, fetched once; ``None`` if they are unavailable."""
        if case_id in self.case_step_cache:
            return self.case_step_cache[case_id]
        try:
            steps: list[tuple[int, str]] | None = case_steps(self.client.get_case(case_id))
        except ApiError as exc:
            raise_if_auth(exc)
            self.feature_problem(f"case {case_id}: steps not sent, cannot read the case ({exc})")
            steps = None
        self.case_step_cache[case_id] = steps
        return steps

    def _steps_results(self, res: CaseResult) -> list[dict[str, int]]:
        recorded = [step for node in res.nodes for step in node.steps]
        if not (self.cfg.steps and recorded):
            return []
        steps = self._case_steps(res.case_id)
        if steps is None:
            return []
        outcome, problems = match_steps(recorded, steps)
        if problems:
            self.feature_problem(
                f"case {res.case_id}: steps not matched to the TestY case: {', '.join(problems)}"
            )
        results: list[dict[str, int]] = []
        for step_id, key in outcome.items():
            status_id = self.status_ids.get(key)
            if status_id is None:
                self.feature_problem(f"no status id for step outcome {key!r}; step not sent")
                continue
            results.append({"step": step_id, "status": status_id})
        return results
