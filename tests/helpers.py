"""Shared helpers for tests that run a sample project against a mocked TestY (``responses``)."""

from __future__ import annotations

from typing import Any

import pytest

ARGS = ("--testy", "--testy-plan=7")


def go(pytester: pytest.Pytester, source: str, *extra: str, **files: str) -> Any:
    """Write ``test_sample.py`` (plus extra files such as ``conftest``) and run with --testy."""
    pytester.makepyfile(test_sample=source)
    for name, text in files.items():
        pytester.makepyfile(**{name: text})
    return pytester.runpytest(*ARGS, *extra)
