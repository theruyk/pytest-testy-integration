"""Small TestY REST client built on :mod:`requests`."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Any
from urllib.parse import parse_qs, urlsplit

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from pytest_testy.errors import is_auth_status
from pytest_testy.redact import Redactor

logger = logging.getLogger("pytest_testy")

#: Result fields the server may refuse without losing the result itself.
OPTIONAL_FIELDS = ("attributes", "steps_results", "execution_time", "attachments")
#: Refusing these means "this server does not take them"; the others fail per result.
PERSISTENT_FIELDS = frozenset({"attributes", "execution_time"})
_REQUIRED_ATTRS = re.compile(r"missing following required attributes\D*(\[[^\]]*\])", re.I)
MAX_PAGES = 1000
PAGE_SIZE = 1000
#: Plan ids per ``/tests/?plan=`` request (keeps the URL short).
PLAN_CHUNK = 50
#: Only idempotent methods are retried on 429/5xx. POSTing results is never retried blindly.
RETRY_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
RETRY_STATUSES = (429, 500, 502, 503, 504)


class ApiError(Exception):
    def __init__(
        self, message: str, status_code: int | None = None, body: str = "", path: str = ""
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        #: Raw (unredacted, truncated) response body: for classification only, never displayed.
        self.body = body
        self.path = path


class AuthError(ApiError):
    """Credentials were rejected (HTTP 401/403)."""


class RequiredAttributesError(ApiError):
    """The project has required result attributes that were not supplied."""


class NetworkError(ApiError):
    """Connection-level failure (refused, DNS, timeout): the server is likely unreachable."""


class ReadTimeout(NetworkError):
    """The server accepted the connection but did not answer in time (it may have processed it)."""


class Paged(list[Any]):
    """Rows loaded by :meth:`TmsClient.get_paginated`.

    ``error`` is set when a later page failed (the rows loaded so far are kept) and
    ``total`` is the count the server announced, if any.
    """

    error: str | None = None
    total: int | None = None


def required_attributes(body: str) -> list[str] | None:
    """Names from TestY's "Missing following required attributes: [...]" error, else ``None``."""
    found = _REQUIRED_ATTRS.search(body)
    if found:
        return re.findall(r"['\"]([^'\"]+)['\"]", found.group(1))
    if "required attributes" in body.lower():
        return []
    return None


def rejected_fields(body: str) -> list[str]:
    """Optional result fields a 400 body complains about (DRF ``{field: [msgs]}`` or free text)."""
    try:
        data = json.loads(body)
    except ValueError:
        data = None
    if isinstance(data, dict):
        named = [f for f in OPTIONAL_FIELDS if f in data]
        if named:
            return named
        text = " ".join(str(v) for v in data.values())
    else:
        text = body
    return [f for f in OPTIONAL_FIELDS if re.search(rf"\b{f}\b", text)]


def _canonical(query: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """Order- and duplicate-insensitive form of a query, to spot repeated pages."""
    pairs: set[tuple[str, str]] = set()
    for key, value in query.items():
        for item in value if isinstance(value, list) else [value]:
            pairs.add((str(key), str(item)))
    return tuple(sorted(pairs))


def build_session(retries: int, backoff: float) -> requests.Session:
    """Session for idempotent requests: retried with backoff on connect errors and 429/5xx."""
    session = requests.Session()
    retry = Retry(
        total=retries,
        # A hung server must not cost many timeouts: one retry per failure kind at most.
        connect=min(retries, 1),
        read=min(retries, 1),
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
        retries: int = 2,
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
        #: Optional result fields the server rejected (400) and accepted without: not resent.
        self._dropped_fields: set[str] = set()

    def _warn(self, message: str) -> None:
        if message not in self.warnings:
            self.warnings.append(message)
            logger.warning("TestY: %s", Redactor(self.secrets).redact(message))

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
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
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
                data=data,
                files=files,
                headers=self._auth_headers() if authenticated else None,
                timeout=self.timeout,
                allow_redirects=False,
                verify=self.verify,
            )
        except requests.ReadTimeout as exc:
            raise ReadTimeout(
                f"{method} {urlsplit(url).path}: {type(exc).__name__}: {exc}"
            ) from exc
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

    def _raise_for_status(self, response: requests.Response, what: str) -> None:
        code = response.status_code
        if code < 400:
            return
        raw = response.text[:2000]
        body = Redactor(self.secrets).redact(raw[:200].replace("\n", " "))
        message = f"{what}: HTTP {code} {body}".rstrip()
        path = urlsplit(response.url or "").path
        if is_auth_status(code, path):
            raise AuthError(message, code, raw, path)
        raise ApiError(message, code, raw, path)

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
    ) -> requests.Response:
        what = f"{method} {urlsplit(url).path}"
        response = self._send(method, url, params=params, json=json, data=data, files=files)
        if response.status_code in (401, 403) and self._access and self._username:
            logger.debug("access token rejected (%s), refreshing", response.status_code)
            self._reauthenticate()
            response = self._send(method, url, params=params, json=json, data=data, files=files)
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
        if response.status_code == 429 or response.status_code >= 500:
            # A transient server problem is not "no JWT here": do not mint a persistent token.
            raise NetworkError(
                f"POST /api/token/: HTTP {response.status_code} (server problem, try again later)",
                response.status_code,
            )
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
        base_params = dict(params or {})
        query: dict[str, Any] = dict(base_params)
        seen: set[tuple[tuple[str, str], ...]] = {_canonical(query)}
        items = Paged()
        what = f"GET {path}"
        for page_no in range(MAX_PAGES):
            try:
                data = self._json(self._request("GET", first_url, params=query), what)
            except ApiError as exc:
                if page_no == 0:
                    raise
                items.error = str(exc)
                return items
            if isinstance(data, list):
                items.extend(data)
                return items
            if not isinstance(data, dict):
                error = ApiError(f"{what}: unexpected response shape")
                if page_no == 0:
                    raise error
                items.error = str(error)
                return items
            items.extend(data.get("results") or [])  # keep what was loaded, whatever follows
            if isinstance(data.get("count"), int):
                items.total = data["count"]
            links = data.get("links")
            nxt = (links.get("next") if isinstance(links, dict) else None) or data.get("next")
            if not nxt:
                return items
            next_query = urlsplit(str(nxt)).query
            if not next_query:
                items.error = f"{what}: pagination link without a query string"
                return items
            # Our own filters win over whatever the (possibly proxied) link carries.
            query = parse_qs(next_query)
            query.update({k: v for k, v in base_params.items() if k != "page"})
            key = _canonical(query)
            if key in seen:
                items.error = f"{what}: pagination loop detected"
                return items
            seen.add(key)
        items.error = f"{what}: more than {MAX_PAGES} pages"
        return items

    def get_tests(
        self,
        project_id: int,
        plan_ids: int | Sequence[int],
        last_status: str | None = None,
    ) -> Paged:
        """Tests of one plan, or of several plans (``plan=1,2,3``, chunked when long).

        ``last_status`` is the server-side filter (comma separated status ids, ``null`` for
        never-run tests).
        """
        ids = [plan_ids] if isinstance(plan_ids, int) else list(plan_ids)
        chunks = [ids[i : i + PLAN_CHUNK] for i in range(0, len(ids), PLAN_CHUNK)] or [[]]
        tests = Paged()
        seen_ids: set[Any] = set()
        for chunk in chunks:
            params: dict[str, Any] = {
                "project": project_id,
                "plan": ",".join(str(p) for p in chunk),
                "page_size": PAGE_SIZE,
            }
            if last_status:
                params["last_status"] = last_status
            rows = self.get_paginated("/api/v2/tests/", params)
            for row in rows:
                if not isinstance(row, dict):
                    continue
                key = row.get("id")
                if key is not None:
                    if key in seen_ids:
                        continue
                    seen_ids.add(key)
                tests.append(row)
            if rows.error and not tests.error:
                tests.error = rows.error
            if rows.total is not None:
                tests.total = (tests.total or 0) + rows.total
        return tests

    def get_child_plans(self, project_id: int, parent_id: int) -> Paged:
        """Direct children of a plan (``GET /testplans/?parent=``)."""
        rows = self.get_paginated(
            "/api/v2/testplans/",
            {"project": project_id, "parent": parent_id, "page_size": PAGE_SIZE},
        )
        plans = Paged(r for r in rows if isinstance(r, dict))
        plans.error, plans.total = rows.error, rows.total
        return plans

    def get_statuses(self, project_id: int) -> Paged:
        return self.get_paginated("/api/v2/statuses/", {"project": project_id})

    def get_case(self, case_id: int) -> dict[str, Any]:
        data = self._json(
            self._request("GET", self._url(f"/api/v2/cases/{case_id}/")), f"GET cases/{case_id}"
        )
        if not isinstance(data, dict):
            raise ApiError(f"GET cases/{case_id}: unexpected response shape")
        return data

    def list_testruns(self, project_id: int) -> Paged:
        rows = self.get_paginated(
            "/api/v2/testrun/", {"project": project_id, "page_size": PAGE_SIZE}
        )
        runs = Paged(r for r in rows if isinstance(r, dict))
        runs.error, runs.total = rows.error, rows.total
        return runs

    def list_testruns_page(self, project_id: int) -> None:
        """One cheap request: does ``/testrun/`` exist at all? (raises ``ApiError`` if not)"""
        self._request(
            "GET", self._url("/api/v2/testrun/"), params={"project": project_id, "page_size": 1}
        )

    def get_testrun(self, run_id: int) -> dict[str, Any]:
        data = self._json(
            self._request("GET", self._url(f"/api/v2/testrun/{run_id}/")), f"GET testrun/{run_id}"
        )
        if not isinstance(data, dict):
            raise ApiError(f"GET testrun/{run_id}: unexpected response shape")
        return data

    def create_testrun(self, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /testrun/``; with ``add_to_existing_run`` it extends a run of that name."""
        response = self._request("POST", self._url("/api/v2/testrun/"), json=body)
        data = self._json(response, "POST /api/v2/testrun/")
        return data if isinstance(data, dict) else {}

    def upload_attachment(
        self, project_id: int, filename: str, content: bytes, mime: str
    ) -> list[int]:
        """Upload one file; returns the attachment ids. The MIME type is mandatory for TestY."""
        response = self._request(
            "POST",
            self._url("/api/v2/attachments/"),
            data={"project": str(project_id)},
            files={"file": (filename, content, mime)},
        )
        data = self._json(response, "POST /api/v2/attachments/")
        rows = data if isinstance(data, list) else [data]
        ids = [int(r["id"]) for r in rows if isinstance(r, dict) and isinstance(r.get("id"), int)]
        if not ids:
            raise ApiError("POST /api/v2/attachments/: response has no attachment id")
        return ids

    def post_result(
        self,
        project_id: int,
        test_id: int,
        status_id: int,
        comment: str,
        attributes: dict[str, Any] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a result. ``extra`` holds optional fields (attachments, steps_results, ...).

        On HTTP 400 nothing was created, so the request may be retried without the *optional*
        fields the error body names. A missing *required* attribute is not retried:
        :class:`RequiredAttributesError` explains how to supply it. Dropping ``attributes`` or
        ``execution_time`` is remembered (the server does not take them); dropping
        ``steps_results``/``attachments`` is per result and never remembered.
        """
        body: dict[str, Any] = {"test": test_id, "status": status_id, "comment": comment}
        body.update(extra or {})
        if attributes:
            body["attributes"] = attributes
        for name in self._dropped_fields:  # the server already refused these this session
            body.pop(name, None)
        url = self._url("/api/v2/results/")
        params = {"project": project_id}
        dropped_now: list[str] = []
        for _ in range(len(OPTIONAL_FIELDS) + 1):
            try:
                response = self._request("POST", url, params=params, json=body)
            except ApiError as exc:
                if exc.status_code != 400:
                    raise
                missing = required_attributes(exc.body)
                if missing is not None:
                    names = ", ".join(missing) or "(see server message)"
                    raise RequiredAttributesError(
                        f"project requires result attributes {names}; "
                        "pass them via --testy-attr key=value",
                        400,
                        exc.body,
                        exc.path,
                    ) from None
                named = [f for f in rejected_fields(exc.body) if f in body]
                if not named:
                    raise
                self._warn(f"server rejected result field(s) {', '.join(named)}; sent without them")
                for name in named:
                    del body[name]
                    dropped_now.append(name)
                continue
            self._dropped_fields.update(f for f in dropped_now if f in PERSISTENT_FIELDS)
            break
        else:  # pragma: no cover - the loop only repeats while fields are dropped
            raise ApiError("POST /api/v2/results/: too many rejected fields", 400)
        data = self._json(response, "POST /api/v2/results/")
        return data if isinstance(data, dict) else {}
