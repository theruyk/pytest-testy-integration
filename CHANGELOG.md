# Changelog

## 2.0.0

Complete rewrite as an installable package (`src/pytest_testy`, entry point `pytest11`).

### Breaking changes

- Installed as a package (`pip install "git+https://github.com/theruyk/pytest-testy-integration.git"`).
  `requirements.txt` is removed; dependencies live in `pyproject.toml`. Python >= 3.10, pytest >= 7.
- Tests are linked by marker: `@pytest.mark.testy(1156, 1157)`. `@testy.id(...)` still works
  and applies the same marker, so it now also works on classes, methods and parametrized tests.
  Previously ids were keyed by function name (collisions across modules, no parametrize support).
- Results are sent once, at the end of the session, one result per case id. Several tests that share a
  case are aggregated, worst outcome wins (failed > error > skipped > xfail > xpass > passed); the
  comment lists every test. Results are no longer sent immediately after each test.
- Statuses are resolved by name from `/api/v2/statuses/` (fallback to legacy ids 1-6 with a warning).
  Setup/teardown errors map to `Broken` (were lost); xfail -> `Skipped`; xpass -> `Passed`;
  strict xpass -> `Failed`.
- Username/password login uses JWT (`/api/token/`) and falls back to `/api/token/obtain/` only on
  old instances. Prefer `TESTY_TOKEN`; the old code created a new persistent token on every run.
- `.env` is read only when `--testy` is given and `python-dotenv` is installed (extra `dotenv`),
  and it no longer modifies `os.environ`. Real environment variables win over `.env`.
- Errors are no longer fatal or printed: by default the plugin warns and disables itself; use
  `--testy-strict` to fail the session instead.
- Comments are English, truncated (default 4000 chars) and redacted; `execution_time` is not sent.
- Passwords cannot be passed on the command line.

### Added

- Config via CLI, env and ini (`--testy-url`, `--testy-project`, `TESTY_TOKEN`, `TESTY_VERIFY_SSL`,
  `TESTY_TIMEOUT`, `TESTY_STATUS_MAP`, ...), `--testy-dry-run`, `--testy-strict`.
- Timeouts, retry with backoff for idempotent requests, pagination, JWT refresh on 401.
- Pagination links are followed only within the configured scheme/host/port.
- pytest-xdist support: only the controller talks to TestY.
- Terminal summary, `logging` under `pytest_testy`.

### Migration from 1.x

1. `pip install "git+https://github.com/theruyk/pytest-testy-integration.git"`; delete the copied
   `testy_plugin.py` and the `pytest_plugins = ["testy_plugin"]` line (both still work thanks to a
   compatibility module, but are no longer needed).
2. Replace `@testy.id(1)` with `@pytest.mark.testy(1)` when convenient (optional).
3. Create a personal token in TestY and set `TESTY_TOKEN` instead of username/password.
4. If your `.env` was previously loaded into `os.environ` for other purposes, load it yourself.
5. Add `--testy-strict` in CI if a reporting failure must fail the build.
