"""Loading the plan: tests per case, descendant plans and ``last_status`` based selection."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pytest_testy.client import ApiError, Paged, TmsClient
from pytest_testy.errors import raise_if_auth
from pytest_testy.status import StatusResolver

MAX_PLAN_DEPTH = 10
MAX_PLANS = 500


def case_id_of(row: dict[str, Any]) -> int | None:
    """``case`` is an int in TestY 2.x; tolerate an embedded object with an ``id``."""
    case = row.get("case")
    if isinstance(case, dict):
        case = case.get("id")
    try:
        return int(case)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


@dataclass
class PlanData:
    """What the plan contains: case id -> test ids, and the raw ``last_status`` values."""

    plan: dict[int, list[int]] = field(default_factory=dict)
    last_status: dict[int, list[Any]] = field(default_factory=dict)
    has_last_status: bool = False
    plan_ids: list[int] = field(default_factory=list)
    malformed: int = 0

    def add_rows(self, rows: list[dict[str, Any]]) -> None:
        for row in rows:
            case_id = case_id_of(row)
            try:
                test_id: int | None = int(row["id"])
            except (KeyError, TypeError, ValueError):
                test_id = None
            if case_id is None or test_id is None:
                self.malformed += 1
                continue
            self.plan.setdefault(case_id, []).append(test_id)
            if "last_status" in row:
                self.has_last_status = True
                self.last_status.setdefault(case_id, []).append(row["last_status"])


def plan_and_descendants(
    client: TmsClient, project_id: int, plan_id: int, note: Callable[[str], None]
) -> list[int]:
    """The plan plus all descendant plans, with cycle, depth and size guards.

    All-or-nothing: raises :class:`ApiError` if any level cannot be listed completely.
    """
    ids = [plan_id]
    seen = {plan_id}
    frontier = [plan_id]
    for _ in range(MAX_PLAN_DEPTH):
        children: list[int] = []
        for parent in frontier:
            try:
                rows = client.get_child_plans(project_id, parent)
            except ApiError as exc:
                raise_if_auth(exc)
                raise
            if rows.error:
                raise ApiError(rows.error)
            for row in rows:
                pid = row.get("id")
                # An old server may ignore ?parent= and list every plan: check the link.
                if "parent" in row and case_id_of({"case": row["parent"]}) != parent:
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
    note(f"child plans deeper than {MAX_PLAN_DEPTH} levels were not loaded")
    return ids


def status_matches(raw: Any, ids: set[int], names: set[str]) -> bool:
    """A row's ``last_status`` may be an id (TestY 2.2), a name or an object holding either."""
    if isinstance(raw, dict):
        return status_matches(raw.get("id"), ids, names) or status_matches(
            raw.get("name"), ids, names
        )
    if isinstance(raw, bool) or raw is None:
        return False
    if isinstance(raw, int):
        return raw in ids
    text = str(raw).strip()
    return text.casefold() in names or (text.isdecimal() and int(text) in ids)


def failed_cases(
    client: TmsClient,
    project_id: int,
    data: PlanData,
    resolver: StatusResolver,
    names: list[str],
    note: Callable[[str], None],
) -> set[int] | None:
    """Cases whose plan-wide ``last_status`` is one of ``names``; ``None`` if undeterminable."""
    ids = {sid for n in names if (sid := resolver.id_for(n)) is not None}
    missing = resolver.check(names)
    if missing:
        note(f"--testy-rerun-failed: status(es) not found in the project: {missing}")
    if not ids:
        return None
    lowered = {n.casefold() for n in names}
    if data.has_last_status:
        return {
            case
            for case, values in data.last_status.items()
            if any(status_matches(v, ids, lowered) for v in values)
        }
    # The plan rows carry no `last_status`: ask the server to filter instead.
    try:
        rows: Paged = client.get_tests(
            project_id, data.plan_ids, last_status=",".join(str(i) for i in sorted(ids))
        )
    except ApiError as exc:
        raise_if_auth(exc)
        note(f"--testy-rerun-failed: could not filter by last_status ({exc})")
        return None
    if rows.error:
        note(f"--testy-rerun-failed: last_status filter incomplete ({rows.error})")
        return None
    return {c for r in rows if (c := case_id_of(r)) is not None}
