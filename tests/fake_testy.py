"""A small in-memory fake of the TestY API for end-to-end tests and manual runs.

    python -m tests.fake_testy --port 8000 --cases 1156,1157,1158

Then run pytest with ``TESTY_URL=http://127.0.0.1:8000`` (see ``examples/README.md``).
"""

from __future__ import annotations

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

STATUSES = {"Failed": 1, "Passed": 2, "Skipped": 3, "Broken": 4, "Blocked": 5, "Retest": 6}
ID_TO_NAME = {v: k for k, v in STATUSES.items()}


class FakeTesty:
    """Server state plus failure-injection toggles."""

    def __init__(self, cases: list[int] | None = None, page_size: int = 2) -> None:
        self.username, self.password = "user", "pass"
        self.api_token = "personal-token-123456"
        self.cases = cases if cases is not None else [1156, 1157, 1158]
        self.page_size = page_size
        self.results: list[dict[str, Any]] = []
        self.requests: list[tuple[str, str]] = []  # (method, path)
        # toggles
        self.jwt_enabled = True
        self.statuses_enabled = True
        self.status_ids = dict(STATUSES)  # served by /statuses/ (override to test name resolution)
        self.expire_access_after: int | None = None  # 401 after N authenticated calls (JWT)
        self.fail_results_with: int | None = None  # 500 / 429 / ... for POST /results/
        self.delay = 0.0
        self.delay_paths: set[str] | None = None  # limit `delay` to these paths
        self.next_host: str | None = None  # make `links.next` point elsewhere
        self.next_prefix = ""  # path prefix in `links.next` (proxy-style: /prefix/api/v2/...)
        self.expire_status = 401  # status returned for an expired JWT (401 or 403)
        self.fail_page_two = False  # answer 500 for page >= 2 of the tests list
        self.reject_attributes = False  # answer 400 if a result carries `attributes`
        self.plain_next = False  # DRF style top-level `next` instead of `links.next`
        # internals
        self._lock = threading.Lock()
        self._generation = 0
        self._authed_calls = 0
        self.legacy_tokens: list[str] = []

    @property
    def access_token(self) -> str:
        return f"access-{self._generation}"

    def count(self, method: str, path: str) -> int:
        return sum(1 for m, p in self.requests if (m, p) == (method, path))


def _make_handler(state: FakeTesty, base: list[str]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

        def _send(self, status: int, payload: Any = None) -> None:
            body = json.dumps(payload if payload is not None else {}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length) or b"{}") if length else {}
            return data if isinstance(data, dict) else {}

        def _authorized(self) -> bool:
            header = self.headers.get("Authorization", "")
            if header.startswith("Token "):
                key = header[6:]
                return key == state.api_token or key in state.legacy_tokens
            if header == f"Bearer {state.access_token}":
                limit = state.expire_access_after
                return limit is None or state._authed_calls < limit
            return False

        def _new_access(self) -> None:
            with state._lock:
                state._generation += 1
                state._authed_calls = 0

        def _handle(self, method: str) -> None:
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)
            with state._lock:
                state.requests.append((method, path))
            if state.delay and (state.delay_paths is None or path in state.delay_paths):
                time.sleep(state.delay)
            body = self._body() if method == "POST" else {}
            creds_ok = (
                body.get("username") == state.username and body.get("password") == state.password
            )

            if method == "POST" and path == "/api/token/":
                if not state.jwt_enabled:
                    return self._send(404, {"detail": "Not found."})
                if not creds_ok:
                    return self._send(401, {"detail": "No active account"})
                self._new_access()
                return self._send(200, {"access": state.access_token, "refresh": "refresh-1"})
            if method == "POST" and path == "/api/token/refresh/":
                if not state.jwt_enabled or body.get("refresh") != "refresh-1":
                    return self._send(401, {"detail": "Token is invalid"})
                self._new_access()
                return self._send(200, {"access": state.access_token})
            if method == "POST" and path == "/api/token/obtain/":
                if not creds_ok:
                    return self._send(400, {"detail": "bad credentials"})
                token = f"legacy-token-{len(state.legacy_tokens) + 1}-abcdef"
                state.legacy_tokens.append(token)
                return self._send(200, {"token": token})

            if not self._authorized():
                return self._send(
                    state.expire_status, {"detail": "Authentication credentials invalid."}
                )
            with state._lock:
                state._authed_calls += 1

            if method == "GET" and path == "/api/v2/statuses/":
                if not state.statuses_enabled:
                    return self._send(404, {"detail": "Not found."})
                rows = [{"id": i, "name": n, "type": 0} for n, i in state.status_ids.items()]
                return self._send(200, rows)
            if method == "GET" and path == "/api/v2/tests/":
                if "project" not in query:
                    return self._send(400, {"project": ["required"]})
                page = int(query.get("page", ["1"])[0])
                if state.fail_page_two and page >= 2:
                    return self._send(500, {"detail": "boom"})
                size = min(int(query.get("page_size", [str(state.page_size)])[0]), state.page_size)
                chunk = state.cases[(page - 1) * size : page * size]
                has_next = page * size < len(state.cases)
                host = state.next_host or base[0]
                nxt = (
                    f"{host}{state.next_prefix}/api/v2/tests/?project={query['project'][0]}&page={page + 1}"
                    f"&plan={query.get('plan', [''])[0]}&page_size={size}"
                )
                payload: dict[str, Any] = {"count": len(state.cases)}
                if state.plain_next:
                    payload["next"] = nxt if has_next else None
                else:
                    payload["links"] = {"next": nxt if has_next else None, "previous": None}
                payload["results"] = [
                    {"id": 5000 + c, "case": c, "name": f"case {c}"} for c in chunk
                ]
                return self._send(200, payload)
            if method == "POST" and path == "/api/v2/results/":
                if state.fail_results_with:
                    return self._send(state.fail_results_with, {"detail": "injected failure"})
                if state.reject_attributes and "attributes" in body:
                    return self._send(400, {"attributes": ["not allowed here"]})
                if not isinstance(body.get("test"), int) or not isinstance(body.get("status"), int):
                    return self._send(400, {"detail": "test and status are required"})
                record = dict(body, project=query.get("project", [None])[0])
                record["status_text"] = ID_TO_NAME.get(body["status"], "?")
                with state._lock:
                    state.results.append(record)
                return self._send(
                    201, {"id": len(state.results), "status_text": record["status_text"]}
                )
            return self._send(404, {"detail": "Not found."})

        def do_GET(self) -> None:
            self._handle("GET")

        def do_POST(self) -> None:
            self._handle("POST")

    return Handler


class FakeServer:
    def __init__(self, state: FakeTesty | None = None, port: int = 0) -> None:
        self.state = state or FakeTesty()
        self._base = [""]
        handler = _make_handler(self.state, self._base)
        self._httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
        self._base[0] = self.url
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host!s}:{port}"

    def start(self) -> FakeServer:
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--cases", default="1156,1157,1158", help="comma separated case ids")
    parser.add_argument("--no-jwt", action="store_true", help="answer 404 on /api/token/")
    parser.add_argument(
        "--no-statuses", action="store_true", help="answer 404 on /api/v2/statuses/"
    )
    args = parser.parse_args()
    state = FakeTesty([int(c) for c in args.cases.split(",") if c])
    state.jwt_enabled = not args.no_jwt
    state.statuses_enabled = not args.no_statuses
    if args.proxy_next:
        state.next_host, state.next_prefix = "http://internal.invalid:9", "/prefix"
    server = FakeServer(state, args.port)
    print(f"fake TestY on {server.url}  (token={state.api_token}, user=user, password=pass)")
    print("plan (case -> test id):", {c: 5000 + c for c in state.cases})
    seen = 0
    server.start()
    try:
        while True:
            time.sleep(0.3)
            while seen < len(state.results):
                print("RESULT", json.dumps(state.results[seen], ensure_ascii=False), flush=True)
                seen += 1
    except KeyboardInterrupt:
        server.stop()


if __name__ == "__main__":
    main()
