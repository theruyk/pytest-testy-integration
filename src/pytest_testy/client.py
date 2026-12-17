"""Small TestY REST client built on :mod:`requests`."""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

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


class NetworkError(ApiError):
    """Connection-level failure (refused, DNS, timeout): the server is likely unreachable."""


class Paged(list[Any]):
    """Rows loaded by :meth:`TmsClient.get_paginated`.

    ``error`` is set when a later page failed (the rows loaded so far are kept) and
    ``total`` is the count the server announced, if any.
    """

    error: str | None = None
    total: int | None = None


def build_session(retries: int, backoff: float) -> requests.Session:
    """Session for idempotent requests: retried with backoff on connect errors and 429/5xx."""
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
    return session


def build_post_session() -> requests.Session:
    """Session for non-idempotent requests: urllib3 never retries (not even connect errors)."""
    session = requests.Session()
    adapter = HTTPAdapter(max_retries=Retry(0, read=False, connect=0, redirect=0, status=0))
    session.mount("http://", adapter)
    session.mount("https://", adapter)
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
        self.verify = verify
        self.session = session or build_session(retries, backoff)
        self.post_session = session or build_post_session()
        #: Human-readable warnings (deduplicated) for the terminal summary.
        self.warnings: list[str] = []

    def _warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)
            logger.warning("TestY: %s", message)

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
        raise_on_redirect: bool = True,
    ) -> requests.Response:
        try:
            session = self.post_session if method == "POST" else self.session
            response = session.request(
                method,
                url,
                params=params,
                json=json,
                headers=self._auth_headers() if authenticated else None,
                timeout=self.timeout,
                allow_redirects=False,
                verify=self.verify,
            )
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise NetworkError(
                f"{method} {urlsplit(url).path}: {type(exc).__name__}: {exc}"
            ) from exc
        except requests.RequestException as exc:
            # str(exc) may embed the URL but never request headers/bodies.
            raise ApiError(f"{method} {urlsplit(url).path}: {type(exc).__name__}: {exc}") from exc
        if raise_on_redirect and 300 <= response.status_code < 400:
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
        if response.status_code in (401, 403) and self._access and self._username:
            logger.debug("access token rejected (%s), refreshing", response.status_code)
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

        JWT (``/api/token/``) is tried first. Anything other than a clear success or a
        clear 401 (bad credentials) means the instance does not offer JWT, so the legacy
        ``/api/token/obtain/`` is used; that creates a new persistent token on every call.
        """
        if self._token:
            return
        if not (self._username and self._password):
            raise AuthError("no credentials configured")
        credentials = {"username": self._username, "password": self._password}
        response = self._send(
            "POST",
            self._url("/api/token/"),
            json=credentials,
            authenticated=False,
            raise_on_redirect=False,
        )
        if response.status_code == 401:
            raise AuthError("POST /api/token/: invalid username or password", 401)
        if response.status_code == 200:
            try:
                data = response.json()
            except ValueError:
                data = None
            if isinstance(data, dict) and data.get("access"):
                self._access = str(data["access"])
                self._refresh = str(data["refresh"]) if data.get("refresh") else None
                return
        self._login_legacy(credentials, f"HTTP {response.status_code}")

    def _login_legacy(self, credentials: dict[str, str], reason: str) -> None:
        self._warn(
            f"JWT login unavailable ({reason}); falling back to /api/token/obtain/, which creates "
            "a new persistent API token on every run. Set TESTY_TOKEN to a personal token instead"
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
    def get_paginated(self, path: str, params: dict[str, Any] | None = None) -> Paged:
        """GET all pages of a list endpoint.

        Only the *query string* of ``links.next`` (or a top-level ``next``) is used, and it is
        appended to our own URL: scheme, host and path of the link are ignored. That avoids
        credential leaks/SSRF and survives proxies where DRF builds ``next`` with an internal
        host or scheme. If a page after the first fails, the rows loaded so far are returned
        with ``error`` set.
        """
        first_url = self._url(path)
        url = first_url
        query: dict[str, Any] | None = dict(params or {})
        seen: set[str] = set()
        items = Paged()
        what = f"GET {path}"
        for page_no in range(MAX_PAGES):
            try:
                data = self._json(self._request("GET", url, params=query), what)
                if isinstance(data, list):
                    items.extend(data)
                    return items
                if not isinstance(data, dict):
                    raise ApiError(f"{what}: unexpected response shape")
                rows = data.get("results") or []
                links = data.get("links")
                nxt = (links.get("next") if isinstance(links, dict) else None) or data.get("next")
                next_query = urlsplit(str(nxt)).query if nxt else ""
                if nxt and not next_query:
                    raise ApiError(f"{what}: pagination link without a query string")
            except ApiError as exc:
                if page_no == 0:
                    raise
                items.error = str(exc)
                return items
            items.extend(rows)
            if isinstance(data.get("count"), int):
                items.total = data["count"]
            if not nxt:
                return items
            if next_query in seen:
                items.error = f"{what}: pagination loop detected"
                return items
            seen.add(next_query)
            url, query = f"{first_url}?{next_query}", None
        items.error = f"{what}: more than {MAX_PAGES} pages"
        return items

    def get_tests(self, project_id: int, plan_id: int) -> Paged:
        rows = self.get_paginated(
            "/api/v2/tests/",
            {"project": project_id, "plan": plan_id, "page_size": PAGE_SIZE},
        )
        tests = Paged(r for r in rows if isinstance(r, dict))
        tests.error, tests.total = rows.error, rows.total
        return tests

    def get_statuses(self, project_id: int) -> Paged:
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
        url = self._url("/api/v2/results/")
        params = {"project": project_id}
        try:
            response = self._request("POST", url, params=params, json=body)
        except ApiError as exc:
            if exc.status_code != 400 or not attributes:
                raise
            # Validation error: nothing was created, so a retry without `attributes` is safe.
            self._warn("server rejected result `attributes`; sending without them")
            del body["attributes"]
            response = self._request("POST", url, params=params, json=body)
        data = self._json(response, "POST /api/v2/results/")
        return data if isinstance(data, dict) else {}
