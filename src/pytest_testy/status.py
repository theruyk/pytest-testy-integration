"""Outcome keys, outcome -> TestY status name mapping and name -> id resolution."""

from __future__ import annotations

import logging
from collections.abc import Iterable

from pytest_testy.client import ApiError, AuthError, NetworkError, Paged, TmsClient

logger = logging.getLogger("pytest_testy")

#: Outcome keys from the most to the least severe. Worst-wins aggregation uses this order.
SEVERITY: tuple[str, ...] = ("failed", "error", "skipped", "xfailed", "xpassed", "passed")

DEFAULT_STATUS_MAP: dict[str, str] = {
    "passed": "Passed",
    "failed": "Failed",
    "error": "Broken",
    "skipped": "Skipped",
    "xfailed": "Skipped",
    "xpassed": "Passed",
}

#: Ids used by TestY before statuses became configurable (< 1.3.3).
LEGACY_STATUS_IDS: dict[str, int] = {
    "failed": 1,
    "passed": 2,
    "skipped": 3,
    "broken": 4,
    "blocked": 5,
    "retest": 6,
}


def parse_status_entries(entries: Iterable[str]) -> dict[str, str]:
    """Parse ``key=Name`` strings. Raises ``ValueError`` on malformed input or unknown keys."""
    result: dict[str, str] = {}
    for entry in entries:
        key, sep, name = entry.partition("=")
        key, name = key.strip().lower(), name.strip()
        if not sep or not name:
            raise ValueError(f"invalid status mapping {entry!r}, expected key=StatusName")
        if key not in SEVERITY:
            raise ValueError(
                f"unknown outcome {key!r} in status mapping; valid: {', '.join(SEVERITY)}"
            )
        result[key] = name
    return result


def merge_status_map(*layers: dict[str, str]) -> dict[str, str]:
    """Defaults, then each layer in order (later layers win)."""
    merged = dict(DEFAULT_STATUS_MAP)
    for layer in layers:
        merged.update(layer)
    return merged


class StatusResolver:
    """Resolves status names to ids for a project (case-insensitive)."""

    def __init__(self, ids_by_name: dict[str, int], legacy: bool = False) -> None:
        self._ids = {name.lower(): sid for name, sid in ids_by_name.items()}
        self.legacy = legacy

    @classmethod
    def from_client(cls, client: TmsClient, project_id: int) -> StatusResolver:
        reason = ""
        try:
            rows = client.get_statuses(project_id)
        except (NetworkError, AuthError):
            raise  # an unreachable or hostile server is not "an old TestY": do not guess ids
        except ApiError as exc:
            if exc.status_code not in (None, 200, 404, 405):
                raise
            reason = str(exc)
            rows = Paged()
        ids = {
            str(row["name"]): int(row["id"])
            for row in rows
            if isinstance(row, dict) and "name" in row and "id" in row
        }
        if not ids:
            logger.warning(
                "TestY: could not resolve statuses by name (%s); using legacy status ids "
                "(Failed=1, Passed=2, Skipped=3, Broken=4, Blocked=5, Retest=6)",
                reason or "unexpected response",
            )
            return cls(dict(LEGACY_STATUS_IDS), legacy=True)
        return cls(ids)

    def id_for(self, name: str) -> int | None:
        return self._ids.get(name.lower())

    def check(self, names: Iterable[str]) -> list[str]:
        """Names that do not exist in this project."""
        return sorted({n for n in names if self.id_for(n) is None})

    def resolve_map(
        self, status_map: dict[str, str], overrides: dict[str, str]
    ) -> tuple[dict[str, int | None], list[str]]:
        """Resolve every outcome key to a status id, lazily and forgivingly.

        A default name that is missing (renamed/localised instance) falls back to the legacy
        id of that status if the project has a status with that id; the result is ``None``
        (and a note) if even that fails. A name the user configured explicitly must exist:
        otherwise ``ValueError`` is raised.
        """
        known = set(self._ids.values())
        resolved: dict[str, int | None] = {}
        notes: list[str] = []
        bad: list[str] = []
        for key, name in status_map.items():
            sid = self.id_for(name)
            if sid is not None:
                resolved[key] = sid
            elif key in overrides:
                bad.append(name)
            else:
                legacy = LEGACY_STATUS_IDS.get(name.lower())
                if legacy is not None and legacy in known:
                    resolved[key] = legacy
                    notes.append(f"status {name!r} not found by name; using legacy id {legacy}")
                else:
                    resolved[key] = None
                    notes.append(f"no TestY status found for outcome {key!r} ({name!r})")
        if bad:
            raise ValueError(
                f"configured status name(s) not found in the project: {sorted(set(bad))}; "
                f"available: {sorted(self._ids)}"
            )
        return resolved, notes
