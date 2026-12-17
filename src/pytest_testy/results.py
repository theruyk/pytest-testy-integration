"""Per-test outcome records, worst-wins aggregation per case, comment building."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, cast

import pytest

from pytest_testy.redact import Redactor, truncate
from pytest_testy.status import SEVERITY

PROPERTY_NAME = "testy_ids"
_DETAIL_LIMIT = 2000
_PASSING = {"passed", "xpassed"}


def _rank(key: str) -> int:
    return SEVERITY.index(key)


def classify(report: pytest.TestReport) -> str:
    """Map one phase report to an outcome key (see :data:`SEVERITY`)."""
    was_xfail = hasattr(report, "wasxfail")
    if report.when == "call":
        if report.passed:
            return "xpassed" if was_xfail else "passed"
        if report.skipped:
            return "xfailed" if was_xfail else "skipped"
        # Includes strict xpass, which pytest turns into a plain failure.
        return "failed"
    if report.failed:
        return "error"
    if report.skipped:
        return "xfailed" if was_xfail else "skipped"
    return "passed"


def describe(report: pytest.TestReport, key: str) -> str:
    if key in ("xfailed", "xpassed"):
        return str(getattr(report, "wasxfail", "") or "xfail")
    if key == "skipped":
        longrepr: Any = report.longrepr
        if isinstance(longrepr, tuple) and len(longrepr) >= 3:
            text = str(longrepr[2])
            return text.removeprefix("Skipped: ")
        return str(longrepr or "")
    return str(getattr(report, "longreprtext", "") or report.longrepr or "")


def ids_from_report(report: pytest.TestReport) -> tuple[int, ...]:
    for prop in report.user_properties:
        name, value = prop
        if name == PROPERTY_NAME:
            return tuple(int(v) for v in cast(Iterable[Any], value))
    return ()


@dataclass
class NodeRecord:
    nodeid: str
    case_ids: tuple[int, ...]
    phases: dict[str, str] = field(default_factory=dict)
    details: dict[str, str] = field(default_factory=dict)
    duration: float = 0.0

    def reset(self) -> None:
        """Forget earlier attempts (a new setup report starts a fresh run of the same test)."""
        self.phases.clear()
        self.details.clear()
        self.duration = 0.0

    def add(self, report: pytest.TestReport) -> None:
        when = report.when or "call"
        key = classify(report)
        self.phases[when] = key
        self.duration += report.duration
        if key in _PASSING:
            self.details.pop(when, None)
        else:
            self.details[when] = describe(report, key)[:_DETAIL_LIMIT]

    @property
    def complete(self) -> bool:
        """A node that only finished setup (e.g. interrupted run) has no verdict yet."""
        return "call" in self.phases or any(k != "passed" for k in self.phases.values())

    @property
    def key(self) -> str:
        return min(self.phases.values(), key=_rank)

    @property
    def worst_phase(self) -> str:
        return min(self.phases, key=lambda w: (_rank(self.phases[w]), w))


@dataclass
class CaseResult:
    case_id: int
    nodes: list[NodeRecord]

    @property
    def key(self) -> str:
        return min((n.key for n in self.nodes), key=_rank)


def aggregate(records: Iterable[NodeRecord]) -> tuple[list[CaseResult], int]:
    """Group complete records by case id. Returns (results sorted by case id, incomplete count)."""
    by_case: dict[int, list[NodeRecord]] = {}
    incomplete = 0
    for rec in records:
        if not rec.complete:
            incomplete += 1
            continue
        for case_id in rec.case_ids:
            by_case.setdefault(case_id, []).append(rec)
    results = [
        CaseResult(cid, sorted(nodes, key=lambda n: n.nodeid)) for cid, nodes in by_case.items()
    ]
    return sorted(results, key=lambda r: r.case_id), incomplete


def build_comment(
    result: CaseResult, status_name: str, redactor: Redactor, limit: int, missing: int = 0
) -> str:
    lines = [f"pytest: {status_name} ({len(result.nodes)} test(s) for case {result.case_id})"]
    if missing:
        total = len(result.nodes) + missing
        lines.append(f"note: {missing} of {total} linked tests did not run")
    for node in result.nodes:
        phase = node.worst_phase
        where = f" in {phase}" if node.key != "passed" and phase != "call" else ""
        lines.append(f"- {node.nodeid}: {node.key}{where} ({node.duration:.2f}s)")
    detail_blocks = []
    for node in result.nodes:
        if node.key in _PASSING:
            continue
        text = node.details.get(node.worst_phase, "").strip()
        if text:
            detail_blocks.append(f"[{node.nodeid}] {node.worst_phase}:\n{text}")
    text = "\n".join(lines)
    if detail_blocks:
        text += "\n\n" + "\n\n".join(detail_blocks)
    return truncate(redactor.redact(text), limit)
