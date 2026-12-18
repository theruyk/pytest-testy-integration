"""--testy-only-plan and --testy-rerun-failed."""

from __future__ import annotations

import pytest


def test_dry_run_cannot_filter_and_says_so(pytester: pytest.Pytester) -> None:
    result = pytester.runpytest("--testy", "--testy-dry-run", "--testy-only-plan")
    result.stdout.fnmatch_lines(["*plan is not available*"])
