"""Map the steps recorded by ``testy.step`` to the step ids of a TestY case."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pytest_testy.context import StepRecord
from pytest_testy.status import SEVERITY

_STEP_KEYS = ("failed", "skipped", "passed")  # worst first


def _order(row: dict[str, Any]) -> int:
    value = row.get("sort_order")
    return value if isinstance(value, int) else 0


def case_steps(case: dict[str, Any]) -> list[tuple[int, str]]:
    """``(step id, name)`` in scenario order (``sort_order``); malformed entries are dropped."""
    rows = [r for r in case.get("steps") or [] if isinstance(r, dict)]
    rows = [r for r in rows if isinstance(r.get("id"), int) and not isinstance(r.get("id"), bool)]
    rows.sort(key=_order)
    return [(int(r["id"]), str(r.get("name") or "")) for r in rows]


def _norm(name: str) -> str:
    return " ".join(name.split()).casefold()


def match_steps(
    recorded: Iterable[StepRecord], steps: list[tuple[int, str]]
) -> tuple[dict[int, str], list[str]]:
    """Returns ``({case step id: outcome key}, problems)``; the worst outcome wins per step.

    A recorded step matches by 1-based ``index`` when it has one, else by name (case-insensitive,
    whitespace-trimmed). Same-named recorded steps take consecutive same-named case steps.
    Only ids taken from ``steps`` (the case itself) are ever returned.
    """
    outcome: dict[int, str] = {}
    problems: list[str] = []
    used: set[int] = set()
    for rec in recorded:
        target: int | None = None
        if rec.index is not None:
            if 1 <= rec.index <= len(steps):
                target = steps[rec.index - 1][0]
            else:
                problems.append(f"{rec.name!r} (index {rec.index} out of 1..{len(steps)})")
        else:
            candidates = [sid for sid, name in steps if _norm(name) == _norm(rec.name)]
            if candidates:
                target = next((c for c in candidates if c not in used), candidates[0])
            else:
                problems.append(f"{rec.name!r}")
        if target is None:
            continue
        used.add(target)
        key = rec.status if rec.status in _STEP_KEYS else "failed"
        previous = outcome.get(target)
        if previous is None or SEVERITY.index(key) < SEVERITY.index(previous):
            outcome[target] = key
    return outcome, problems
