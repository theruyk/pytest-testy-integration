"""Shared helpers for tests that run a sample project against the fake TestY server."""

from __future__ import annotations

from typing import Any

import pytest

from tests.fake_testy import FakeServer

ARGS = ("--testy", "--testy-plan=7")


def go(pytester: pytest.Pytester, source: str, *extra: str, **files: str) -> Any:
    """Write ``test_sample.py`` (plus extra files such as ``conftest``) and run with --testy."""
    pytester.makepyfile(test_sample=source)
    for name, text in files.items():
        pytester.makepyfile(**{name: text})
    return pytester.runpytest(*ARGS, *extra)


def posted(server: FakeServer) -> dict[int, dict[str, Any]]:
    """Results by test id (asserts one result per test)."""
    out: dict[int, dict[str, Any]] = {}
    for rec in server.state.results:
        assert rec["test"] not in out, f"duplicate result for test {rec['test']}"
        out[rec["test"]] = rec
    return out
