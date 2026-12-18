# Changelog

## 2.1.0 — 2026-12-18

Verified live against TestY 2.2.1 (commit b7dd0ee); 70 end-to-end tests run against a real TestY on pull requests into dev and main.

New opt-in features (defaults unchanged, except CI metadata, which is on by default):

- `--testy-attach=none|failed|all`, `testy_attach` fixture and `testy.attach()`: failure report and user files
  as TestY attachments (`--testy-attach-max-mb`).
- `--testy-only-plan`, `--testy-rerun-failed`, `--testy-failed-statuses`: deselect by plan / last status
  (xdist: the controller passes the allowed cases to workers).
- CI metadata in result attributes (GitHub Actions, GitLab CI, Jenkins, TeamCity, generic); `--testy-no-ci-meta`,
  `--testy-attr key=value` / `TESTY_ATTRS`.
- `--testy-report-mode=live|session`.
- Test runs (TestY 2.2+): `--testy-run-name` (template) and `--testy-run-id`; plan tests are added to the run.
- `testy.step()` and `--testy-steps` (`steps_results`).
- `--testy-send-duration` / `--testy-duration-unit` (TestY defines no unit; seconds by default), `--testy-include-child-plans`,
  `--testy-allure-url`.
- Fixes from the re-review (N1-N11): reruns (pytest-rerunfailures) no longer lose a case that shares tests;
  runtime-added markers are aggregated (a late test re-reports the case); an early-stopped xdist run sends
  no green verdicts; a hung server costs ~2 timeouts and is no longer reported as "legacy status ids";
  secrets are redacted in notes/logs/error bodies; a transient 5xx/429 on `/api/token/` no longer creates a
  persistent token; pagination keeps loaded rows, re-applies our filters, detects ignored `page` and
  de-duplicates; `-p testy_plugin` with a 1.x copy gives a clear error; `.env` search is bounded by the VCS
  root and `TESTY_URL` from `.env` ranks below ini; rejected `attributes` are not resent; no empty `TestY`
  summary and no login under xdist when nothing is linked; one read timeout no longer trips the breaker.
- On HTTP 400 `post_result` drops only the optional fields the error body names; a missing required
  attribute is reported once ("pass them via --testy-attr") and not retried.
- Review 3 / live TestY 2.2.1: one error classifier (`errors.py`; a 403 on an optional endpoint disables just
  that feature), attachment upload failures never trip the breaker, the controller owns and removes the temp dir,
  non-finite numbers are config errors, `--testy-run-id` checks existence/project, `--collect-only` creates no
  run, `.env` search is bounded as documented, explicit attachments upload whatever the outcome, any UTF-8
  attachment is redacted, and `plugin.py` is split (`planload.py`, `sender.py`, `errors.py`).

Development:

- End-to-end tests run against a real TestY (`pytest -m live`, `scripts/live-testy.sh`,
  `.github/workflows/live.yml`); scenarios a real server cannot produce (5xx/429, timeouts, expiring tokens,
  proxy-style pagination, a TestY older than 2.2) are `responses` unit tests.

## 2.0.0

_Not released separately: shipped as part of 2.1.0, the first release after 1.x._

Complete rewrite as an installable package (`src/pytest_testy`, entry point `pytest11`).

### Breaking changes

- Installed as a package (`pip install "git+https://github.com/theruyk/pytest-testy-integration.git"`).
  `requirements.txt` is removed; dependencies live in `pyproject.toml`. Python >= 3.10, pytest >= 7.
- Tests are linked by marker: `@pytest.mark.testy(1156, 1157)`. `@testy.id(...)` still works
  and applies the same marker, so it now also works on classes, methods and parametrized tests.
  Previously ids were keyed by function name (collisions across modules, no parametrize support).
- One result per case id. Each case is sent as soon as all its linked tests have finished (non-xdist runs);
  with xdist, and for anything left over, at the end of the session. Several tests that share a
  case are aggregated, worst outcome wins (failed > error > skipped > xfail > xpass > passed); the
  comment lists every test. 
- Statuses are resolved by name from `/api/v2/statuses/` (fallback to legacy ids 1-6 with a warning).
  Setup/teardown errors map to `Broken` (were lost); xfail -> `Skipped`; xpass -> `Passed`;
  strict xpass -> `Failed`.
- Username/password login uses JWT (`/api/token/`) and falls back to `/api/token/obtain/` only on
  old instances. Prefer `TESTY_TOKEN`; the old code created a new persistent token on every run.
- `.env` is searched upward from rootdir, the test paths and the cwd (like `find_dotenv`) and read only
  with `--testy`. `python-dotenv` is a regular dependency. `os.environ` is no longer modified; real
  environment variables win over `.env`.
- 1.x only printed errors. Now they are collected in the terminal summary; by default the plugin disables
  itself and the exit code stays the tests' own, and `--testy-strict` fails the session instead.
- Comments are English, truncated (default 4000 chars) and redacted; `execution_time` is not sent.
- Passwords cannot be passed on the command line.

### Added

- Config via CLI, env and ini (`--testy-url`, `--testy-project`, `TESTY_TOKEN`, `TESTY_VERIFY_SSL`,
  `TESTY_TIMEOUT`, `TESTY_STATUS_MAP`, ...), `--testy-dry-run`, `--testy-strict`.
- Timeouts, retry with backoff for idempotent requests, pagination, JWT refresh on 401.
- Pagination uses only the query string of `links.next`/`next` and appends it to your `TESTY_URL`, so
  proxies that emit internal hosts, `http://` or a different path prefix cannot break or redirect requests.
  If a later page fails, the rows already loaded are used (with a warning).
- Missing/localised default status names fall back to the legacy id of that status when the project has it;
  only names you configure explicitly must exist.
- Result POSTs are never retried by urllib3 (not even on connection errors); after the first connection
  failure the remaining sends are skipped and counted in the summary.
- No authentication or fetching for `--collect-only`, `--fixtures`, `--setup-plan`, `--setup-only` or when no
  collected test is linked to TestY.
- If a case's linked tests did not all run (`-x`, Ctrl-C) it is not reported as passed: failures are sent
  with a note, other outcomes are listed in the summary only.
- Warnings and failure reasons are shown in the terminal summary (no `log_cli` needed).
- pytest-xdist support: only the controller talks to TestY.
- Terminal summary, `logging` under `pytest_testy`.

### Migration from 1.x

1. `pip install "git+https://github.com/theruyk/pytest-testy-integration.git"` and **delete the copied
   `testy_plugin.py`** (mandatory). Keeping it next to `pytest_plugins = ["testy_plugin"]` fails with
   "option names already added" (reported as a clear usage error); keeping it with only
   `from testy_plugin import testy` silently ignores your ids (a warning is shown). The installed package
   ships a compatible `testy_plugin` module, so `from testy_plugin import testy` and
   `pytest_plugins = ["testy_plugin"]` keep working once the old file is gone.
2. Replace `@testy.id(1)` with `@pytest.mark.testy(1)` when convenient (optional).
3. Create a personal token in TestY and set `TESTY_TOKEN` instead of username/password.
4. If your `.env` was previously loaded into `os.environ` for other purposes, load it yourself.
   Credentials from a username/password `.env` keep working (JWT first, legacy `/api/token/obtain/` as fallback).
5. Add `--testy-strict` in CI if a reporting failure must fail the build.
