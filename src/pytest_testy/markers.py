"""The ``testy`` marker and the ``@testy.id`` decorator."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, TypeVar, cast

import pytest

MARKER_NAME = "testy"

F = TypeVar("F")


def validate_ids(ids: Iterable[Any]) -> tuple[int, ...]:
    """Return ``ids`` as a tuple of positive ints or raise ``TypeError``/``ValueError``."""
    result: list[int] = []
    for raw in ids:
        value = raw
        if isinstance(value, str) and value.strip().isdecimal():
            value = int(value)
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"TestY case ids must be integers or numeric strings, got {raw!r}")
        if value <= 0:
            raise ValueError(f"TestY case ids must be positive, got {value}")
        result.append(value)
    if not result:
        raise ValueError("at least one TestY case id is required")
    return tuple(result)


def register_marker(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "testy(*case_ids): link the test to TestY case ids, e.g. @pytest.mark.testy(1156, 1157)",
    )


def ids_for_item(item: pytest.Item) -> tuple[int, ...]:
    """Collect and validate case ids from all ``testy`` markers (function, class, module)."""
    collected: list[Any] = []
    for mark in item.iter_markers(MARKER_NAME):
        collected.extend(mark.args)
    if not collected:
        return ()
    # De-duplicate while keeping order.
    return tuple(dict.fromkeys(validate_ids(collected)))


class _Testy:
    """Namespace object exposed as ``testy``."""

    def id(self, *ids: int) -> Callable[[F], F]:
        """Decorator equivalent to ``@pytest.mark.testy(*ids)``."""
        validated = validate_ids(ids)
        mark = pytest.mark.testy(*validated)

        def decorator(obj: F) -> F:
            return cast(F, mark(obj))

        return decorator


testy = _Testy()
