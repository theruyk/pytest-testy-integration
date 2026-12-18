"""Outcome mapping and aggregation, via pytester with mocked HTTP."""

from __future__ import annotations

import pytest

from tests.conftest import Api

ARGS = ("--testy", "--testy-plan=7")


def test_outcome_mapping(pytester: pytest.Pytester, testy_env: dict[str, str], api: Api) -> None:
    api.setup([1, 2, 3, 4, 5, 6, 7, 8, 9])
    pytester.makepyfile(
        test_m="""
        import pytest

        @pytest.fixture
        def bad_setup():
            raise RuntimeError("setup boom")

        @pytest.fixture
        def bad_teardown():
            yield
            raise RuntimeError("teardown boom")

        @pytest.mark.testy(1)
        def test_pass(): pass

        @pytest.mark.testy(2)
        def test_fail(): assert False, "call boom"

        @pytest.mark.testy(3)
        def test_setup_error(bad_setup): pass

        @pytest.mark.testy(4)
        def test_teardown_error(bad_teardown): pass

        @pytest.mark.testy(5)
        def test_skip(): pytest.skip("not today")

        @pytest.mark.testy(6)
        @pytest.mark.xfail(reason="known bug")
        def test_xfail(): assert False

        @pytest.mark.testy(7)
        @pytest.mark.xfail(reason="fixed?")
        def test_xpass(): pass

        @pytest.mark.testy(8)
        @pytest.mark.xfail(strict=True, reason="strict")
        def test_xpass_strict(): pass

        @pytest.mark.testy(9)
        @pytest.mark.skipif(True, reason="cond")
        def test_skipif(): pass
        """
    )
    result = pytester.runpytest(*ARGS)
    assert result.ret == 1
    assert api.status_by_case() == {
        1: "Passed",
        2: "Failed",
        3: "Broken",
        4: "Broken",
        5: "Skipped",
        6: "Skipped",
        7: "Passed",
        8: "Failed",
        9: "Skipped",
    }
    assert "call boom" in api.comment(2)
    assert "in setup" in api.comment(3) and "setup boom" in api.comment(3)
    assert "in teardown" in api.comment(4)
    assert "not today" in api.comment(5)
    assert "known bug" in api.comment(6)
    assert "XPASS(strict)" in api.comment(8)
    body = api.posts[0]
    assert "execution_time" not in body
    assert body["attributes"] == {"pytest_nodeids": ["test_m.py::test_pass"]}
    result.stdout.fnmatch_lines(["*results sent: 9, failed: 0, cases not in plan: 0*"])


def test_status_map_override_via_env(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.setup([1])
    monkeypatch.setenv("TESTY_STATUS_MAP", "error=Blocked")
    pytester.makepyfile(
        test_m="""
        import pytest
        @pytest.fixture
        def boom(): raise ValueError
        @pytest.mark.testy(1)
        def test_a(boom): pass
        """
    )
    pytester.runpytest(*ARGS)
    assert api.status_by_case() == {1: "Blocked"}


def test_unknown_status_name_disables_with_warning(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.setup([1])
    monkeypatch.setenv("TESTY_STATUS_MAP", "passed=Fantastic")
    pytester.makepyfile(test_m="import pytest\n@pytest.mark.testy(1)\ndef test_a(): pass\n")
    result = pytester.runpytest(*ARGS)
    assert result.ret == 0 and api.posts == []
    result.stdout.fnmatch_lines(["*Fantastic*"])


def test_parametrized_classes_and_duplicate_names(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([10, 20, 30, 40, 50])
    pytester.makepyfile(
        **{
            "pkg_a/__init__": "",
            "pkg_b/__init__": "",
            "pkg_a/test_dup": """
            import pytest
            @pytest.mark.testy(10)
            def test_same(): pass
            """,
            "pkg_b/test_dup": """
            import pytest
            @pytest.mark.testy(20)
            def test_same(): assert False
            """,
            "test_cls": """
            import pytest

            @pytest.mark.testy(30)
            class TestGroup:
                def test_one(self): pass
                def test_two(self): pass

            class TestOther:
                @pytest.mark.testy(40)
                def test_method(self): pass

            @pytest.mark.testy(50)
            @pytest.mark.parametrize("n", [1, 2, 3])
            def test_param(n):
                assert n != 2
            """,
        }
    )
    result = pytester.runpytest(*ARGS)
    assert result.ret == 1
    assert api.status_by_case() == {
        10: "Passed",
        20: "Failed",
        30: "Passed",
        40: "Passed",
        50: "Failed",  # worst-wins across the three parametrized runs
    }
    comment = api.comment(50)
    for n in (1, 2, 3):
        assert f"test_cls.py::test_param[{n}]" in comment
    assert "passed" in comment and "failed" in comment
    assert api.comment(30).count("TestGroup::") == 2
    (body30,) = [b for b in api.posts if api.test_to_case[b["test"]] == 30]
    assert body30["attributes"]["pytest_nodeids"] == [
        "test_cls.py::TestGroup::test_one",
        "test_cls.py::TestGroup::test_two",
    ]


@pytest.mark.parametrize(
    ("bodies", "expected"),
    [
        (["pass", "assert False"], "Failed"),
        (["pass", "pytest.skip('x')"], "Skipped"),
        (["pass", "pass"], "Passed"),
        (["pytest.skip('x')", "assert False"], "Failed"),
    ],
)
def test_worst_wins_per_case(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    api: Api,
    bodies: list[str],
    expected: str,
) -> None:
    api.setup([1])
    src = "import pytest\n"
    for i, body in enumerate(bodies):
        src += f"@pytest.mark.testy(1)\ndef test_{i}():\n    {body}\n"
    pytester.makepyfile(test_w=src)
    pytester.runpytest(*ARGS)
    assert api.status_by_case() == {1: expected}


def test_one_test_two_cases_and_unmatched_case(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1, 2])
    pytester.makepyfile(
        test_m="""
        import pytest
        @pytest.mark.testy(1, 2, 99)
        def test_a(): pass
        """
    )
    result = pytester.runpytest(*ARGS)
    assert api.status_by_case() == {1: "Passed", 2: "Passed"}
    result.stdout.fnmatch_lines(["*cases not in plan: 1*", "*case ids not found in plan 7: 99*"])


def test_unmarked_tests_send_nothing(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1])
    pytester.makepyfile(test_m="def test_a(): pass\n")
    assert pytester.runpytest(*ARGS).ret == 0
    assert api.posts == []


def test_invalid_marker_is_usage_error(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1])
    pytester.makepyfile(test_m="import pytest\n@pytest.mark.testy('x')\ndef test_a(): pass\n")
    result = pytester.runpytest(*ARGS)
    assert result.ret == 4
    result.stderr.fnmatch_lines(["*invalid testy marker*"])


def test_nothing_happens_without_flag(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    pytester.makepyfile(test_m="import pytest\n@pytest.mark.testy(1)\ndef test_a(): pass\n")
    assert pytester.runpytest().ret == 0
    assert len(api.rsps.calls) == 0
