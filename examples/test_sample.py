"""Sample tests for trying the plugin against the fake TestY server (see examples/README.md)."""

import pytest


@pytest.mark.testy(1156)
def test_passes():
    assert True


@pytest.mark.testy(1157)
def test_fails():
    assert 1 + 1 == 3, "arithmetic is broken"


@pytest.mark.testy(1158)
@pytest.mark.parametrize("n", [1, 2, 3])
def test_parametrized(n):
    if n == 3:
        pytest.skip("not supported yet")


def test_not_linked():
    assert True
