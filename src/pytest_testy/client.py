"""Small TestY REST client built on :mod:`requests`."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger("pytest_testy")

MAX_PAGES = 1000
PAGE_SIZE = 1000
#: Only idempotent methods are retried on 429/5xx. POSTing results is never retried blindly.
RETRY_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
RETRY_STATUSES = (429, 500, 502, 503, 504)


class ApiError(Exception):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class AuthError(ApiError):
    """Credentials were rejected (HTTP 401/403)."""


class UnsafeUrlError(ApiError):
    """The server sent a pagination URL pointing outside the configured origin."""


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    default = 443 if scheme == "https" else 80
    return scheme, (parts.hostname or "").lower(), parts.port or default


def build_session(verify: bool | str, retries: int, backoff: float) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=retries,
        backoff_factor=backoff,
        status_forcelist=RETRY_STATUSES,
        allowed_methods=RETRY_METHODS,
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.verify = verify
    return session


class TmsClient:
    def __init__(
        self,
        base_url: str,
        *,
        token: str | None = None,
        username: str | None = None,
        password: str | None = None,
        verify: bool | str = True,
        timeout: float = 30.0,
        retries: int = 3,
        backoff: float = 0.5,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._token = token
        self._username = username
        self._password = password
        self._access: str | None = None
        self._refresh: str | None = None
        self.session = session or build_session(verify, retries, backoff)

    # -- secrets -----------------------------------------------------------------
    @property
    def secrets(self) -> list[str]:
        """Every credential value this client currently holds (for redaction)."""
        return [s for s in (self._token, self._password, self._access, self._refresh) if s]

    # -- low level ---------------------------------------------------------------
    def _url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    def _auth_headers(self) -> dict[str, str]:
        if self._token:
            return {"Authorization": f"Token {self._token}"}
        if self._access:
            return {"Authorization": f"Bearer {self._access}"}
        return {}

    def _send(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        authenticated: bool = True,
    ) -> requests.Response:
        try:
            response = self.session.request(
                method,
                url,
                params=params,
                json=json,
                headers=self._auth_headers() if authenticated else None,
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            # str(exc) may embed the URL but never request headers/bodies.
            raise ApiError(f"{method} {urlsplit(url).path}: {type(exc).__name__}: {exc}") from exc
        if 300 <= response.status_code < 400:
            raise ApiError(
                f"{method} {urlsplit(url).path}: unexpected redirect "
                f"({response.status_code}) to {response.headers.get('Location', '?')!r}; "
                "update TESTY_URL to the final address",
                response.status_code,
            )
        return response

    @staticmethod
    def _raise_for_status(response: requests.Response, what: str) -> None:
        code = response.status_code
        if code < 400:
            return
        body = response.text[:200].replace("\n", " ")
        message = f"{what}: HTTP {code} {body}".rstrip()
        if code in (401, 403):
            raise AuthError(message, code)
        raise ApiError(message, code)

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> requests.Response:
        what = f"{method} {urlsplit(url).path}"
        response = self._send(method, url, params=params, json=json)
        if response.status_code == 401 and self._access and self._username:
            logger.debug("access token rejected, refreshing")
            self._reauthenticate()
            response = self._send(method, url, params=params, json=json)
        self._raise_for_status(response, what)
        return response

    def _json(self, response: requests.Response, what: str) -> Any:
        try:
            return response.json()
        except ValueError:
            raise ApiError(f"{what}: response is not valid JSON", response.status_code) from None

    # -- auth --------------------------------------------------------------------
    def login(self) -> None:
        """Authenticate with username/password (no-op for personal-token auth).

        JWT (``/api/token/``) is tried first. If the instance does not support it (404/405
        or no ``access`` in the reply) the legacy ``/api/token/obtain/`` endpoint is used;
        that creates a new persistent token on every call, so a warning is logged.
        """
        if self._token:
            return
        if not (self._username and self._password):
            raise AuthError("no credentials configured")
        credentials = {"username": self._username, "password": self._password}
        response = self._send(
            "POST", self._url("/api/token/"), json=credentials, authenticated=False
        )
        if response.status_code in (404, 405):
            self._login_legacy(credentials)
            return
        self._raise_for_status(response, "POST /api/token/")
        data = self._json(response, "POST /api/token/")
        if isinstance(data, dict) and data.get("access"):
            self._access = str(data["access"])
            self._refresh = str(data["refresh"]) if data.get("refresh") else None
            return
        self._login_legacy(credentials)

    def _login_legacy(self, credentials: dict[str, str]) -> None:
        logger.warning(
            "TestY: JWT login unavailable, falling back to /api/token/obtain/, which creates a "
            "new persistent API token on every run. Set TESTY_TOKEN to a personal token instead."
        )
        response = self._send(
            "POST", self._url("/api/token/obtain/"), json=credentials, authenticated=False
        )
        self._raise_for_status(response, "POST /api/token/obtain/")
        data = self._json(response, "POST /api/token/obtain/")
        if not (isinstance(data, dict) and data.get("token")):
            raise ApiError("POST /api/token/obtain/: unexpected response shape")
        self._token = str(data["token"])

    def _reauthenticate(self) -> None:
        if self._refresh:
            response = self._send(
                "POST",
                self._url("/api/token/refresh/"),
                json={"refresh": self._refresh},
                authenticated=False,
            )
            if response.status_code == 200:
                data = self._json(response, "POST /api/token/refresh/")
                if isinstance(data, dict) and data.get("access"):
                    self._access = str(data["access"])
                    if data.get("refresh"):
                        self._refresh = str(data["refresh"])
                    return
            logger.debug("refresh token rejected, logging in again")
        self.login()

    # -- API ---------------------------------------------------------------------
    def get_paginated(self, path: str, params: dict[str, Any] | None = None) -> list[Any]:
        """GET all pages. ``links.next`` is followed only within the configured origin."""
        base_origin = _origin(self.base_url)
        url = self._url(path)
        query: dict[str, Any] | None = dict(params or {})
        seen = {url}
        items: list[Any] = []
        for _ in range(MAX_PAGES):
            what = f"GET {urlsplit(url).path}"
            data = self._json(self._request("GET", url, params=query), what)
            if isinstance(data, list):
                return [*items, *data]
            if not isinstance(data, dict):
                raise ApiError(f"{what}: unexpected response shape")
            items.extend(data.get("results") or [])
            links = data.get("links")
            nxt = (links.get("next") if isinstance(links, dict) else None) or data.get("next")
            if not nxt:
                return items
            nxt_url = urljoin(url, str(nxt))
            if _origin(nxt_url) != base_origin:
                raise UnsafeUrlError(
                    f"{what}: refusing to follow pagination link to a different origin "
                    f"({urlsplit(nxt_url).scheme}://{urlsplit(nxt_url).netloc}); the server may be "
                    "misconfigured behind a proxy"
                )
            if nxt_url in seen:
                raise ApiError(f"{what}: pagination loop detected")
            seen.add(nxt_url)
            url, query = nxt_url, None
        raise ApiError(f"GET {path}: more than {MAX_PAGES} pages")

    def get_tests(self, project_id: int, plan_id: int) -> list[dict[str, Any]]:
        rows = self.get_paginated(
            "/api/v2/tests/",
            {"project": project_id, "plan": plan_id, "page_size": PAGE_SIZE},
        )
        return [r for r in rows if isinstance(r, dict)]

    def get_statuses(self, project_id: int) -> list[Any]:
        return self.get_paginated("/api/v2/statuses/", {"project": project_id})

    def post_result(
        self,
        project_id: int,
        test_id: int,
        status_id: int,
        comment: str,
        attributes: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"test": test_id, "status": status_id, "comment": comment}
        if attributes:
            body["attributes"] = attributes
        what = "POST /api/v2/results/"
        response = self._request(
            "POST", self._url("/api/v2/results/"), params={"project": project_id}, json=body
        )
        data = self._json(response, what)
        return data if isinstance(data, dict) else {}
