"""Error classification: the one place that decides what an API failure means.

* **auth** - credentials are bad (HTTP 401 anywhere, or 403 on a core endpoint such as
  ``/results/`` or ``/tests/``). Reporting cannot continue.
* **network / timeout** - the server is unreachable or slow.
* **feature** - anything else, notably a 403/404 on an *optional* endpoint (test runs, attachments,
  child plans, case steps): that single feature is disabled, reporting continues.
"""

from __future__ import annotations

from enum import Enum

#: A 403 on these means the token may not report here at all; elsewhere it is a missing permission.
CORE_PATH_PREFIXES = (
    "/api/v2/results/",
    "/api/v2/tests/",
    "/api/v2/statuses/",
    "/api/token",
)


class Kind(Enum):
    AUTH = "auth"
    NETWORK = "network"
    TIMEOUT = "timeout"
    API = "api"


def is_auth_status(status_code: int, path: str) -> bool:
    """Should this HTTP status be treated as an authentication failure?"""
    if status_code == 401:
        return True
    return status_code == 403 and any(p.rstrip("/") in path for p in CORE_PATH_PREFIXES)


def classify(exc: Exception) -> Kind:
    from pytest_testy.client import AuthError, NetworkError, ReadTimeout

    if isinstance(exc, AuthError):
        return Kind.AUTH
    if isinstance(exc, ReadTimeout):
        return Kind.TIMEOUT
    if isinstance(exc, NetworkError):
        return Kind.NETWORK
    return Kind.API


def raise_if_auth(exc: Exception) -> None:
    """Optional features call this first: only an auth failure may escape them."""
    if classify(exc) is Kind.AUTH:
        raise exc
