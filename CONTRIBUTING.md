# Contributing

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
ruff check . && ruff format --check . && mypy src && pytest
```

A plain `pytest` is offline and fast: the live tests are skipped (or deselect them with `-m "not live"`).

## Running live tests

`tests/live/` holds end-to-end tests (marked `live`) that run the plugin against a REAL TestY backend
(no Docker) and assert on what TestY actually stored, read back through its API. Scenarios a real
server cannot produce on demand (5xx/429, timeouts, expiring tokens, a TestY older than 2.2) are
`responses` unit tests in `tests/test_server_behaviour.py`.

Requirements: git, curl, Python 3.11 (for the TestY backend) and PostgreSQL binaries
(macOS: `brew install postgresql@14 python@3.11`; Ubuntu: `postgresql-14`), or an existing
database via `TESTY_LIVE_PG_DSN`.

```bash
scripts/live-testy.sh up                  # clone, install, migrate, seed, start (first run: a few minutes)
eval "$(scripts/live-testy.sh env)"       # TESTY_LIVE_URL / _USERNAME / _PASSWORD
pytest -m live
scripts/live-testy.sh down                # stop the server and the local Postgres
```

`up` is idempotent. State lives in `.testy-live/` (gitignored; override with `TESTY_LIVE_DIR`). The
TestY version is `TESTY_VERSION` (default `release/2.2.1`); the server listens on
`127.0.0.1:8765` and the local Postgres on `55432`. Tests create uniquely named projects, so they can
be rerun on the same database. Without `TESTY_LIVE_URL`, `TESTY_LIVE_USERNAME` and
`TESTY_LIVE_PASSWORD` the live tests are skipped.

### CI

`.github/workflows/live.yml` runs `pytest -m live` on pull requests into `dev` and `main` only (no
schedule, no manual trigger), with a `postgres:14` service container and TestY pinned by
`TESTY_VERSION` at the top of the workflow. Bump it, and the expected commit in
`scripts/live-testy.sh`, when the target TestY is upgraded. Server logs are uploaded as an artifact on
failure. The job does not block merging; to make it a gate, add `Live (real TestY) / live` to the
required status checks in branch protection. `ci.yml` runs `pytest -m "not live"`.
