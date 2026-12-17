"""Backward-compatibility shim for 1.x code.

Keeps ``from testy_plugin import testy`` and ``pytest_plugins = ["testy_plugin"]``
working. The real plugin lives in :mod:`pytest_testy.plugin` and is normally loaded
through the ``pytest11`` entry point. The hooks below only delegate when that module
is *not* already registered (for example with ``PYTEST_DISABLE_PLUGIN_AUTOLOAD=1``),
so hooks never run twice.
"""

from __future__ import annotations

import pytest

from pytest_testy import plugin as _impl
from pytest_testy.markers import testy
from pytest_testy.plugin import testy_attach

__all__ = ["testy", "testy_attach"]

#: Lets pytest_testy tell this shim apart from a copied 1.x ``testy_plugin.py``.
__testy_shim__ = True


def pytest_addoption(parser: pytest.Parser, pluginmanager: pytest.PytestPluginManager) -> None:
    if not pluginmanager.is_registered(_impl):
        _impl.pytest_addoption(parser)


def pytest_configure(config: pytest.Config) -> None:
    if not config.pluginmanager.is_registered(_impl):
        _impl.pytest_configure(config)


def pytest_unconfigure(config: pytest.Config) -> None:
    if not config.pluginmanager.is_registered(_impl):
        _impl.pytest_unconfigure(config)
