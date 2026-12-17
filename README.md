# pytest-testy-integration

*[Русская версия ниже](#русская-версия)*

A pytest plugin that sends your test results to the [TestY](https://gitlab-pub.yadro.com/testy/testy) test management system (TMS).
You mark a pytest test with the id of a TestY test case. After the run, the plugin writes one result per case
(status, comment, optional steps and files) into a TestY test plan.
If TestY or the network has a problem, your tests still run and their exit code does not change (unless you ask for `--testy-strict`).

Contents: [Installation](#installation) · [Configuration](#configuration) · [Linking tests to cases](#linking-tests-to-testy-cases) · [Running](#running) · [Turning things off](#turning-things-off-when-something-doesnt-work) · [Compatibility](#compatibility-and-verification) · [Migration from 1.x](#migration-from-1x) · [Reference](#reference) · [Links](#links)

## Installation

Install the latest version from GitHub:

```bash
pip install "git+https://github.com/theruyk/pytest-testy-integration.git"
```

Install a specific tag or branch:

```bash
pip install "git+https://github.com/theruyk/pytest-testy-integration.git@v2.1.0"
pip install "git+https://github.com/theruyk/pytest-testy-integration.git@dev"
```

Add it to `requirements.txt` (pin a tag so builds are repeatable):

```text
pytest-testy-integration @ git+https://github.com/theruyk/pytest-testy-integration.git@v2.1.0
```

Add it to the dependencies in `pyproject.toml`:

```toml
[project]
dependencies = [
    "pytest-testy-integration @ git+https://github.com/theruyk/pytest-testy-integration.git@v2.1.0",
]
```

If your project is built with hatchling, it also needs `[tool.hatch.metadata]` with `allow-direct-references = true`
to accept a dependency that points to a git URL.

Check that pytest sees the plugin:

```bash
pytest --help | grep testy
```

You should see a list of `--testy-...` options. If the list is empty, the plugin is not installed in the Python
environment that runs pytest.

Requirements (from `pyproject.toml`): Python 3.10 or newer (tested classifiers: 3.10 to 3.13), pytest 7 or newer.
The package installs `requests` (2.31+) and `python-dotenv` (1.0+) by itself. The plugin loads automatically
(entry point `pytest11`). It does nothing until you pass `--testy`.

## Configuration

The plugin needs four things: the TestY address, the project id, the test plan id and credentials.

### Create a `.env` file

Put a `.env` file in your project root. Do not commit it to git.

Recommended: a personal API token.

```dotenv
TESTY_URL=https://testy.example.com
TESTY_PROJECT_ID=1
TESTY_TOKEN=your_personal_token
```

Alternative: user name and password (the plugin logs in for you).

```dotenv
TESTY_URL=https://testy.example.com
TESTY_PROJECT_ID=1
TESTY_USERNAME=your_username
TESTY_PASSWORD=your_password
```

If `TESTY_TOKEN` is set, the username and password are ignored and no login request is sent.
The plan id is given on the command line: `--testy-plan=105` (or `TESTY_PLAN_ID=105` in `.env`).
A copy of this file with all options is in [`.env.example`](.env.example).

### Where to get a personal token

Log in to TestY in the browser, open your profile or user settings, and look for the section about API tokens
(personal tokens). Create a token there and copy it. The exact menu names depend on the TestY version.
The project id and the plan id are the numbers you see in the TestY address bar when you open the project and the plan.

### Which setting wins

You can set most options in several places. Order, from strongest to weakest:

1. Command line (`--testy-...`).
2. Real environment variables (`export TESTY_...`, CI variables).
3. The `.env` file.
4. `pytest.ini` / `pyproject.toml` (ini keys such as `testy_plan`).

Special rule for `TESTY_URL`: the address decides where your token is sent, so a `.env` file must not be able to
change it behind your back. For the URL the order is: command line, real environment, ini, and only then `.env`.
A `TESTY_URL` found only in `.env` is used when nothing else sets the URL.

Where the `.env` file is searched: the plugin starts from the pytest rootdir, then from the directories of the test
paths you gave, then from the current directory. From each start it walks up the folders and stops at the first
project root (a folder with `.git` or `.hg`). It never goes into your home folder or above it. If there is no `.git`
or `.hg` folder, only the start folder itself is checked. The first `.env` found is used. The file is read only when
you pass `--testy`, and real environment variables always win over it (the plugin does not change `os.environ`).

### Never put the password on the command line

There is no command line option for the password, on purpose: command line arguments end up in shell history and in `ps`.
Keep `TESTY_TOKEN`, `TESTY_USERNAME` and `TESTY_PASSWORD` in `.env`, in your CI secret store or in exported variables.
The plugin hides known secrets in comments, notes and logs, but do not print secrets from your tests.

## Linking tests to TestY cases

Use the id of the TestY *test case* (not the id of a test inside a plan). The case must be part of the plan you report to.

```python
import pytest


@pytest.mark.testy(1156)
def test_login():
    ...


@pytest.mark.testy(1157, 1158)  # one test, two cases: both get the result
def test_both():
    ...
```

The older style still works and does the same thing:

```python
from pytest_testy import testy


@testy.id(1156)
def test_login():
    ...
```

Tests with no marker are ignored by the plugin.

### Classes and parametrized tests

A marker on a class applies to every test in it. A marker on a parametrized test applies to every parameter set.

```python
@pytest.mark.testy(2001)
class TestCheckout:
    def test_card(self): ...
    def test_cash(self): ...


@pytest.mark.testy(2002)
@pytest.mark.parametrize("n", [1, 2, 3])
def test_amounts(n): ...
```

### One case, several tests (the worst result wins)

TestY keeps one result per case, so the plugin combines all tests that point to the same case.
The worst outcome wins, in this order: `failed`, `error`, `skipped`, `xfailed`, `xpassed`, `passed`.
Example: 3 parametrized tests pass and 1 fails, so the case gets Failed. The comment lists every test with its outcome.
Setup, call and teardown of one test are combined the same way. For tests rerun with `pytest-rerunfailures`, only the
final attempt counts. If some linked tests never ran (you pressed Ctrl-C or used `-x`), a case is not reported as
passed: failures are still sent with a note, other outcomes are only listed in the summary.

### Steps

```python
from pytest_testy import testy


@pytest.mark.testy(1156)
def test_login():
    with testy.step("Open the login page"):
        ...
    with testy.step("Enter the password"):
        ...
```

Each step records passed or failed (and the error text). The steps are listed in the result comment.
Add `--testy-steps` to also send them as step results. The plugin then loads the case from TestY and matches
your steps to the case steps by name (not case sensitive, spaces trimmed) or by position:
`testy.step(2)` or `testy.step("Open the login page", index=2)` (positions start at 1). A step that does not match
produces a note in the summary. Steps that never ran are not sent. Exceptions inside a step are not swallowed.

### Attachments

Attachments are off by default. Turn them on with `--testy-attach=failed` (only failed or broken cases)
or `--testy-attach=all`. Then:

- the plugin uploads a text file with the failure report (traceback plus captured output), and
- files you add yourself are uploaded too.

```python
from pytest_testy import testy


@pytest.mark.testy(1156)
def test_export(testy_attach):               # the fixture ...
    testy_attach("report.html")               # ... a path
    testy.attach(b"hello", name="note.txt")   # or testy.attach(path_or_bytes, name=None, mime=None)
```

Files you attach yourself are uploaded for every outcome whenever the mode is not `none`.
If the mode is `none`, `testy.attach` does nothing (no error). Files larger than `--testy-attach-max-mb`
(default 20) are skipped with a note. Text files are scanned for known secrets before upload.

### Screenshot on failure (conftest.py)

Both recipes need `--testy-attach=failed` and a fixture called `driver`. If your fixture has another name, change `"driver"`.

Selenium:

```python
# conftest.py
import pytest
from pytest_testy import testy


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    driver = item.funcargs.get("driver")
    if report.when == "call" and report.failed and driver:
        testy.attach(driver.get_screenshot_as_png(), name="screenshot.png", mime="image/png")
        testy.attach(driver.page_source.encode("utf-8"), name="page.html", mime="text/html")
```

Appium:

```python
# conftest.py
import pytest
from pytest_testy import testy


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    driver = item.funcargs.get("driver")
    if report.when == "call" and report.failed and driver:
        testy.attach(driver.get_screenshot_as_png(), name="screenshot.png", mime="image/png")
        testy.attach(driver.page_source.encode("utf-8"), name="screen.xml", mime="text/xml")
```

Run with: `pytest --testy --testy-plan=105 --testy-attach=failed`.

## Running

Each command below assumes that `.env` (or exported variables) holds the URL, project id and credentials.

| What you want | Command |
|---|---|
| Basic run: report to plan 105 | `pytest --testy --testy-plan=105` |
| CI run into a named test run (TestY 2.2+; created if missing) | `pytest --testy --testy-plan=105 --testy-run-name "Nightly {date} #{build}"` |
| Parallel run with xdist (one result per case; only the main process talks to TestY) | `pytest -n 4 --testy --testy-plan=105` |
| Run only tests whose cases are in the plan (others are deselected) | `pytest --testy --testy-plan=105 --testy-only-plan` |
| Rerun only cases whose last status in the plan is Failed or Broken | `pytest --testy --testy-plan=105 --testy-rerun-failed` |
| Dry run: show what would be sent, no network, no credentials needed | `pytest --testy --testy-dry-run` |
| Strict: fail the run on configuration, auth or sending problems (good for CI) | `pytest --testy --testy-plan=105 --testy-strict` |
| Upload failure reports and your files | `pytest --testy --testy-plan=105 --testy-attach=failed` |
| Include tests of the plan's child plans | `pytest --testy --testy-plan=105 --testy-include-child-plans` |
| Send step results | `pytest --testy --testy-plan=105 --testy-steps` |
| Send test duration | `pytest --testy --testy-plan=105 --testy-send-duration` |

Notes:

- Run names can use `{plan}`, `{date}`, `{build}`, `{build_url}`, `{job}`, `{commit}`, `{branch}`, `{environment}`
  and `{provider}`. The plan's tests are added to the run. Use `--testy-run-id N` for an existing run instead.
  You cannot use `--testy-run-name` and `--testy-run-id` together.
- Duration: the sum of the test times is sent as a whole number (at least 1), in seconds by default.
  `--testy-duration-unit=ms` sends milliseconds. TestY itself defines no unit for `execution_time`.
- `--testy-rerun-failed` uses the plan-wide last status of each test (not of one run). The statuses counted as failed
  are the ones your Failed and Broken outcomes map to (default `Failed,Broken`); change them with `--testy-failed-statuses`.
  If nothing matches, pytest exits with code 5 ("no tests collected") and the TestY summary says so.
- `--testy-report-mode=session` sends everything at the end instead of after each case.
- In the default (live) mode each case is sent as soon as all its tests finish, so a killed CI job keeps what was already reported.
  With xdist, results are sent at the end.
- The modes `--collect-only`, `--fixtures`, `--setup-plan` and `--setup-only` never talk to TestY.
  If no collected test has a `testy` marker, the plugin does not log in at all.

### How a pytest outcome becomes a TestY status

The plugin finds statuses by name in your project (not case sensitive). You can rename the target with
`--testy-status KEY=NAME` (repeatable), `TESTY_STATUS_MAP=error=Blocked,xfailed=Retest` or the ini key `testy_status_map`.

| pytest outcome | Key | Default TestY status |
|---|---|---|
| passed | `passed` | Passed |
| failed in the test body (also an xpass in strict mode) | `failed` | Failed |
| error in setup or teardown | `error` | Broken |
| skipped | `skipped` | Skipped |
| expected failure (xfail) | `xfailed` | Skipped |
| unexpected pass (xpass, not strict) | `xpassed` | Passed |

If a default status name does not exist (renamed or translated TestY), the plugin tries the old id of that status
(Failed=1, Passed=2, Skipped=3, Broken=4, Blocked=5, Retest=6) when the project has a status with that id.
A name that you set yourself must exist, otherwise reporting is disabled with a message.

## Turning things off when something doesn't work

The plugin is built to stay out of your way. Pick the smallest switch that helps.

### Turn the plugin off completely

- Run pytest without `--testy`. The plugin then does nothing at all (the `@pytest.mark.testy` markers stay harmless).
- Or block it from loading: `pytest -p no:testy`. Then the `--testy-...` options do not exist, so do not pass them.
  Also note that the `testy_attach` fixture and the marker registration disappear: tests that use `testy_attach`
  will error, and `--strict-markers` will complain about the unknown `testy` marker.
  If you use `-p no:testy` in CI, register the marker yourself in `pytest.ini`: `markers = testy(*case_ids): TestY case ids`.

### Turn one feature off

Every extra is optional. To disable one, leave out its option, or set it to its default:

| Feature | How to turn it off |
|---|---|
| CI metadata in result attributes (on by default) | `--testy-no-ci-meta` or `TESTY_CI_META=false` |
| Your own attributes | do not pass `--testy-attr` / `TESTY_ATTRS` |
| Attachments | `--testy-attach=none` (the default) |
| Step results | do not pass `--testy-steps` |
| Test run | do not pass `--testy-run-name` / `--testy-run-id` |
| Duration | do not pass `--testy-send-duration` |
| Plan filtering | do not pass `--testy-only-plan` / `--testy-rerun-failed` |
| Child plans | do not pass `--testy-include-child-plans` |
| Allure link in comments | do not pass `--testy-allure-url` |
| Strict mode | do not pass `--testy-strict`; if `.env` or ini turns it on, set `TESTY_STRICT=false` in the environment |
| Sending anything at all, but keep the plugin | `--testy-dry-run` |

Command line flags can only switch a feature on. To switch off something that is enabled in `.env` or ini,
set the environment variable to `false` (for example `TESTY_STEPS=false`), or remove it from the file.

### Troubleshooting

Messages appear in the `TestY` block at the end of the pytest output, as `warning: ...` lines. Your own text may
differ a little where the message contains details (ids, names, server text).

| Symptom or message | What it means | What to do |
|---|---|---|
| `TESTY_URL (or --testy-url) is required`, `TESTY_PROJECT_ID ... is required`, `--testy-plan (or TESTY_PLAN_ID) is required`, `set TESTY_TOKEN, or both TESTY_USERNAME and TESTY_PASSWORD`, ending with `reporting disabled` | Required settings are missing. | Set them in `.env`, env or ini, or pass `--testy-plan`. For a try-out without TestY use `--testy-dry-run`. |
| `[.env: none found searching upward from ...]` or `[.env: loaded /path/.env]` | Shows which `.env` was used. "none found" means no `.env` was in the allowed folders. | Put `.env` in the project root next to `.git`, or export the variables. See the search rules above. |
| `TESTY_URL must be an http(s) URL`, `TESTY_URL must not contain credentials` | The address is wrong. | Use `https://host`, without a user name or password in it. |
| `POST /api/token/: invalid username or password`, `HTTP 401`, `no credentials configured` | TestY refused the login or the token. | Check `TESTY_TOKEN` or the user name and password. Make sure the token is not expired. |
| `authentication failed while sending results: ...` | The credentials were rejected during sending (for example a 401 or a 403 on results). | Same as above; check that the user may add results in this project. Remaining results are not sent. |
| `JWT login unavailable (...); falling back to /api/token/obtain/` | An old TestY without JWT: the plugin makes a new permanent token on every run. | Create a personal token and use `TESTY_TOKEN`. |
| `case ids not found in plan N: 1, 2` | Those case ids are not in plan N, so nothing was sent for them. | Add the cases to the plan in TestY, or fix the ids, or use the right plan id. |
| `project requires result attributes X; pass them via --testy-attr key=value` | The project has required result attributes. The result was rejected (HTTP 400). | Pass each one: `--testy-attr key=value`, or `TESTY_ATTRS=key=value`. |
| `test runs are not available (TestY older than 2.2?); results are sent without run_id` | The server has no test run API. | Upgrade TestY to 2.2+, or stop using `--testy-run-name` / `--testy-run-id`. |
| `run N not found`, `run N belongs to project X, not Y` | The run id does not exist or is in another project. | Check `--testy-run-id` and `TESTY_PROJECT_ID`. Results are sent without a run. |
| `test run not set up (...)`, `the test run name is empty after formatting` | The run could not be found or created, or the name template produced an empty text. | Read the text in brackets; fix the template (for example `{build}` is empty outside CI). |
| `attachments are not supported by this TestY (HTTP 404)`, `no permission to upload attachments (HTTP 403)`, `attachment upload failed (...); attachments disabled` | The plugin stopped uploading files and sends results without them. | Use `--testy-attach=none`, upgrade TestY, or ask for the permission. |
| `attachment 'x' is N bytes, over --testy-attach-max-mb; skipped` | A file is too big. | Raise `--testy-attach-max-mb` or attach a smaller file. |
| `case N: steps not matched to the TestY case: 'Login'` | The step name or index does not match the case steps in TestY. | Use the exact step names (or `index=`) from the case. |
| `case N: steps not sent, cannot read the case (...)` | The case could not be loaded from TestY. | Check the case id and your permissions. The result itself is still sent. |
| `statuses could not be resolved by name; using legacy status ids` | The status list could not be read, so old ids 1 to 6 are used. | Check that the project exists and the token may read statuses. On a very old TestY this is normal. |
| `status 'X' not found by name; using legacy id N`, `no TestY status found for outcome 'x' ('Name')`, `no status id for outcome 'x' ...; results not sent` | A default status name is missing in your TestY. | Map it with `--testy-status key=ExistingName`. |
| `configured status name(s) not found in the project: [...]; available: [...]` | A name you set with `--testy-status` does not exist. Reporting is disabled. | Use one of the available names. |
| `TestY is unreachable, remaining results are not sent: ...`, `not sent (connection/auth failure): N` | Connection error (refused, DNS, timeout). After the first one the plugin stops sending (circuit breaker). | Check the address, VPN and proxy. Raise `--testy-timeout` if the server is slow. Rerun later. |
| `result not confirmed (read timeout, not resent): ...` | TestY did not answer in time. The plugin does not resend, to avoid duplicates. A second timeout stops sending. | Look in TestY whether the result is there. Raise `--testy-timeout`. |
| `failed to send results: ...` | TestY rejected one result. | Read the server text in the message. |
| `unexpected redirect (301) ... update TESTY_URL to the final address` | The address redirects (for example http to https). The plugin does not follow redirects. | Put the final address into `TESTY_URL`. |
| `loaded N of M plan tests; later pages failed (...)` | The plan was loaded only partly. | Rerun. With `--testy-only-plan` or `--testy-rerun-failed` everything is run in this case. |
| `--testy-only-plan: the plan is not available; running all tests` | The filter could not work, so no test was deselected. | Fix the connection or plan id, or use `--testy-strict` to fail instead. |
| `no failed cases in plan; N tests deselected (pytest exits with code 5: no tests collected)` | With `--testy-rerun-failed` nothing in the plan is failed. | This is expected. In CI, treat exit code 5 as success for this step. |
| `a second plugin tried to register the same --testy options ...` (usage error) or `a copied 1.x testy_plugin.py (...) shadows the installed compatibility module` | You still have the old 1.x file in the project. | Delete `testy_plugin.py`. See [Migration](#migration-from-1x). |
| `TestY: ...: invalid testy marker` (usage error, exit 4) | A marker has a wrong id, such as text or zero. | Use positive whole numbers: `@pytest.mark.testy(1156)`. |
| No `TestY` block at all | No collected test has a `testy` marker, or you did not pass `--testy`. | Add markers and `--testy`. |
| `TLS verification is disabled`, `TESTY_URL uses plain http://` | Warnings about unsafe settings. | Use `https://`, and `TESTY_VERIFY_SSL=/path/ca.pem` for a private CA. |

### Verbose logs

The plugin writes to the logger `pytest_testy`. Warnings are always logged; `INFO` shows each result sent
(`TestY: case 1156 (test 42) -> Passed`); `DEBUG` adds details such as token refreshes.

```bash
pytest --testy --testy-plan=105 --log-cli-level=DEBUG
```

Secrets are hidden in these logs.

### What happens on errors

| | Default (not strict) | With `--testy-strict` |
|---|---|---|
| Bad or missing settings, login failure, plan cannot be loaded | A warning in the summary. Reporting is switched off. Tests run normally. | Pytest stops before the tests with a usage error (exit code 4). |
| Optional feature fails during setup (child plans, test run) | A note. The feature is skipped, the rest works. | Usage error (exit code 4). |
| A result cannot be sent, case not in plan, plan loaded partly, optional field or attachment problem | A note. | If the tests themselves passed, the exit code becomes 1. |
| Test results and the exit code | Never changed by the plugin. | Changed only as shown above. |

Exceptions in the default mode, all by design:

- An invalid `@pytest.mark.testy(...)` value is a usage error (exit code 4) when `--testy` is on.
- A leftover 1.x `testy_plugin.py` is a usage error.
- `--testy-only-plan` and `--testy-rerun-failed` deselect tests on purpose; if none are left, pytest exits with code 5.

## Compatibility and verification

Verified end-to-end against a real TestY 2.2.1 (tag `release/2.2.1`, commit `b7dd0ee`) on 2026-12-18.

How it was checked: a local TestY backend started without Docker, a real PostgreSQL database, and Redis replaced by
in-memory equivalents. 70 automated live tests (`tests/live/`) run the plugin against this server and then read back,
through the TestY API, what TestY actually stored. Scenarios a real server cannot produce on demand (5xx errors,
timeouts, expiring tokens, a TestY older than 2.2) are covered by unit tests with mocked HTTP.

Verified:

- Authentication with a token, with JWT (username and password), and the legacy obtain-token fallback.
- Status mapping.
- Attachments.
- Test runs.
- Steps.
- Plan filtering (`--testy-only-plan`, `--testy-rerun-failed`).
- Child plans.
- xdist.
- Required result attributes.
- Duration.

Not verified:

- Running behind a reverse proxy or nginx with HTTPS.
- Users with restricted roles.
- TestY versions other than 2.2.1.

Older TestY versions: test runs need TestY 2.2 or newer, and custom statuses need 1.3.3 or newer.
On older servers the plugin degrades gracefully: it falls back to the legacy status ids, and sends results without a run.

`execution_time` has no unit defined in TestY, and TestY does not show it. Seconds are sent by default.

CI runs these live tests on pull requests (see [CONTRIBUTING.md](CONTRIBUTING.md) for the exact branches and how to run them yourself).

## Migration from 1.x

1. Install the package (see [Installation](#installation)).
2. **Delete the copied `testy_plugin.py` from your project. This step is mandatory.**
   If you keep it together with `pytest_plugins = ["testy_plugin"]`, pytest stops with a usage error
   ("a second plugin tried to register the same --testy options"). If you keep it and only import from it,
   your `@testy.id` ids are silently ignored and the plugin shows a warning.
3. Update `conftest.py`. You may remove the `pytest_plugins = ["testy_plugin"]` line, because the plugin now loads by itself.
   If you keep it, it still works: the installed package has a compatible `testy_plugin` module, with no double registration.
   `from testy_plugin import testy` also still works. For new code use `@pytest.mark.testy(1156)` or `from pytest_testy import testy`.
4. Check your ids. In 1.x ids were tied to the function name; now they are tied to the test itself, so classes, methods and
   parametrized tests work, and several tests can share one case.
5. Statuses changed: they are now looked up by name in your project (old ids 1 to 6 are only a fallback). Errors in setup or teardown
   are now reported as Broken (before they were lost). xfail becomes Skipped, xpass becomes Passed, a strict xpass becomes Failed.
   Change this with `--testy-status`.
6. Authentication changed: use `TESTY_TOKEN` (a personal token) instead of a user name and password. With a user name and
   password the plugin now logs in with JWT. The old behavior, a new permanent token on every run, remains only as a fallback.
7. The `.env` file is now read by the plugin itself (only with `--testy`) and is not copied into `os.environ`. If other code
   needed those variables from `.env`, load them yourself.
8. In CI add `--testy-strict` if a reporting problem must fail the build. In 1.x errors were only printed.
9. Try it: `pytest --testy --testy-dry-run`.

More details are in [CHANGELOG.md](CHANGELOG.md).

## Reference

Precedence: CLI > real env > `.env` > ini. For the URL: CLI > real env > ini > `.env`.
Flags (`--testy-strict` and so on) can only switch a feature on; to switch off a value from `.env` or ini, set the env variable to `false`.
Boolean values: `1`, `true`, `yes`, `on` and `0`, `false`, `no`, `off`.

| Setting | CLI option | Env variable | ini key | Default |
|---|---|---|---|---|
| Enable the plugin | `--testy` | | | off |
| TestY address | `--testy-url` | `TESTY_URL` | `testy_url` | none (required) |
| Project id | `--testy-project` | `TESTY_PROJECT_ID` | `testy_project_id` | none (required) |
| Test plan id | `--testy-plan` | `TESTY_PLAN_ID` | `testy_plan` | none (required) |
| Personal token | | `TESTY_TOKEN` | | none |
| User name | | `TESTY_USERNAME` | | none |
| Password | | `TESTY_PASSWORD` | | none |
| TLS check: `true`, `false` or a CA file path | `--testy-verify-ssl` | `TESTY_VERIFY_SSL` | `testy_verify_ssl` | `true` |
| HTTP timeout, seconds | `--testy-timeout` | `TESTY_TIMEOUT` | `testy_timeout` | `30` |
| Max comment length | `--testy-max-comment` | `TESTY_MAX_COMMENT_LENGTH` | `testy_max_comment_length` | `4000` |
| Status overrides `key=Name` (repeat on CLI; comma list in env; one per line in ini) | `--testy-status` | `TESTY_STATUS_MAP` | `testy_status_map` | see mapping table |
| Dry run | `--testy-dry-run` | `TESTY_DRY_RUN` | `testy_dry_run` | off |
| Strict mode | `--testy-strict` | `TESTY_STRICT` | `testy_strict` | off |
| Attachments: `none`, `failed`, `all` | `--testy-attach` | `TESTY_ATTACH` | `testy_attach` | `none` |
| Max attachment size, MB | `--testy-attach-max-mb` | `TESTY_ATTACH_MAX_MB` | `testy_attach_max_mb` | `20` |
| Run only plan tests | `--testy-only-plan` | `TESTY_ONLY_PLAN` | `testy_only_plan` | off |
| Run only last-failed cases | `--testy-rerun-failed` | `TESTY_RERUN_FAILED` | `testy_rerun_failed` | off |
| Status names counted as failed (comma list) | `--testy-failed-statuses` | `TESTY_FAILED_STATUSES` | `testy_failed_statuses` | `Failed,Broken` (the statuses mapped to `failed` and `error`) |
| CI metadata in attributes | `--testy-no-ci-meta` (turns it off) | `TESTY_CI_META` | `testy_ci_meta` | on |
| Extra result attributes `key=value` (repeat on CLI; comma list in env; one per line in ini) | `--testy-attr` | `TESTY_ATTRS` | `testy_attrs` | none |
| Report mode: `live` or `session` | `--testy-report-mode` | `TESTY_REPORT_MODE` | `testy_report_mode` | `live` |
| Test run name (template) | `--testy-run-name` | `TESTY_RUN_NAME` | `testy_run_name` | none |
| Test run id | `--testy-run-id` | `TESTY_RUN_ID` | `testy_run_id` | none |
| Send step results | `--testy-steps` | `TESTY_STEPS` | `testy_steps` | off |
| Send duration | `--testy-send-duration` | `TESTY_SEND_DURATION` | `testy_send_duration` | off |
| Duration unit: `s` or `ms` | `--testy-duration-unit` | `TESTY_DURATION_UNIT` | `testy_duration_unit` | `s` |
| Include child plans | `--testy-include-child-plans` | `TESTY_INCLUDE_CHILD_PLANS` | `testy_include_child_plans` | off |
| Allure link template | `--testy-allure-url` | `TESTY_ALLURE_URL` | `testy_allure_url` | none |

One more variable, `TESTY_ENVIRONMENT` (or `CI_ENVIRONMENT_NAME`), is not a setting: it is sent as the `ci_environment` attribute.
CI metadata (`ci_provider`, `ci_build_url`, `ci_job_id`, `ci_pipeline_id`, `ci_commit_sha`, `ci_branch`, `ci_environment`) is read from the
variables of GitHub Actions, GitLab CI, Jenkins and TeamCity (best effort), with a generic fallback. Tokens are never read from there.

## Links

- [CHANGELOG.md](CHANGELOG.md): what changed in each version.
- [CONTRIBUTING.md](CONTRIBUTING.md): development setup, running the live tests.
- [examples/](examples/README.md): sample tests.
- License: MIT, see [LICENSE](LICENSE).

---

# Русская версия

Плагин для pytest, который отправляет результаты тестов в систему управления тестированием [TestY](https://gitlab-pub.yadro.com/testy/testy).
Вы помечаете pytest-тест id тест-кейса из TestY. После прогона плагин записывает по одному результату на кейс
(статус, комментарий, при желании шаги и файлы) в тест-план TestY.
Если у TestY или сети проблемы, тесты всё равно выполняются, а код возврата не меняется (если не включён `--testy-strict`).

Содержание: [Установка](#установка) · [Настройка](#настройка) · [Связь тестов с кейсами](#связь-тестов-с-кейсами-testy) · [Запуск](#запуск) · [Если что-то не работает](#если-что-то-не-работает) · [Совместимость](#совместимость-и-проверка) · [Переход с 1.x](#переход-с-1x) · [Справочник](#справочник) · [Ссылки](#ссылки)

## Установка

Последняя версия из GitHub:

```bash
pip install "git+https://github.com/theruyk/pytest-testy-integration.git"
```

Конкретный тег или ветка:

```bash
pip install "git+https://github.com/theruyk/pytest-testy-integration.git@v2.1.0"
pip install "git+https://github.com/theruyk/pytest-testy-integration.git@dev"
```

Добавьте в `requirements.txt` (лучше указать тег, чтобы сборки были повторяемыми):

```text
pytest-testy-integration @ git+https://github.com/theruyk/pytest-testy-integration.git@v2.1.0
```

Добавьте в зависимости в `pyproject.toml`:

```toml
[project]
dependencies = [
    "pytest-testy-integration @ git+https://github.com/theruyk/pytest-testy-integration.git@v2.1.0",
]
```

Если проект собирается через hatchling, ему также нужна настройка `[tool.hatch.metadata]` с `allow-direct-references = true`:
иначе зависимость со ссылкой на git не примется.

Проверьте, что pytest видит плагин:

```bash
pytest --help | grep testy
```

Должен появиться список опций `--testy-...`. Если список пуст, плагин установлен не в то окружение Python, из которого запускается pytest.

Требования (из `pyproject.toml`): Python 3.10 или новее (в классификаторах указаны 3.10–3.13), pytest 7 или новее.
Пакеты `requests` (2.31+) и `python-dotenv` (1.0+) ставятся автоматически. Плагин подключается сам (entry point `pytest11`),
но ничего не делает, пока вы не передадите `--testy`.

## Настройка

Плагину нужны четыре вещи: адрес TestY, id проекта, id тест-плана и данные для входа.

### Файл `.env`

Положите файл `.env` в корень проекта. Не коммитьте его в git.

Рекомендуемый способ: личный API-токен.

```dotenv
TESTY_URL=https://testy.example.com
TESTY_PROJECT_ID=1
TESTY_TOKEN=your_personal_token
```

Запасной способ: логин и пароль (плагин войдёт сам).

```dotenv
TESTY_URL=https://testy.example.com
TESTY_PROJECT_ID=1
TESTY_USERNAME=your_username
TESTY_PASSWORD=your_password
```

Если задан `TESTY_TOKEN`, логин и пароль игнорируются, запрос на вход не отправляется.
Id плана передают в командной строке: `--testy-plan=105` (или `TESTY_PLAN_ID=105` в `.env`).
Пример файла со всеми опциями: [`.env.example`](.env.example).

### Где взять личный токен

Войдите в TestY в браузере, откройте свой профиль или настройки пользователя и найдите раздел про API-токены
(личные токены). Создайте токен и скопируйте его. Точные названия пунктов меню зависят от версии TestY.
Id проекта и плана это числа из адресной строки браузера, когда вы открываете проект и план.

### Какая настройка главнее

Большинство опций можно задать в нескольких местах. Порядок, от сильного к слабому:

1. Командная строка (`--testy-...`).
2. Настоящие переменные окружения (`export TESTY_...`, переменные CI).
3. Файл `.env`.
4. `pytest.ini` / `pyproject.toml` (ini-ключи вроде `testy_plan`).

Особое правило для `TESTY_URL`: адрес определяет, куда уйдёт токен, поэтому `.env` не должен менять его незаметно.
Для адреса порядок такой: командная строка, настоящее окружение, ini и только потом `.env`.
`TESTY_URL`, найденный только в `.env`, используется, если больше нигде адрес не задан.

Где ищется `.env`: плагин начинает с rootdir pytest, затем с папок тестовых путей, которые вы указали, затем с текущей папки.
От каждой точки он идёт вверх по папкам и останавливается на первом корне проекта (папка с `.git` или `.hg`).
В домашнюю папку и выше он не заходит. Если ни `.git`, ни `.hg` не нашлось, проверяется только сама стартовая папка.
Берётся первый найденный `.env`. Файл читается только с `--testy`, а настоящие переменные окружения всегда сильнее него
(плагин не меняет `os.environ`).

### Никогда не передавайте пароль в командной строке

Опции командной строки для пароля нет намеренно: аргументы командной строки попадают в историю шелла и в вывод `ps`.
Храните `TESTY_TOKEN`, `TESTY_USERNAME` и `TESTY_PASSWORD` в `.env`, в секретах CI или в экспортированных переменных.
Плагин прячет известные секреты в комментариях, сообщениях и логах, но не печатайте секреты из своих тестов.

## Связь тестов с кейсами TestY

Используйте id *тест-кейса* (не id теста внутри плана). Кейс должен входить в план, в который вы отправляете результаты.

```python
import pytest


@pytest.mark.testy(1156)
def test_login():
    ...


@pytest.mark.testy(1157, 1158)  # один тест, два кейса: результат получат оба
def test_both():
    ...
```

Старый стиль тоже работает и делает то же самое:

```python
from pytest_testy import testy


@testy.id(1156)
def test_login():
    ...
```

Тесты без маркера плагин игнорирует.

### Классы и параметризованные тесты

Маркер на классе действует на все тесты в нём. Маркер на параметризованном тесте действует на все наборы параметров.

```python
@pytest.mark.testy(2001)
class TestCheckout:
    def test_card(self): ...
    def test_cash(self): ...


@pytest.mark.testy(2002)
@pytest.mark.parametrize("n", [1, 2, 3])
def test_amounts(n): ...
```

### Один кейс, несколько тестов (побеждает худший результат)

В TestY на кейс приходится один результат, поэтому плагин объединяет все тесты, ссылающиеся на один кейс.
Побеждает худший исход, в таком порядке: `failed`, `error`, `skipped`, `xfailed`, `xpassed`, `passed`.
Пример: 3 параметризованных теста прошли, 1 упал, значит кейс получит Failed. В комментарии перечислены все тесты с исходами.
Setup, call и teardown одного теста объединяются так же. Для тестов, перезапущенных через `pytest-rerunfailures`, считается только последняя попытка.
Если часть связанных тестов не запускалась (Ctrl-C или `-x`), кейс не отправляется как пройденный: падения всё равно отправляются
с пометкой, остальные исходы только перечисляются в итоговой сводке.

### Шаги

```python
from pytest_testy import testy


@pytest.mark.testy(1156)
def test_login():
    with testy.step("Открыть страницу входа"):
        ...
    with testy.step("Ввести пароль"):
        ...
```

Каждый шаг записывает passed или failed (и текст ошибки). Шаги перечисляются в комментарии к результату.
Добавьте `--testy-steps`, чтобы отправить их ещё и как результаты шагов. Тогда плагин загрузит кейс из TestY и сопоставит
ваши шаги с шагами кейса по имени (без учёта регистра, пробелы по краям обрезаются) или по номеру:
`testy.step(2)` или `testy.step("Открыть страницу входа", index=2)` (нумерация с 1). Шаг без пары даёт заметку в сводке.
Шаги, которые не выполнялись, не отправляются. Исключения внутри шага не подавляются.

### Вложения

По умолчанию вложения выключены. Включите их так: `--testy-attach=failed` (только упавшие и сломанные кейсы)
или `--testy-attach=all`. Тогда:

- плагин загружает текстовый файл с отчётом об ошибке (traceback и перехваченный вывод), и
- загружаются файлы, которые вы добавили сами.

```python
from pytest_testy import testy


@pytest.mark.testy(1156)
def test_export(testy_attach):               # фикстура ...
    testy_attach("report.html")               # ... путь к файлу
    testy.attach(b"hello", name="note.txt")   # или testy.attach(path_or_bytes, name=None, mime=None)
```

Файлы, добавленные вручную, загружаются при любом исходе, если режим не `none`.
Если режим `none`, `testy.attach` ничего не делает (и не выдаёт ошибку). Файлы больше `--testy-attach-max-mb`
(по умолчанию 20) пропускаются с заметкой. Текстовые файлы перед загрузкой проверяются на известные секреты.

### Скриншот при падении (conftest.py)

Обоим рецептам нужны `--testy-attach=failed` и фикстура `driver`. Если у вашей фикстуры другое имя, замените `"driver"`.

Selenium:

```python
# conftest.py
import pytest
from pytest_testy import testy


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    driver = item.funcargs.get("driver")
    if report.when == "call" and report.failed and driver:
        testy.attach(driver.get_screenshot_as_png(), name="screenshot.png", mime="image/png")
        testy.attach(driver.page_source.encode("utf-8"), name="page.html", mime="text/html")
```

Appium:

```python
# conftest.py
import pytest
from pytest_testy import testy


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    driver = item.funcargs.get("driver")
    if report.when == "call" and report.failed and driver:
        testy.attach(driver.get_screenshot_as_png(), name="screenshot.png", mime="image/png")
        testy.attach(driver.page_source.encode("utf-8"), name="screen.xml", mime="text/xml")
```

Запуск: `pytest --testy --testy-plan=105 --testy-attach=failed`.

## Запуск

В командах ниже предполагается, что в `.env` (или в переменных окружения) есть адрес, id проекта и данные для входа.

| Что нужно | Команда |
|---|---|
| Обычный запуск: отправить в план 105 | `pytest --testy --testy-plan=105` |
| Запуск в CI в именованный тест-ран (TestY 2.2+; создаётся, если его нет) | `pytest --testy --testy-plan=105 --testy-run-name "Nightly {date} #{build}"` |
| Параллельный запуск через xdist (один результат на кейс; с TestY говорит только главный процесс) | `pytest -n 4 --testy --testy-plan=105` |
| Запустить только тесты, чьи кейсы есть в плане (остальные отбрасываются) | `pytest --testy --testy-plan=105 --testy-only-plan` |
| Перезапустить только кейсы, у которых последний статус в плане Failed или Broken | `pytest --testy --testy-plan=105 --testy-rerun-failed` |
| Пробный запуск: показать, что было бы отправлено; без сети и без учётных данных | `pytest --testy --testy-dry-run` |
| Строгий режим: упасть при проблемах с настройкой, входом или отправкой (удобно для CI) | `pytest --testy --testy-plan=105 --testy-strict` |
| Загружать отчёты об ошибках и ваши файлы | `pytest --testy --testy-plan=105 --testy-attach=failed` |
| Включить тесты дочерних планов | `pytest --testy --testy-plan=105 --testy-include-child-plans` |
| Отправлять результаты шагов | `pytest --testy --testy-plan=105 --testy-steps` |
| Отправлять длительность | `pytest --testy --testy-plan=105 --testy-send-duration` |

Примечания:

- В имени тест-рана можно использовать `{plan}`, `{date}`, `{build}`, `{build_url}`, `{job}`, `{commit}`, `{branch}`, `{environment}`
  и `{provider}`. Тесты плана добавляются в ран. Для уже существующего рана используйте `--testy-run-id N`.
  `--testy-run-name` и `--testy-run-id` нельзя указывать вместе.
- Длительность: сумма времени тестов отправляется целым числом (не меньше 1), по умолчанию в секундах.
  `--testy-duration-unit=ms` отправляет миллисекунды. В самом TestY единица для `execution_time` не определена.
- `--testy-rerun-failed` смотрит на последний статус теста во всём плане (а не в одном ране). Failed-статусами считаются те,
  в которые отображаются ваши исходы Failed и Broken (по умолчанию `Failed,Broken`); их можно задать через `--testy-failed-statuses`.
  Если ничего не подошло, pytest завершится с кодом 5 («тесты не собраны»), и сводка TestY скажет об этом.
- `--testy-report-mode=session` отправляет всё в конце, а не после каждого кейса.
- В обычном режиме (live) каждый кейс отправляется, как только закончились все его тесты, поэтому если задачу CI убили,
  уже отправленное сохранится. С xdist результаты отправляются в конце.
- Режимы `--collect-only`, `--fixtures`, `--setup-plan`, `--setup-only` с TestY не общаются.
  Если ни у одного собранного теста нет маркера `testy`, плагин даже не входит в систему.

### Как исход pytest превращается в статус TestY

Плагин ищет статусы по имени в вашем проекте (без учёта регистра). Целевой статус можно переименовать:
`--testy-status КЛЮЧ=ИМЯ` (можно повторять), `TESTY_STATUS_MAP=error=Blocked,xfailed=Retest` или ini-ключ `testy_status_map`.

| Исход pytest | Ключ | Статус TestY по умолчанию |
|---|---|---|
| passed | `passed` | Passed |
| упал в теле теста (а также xpass в строгом режиме) | `failed` | Failed |
| ошибка в setup или teardown | `error` | Broken |
| пропущен | `skipped` | Skipped |
| ожидаемое падение (xfail) | `xfailed` | Skipped |
| неожиданный успех (xpass, не строгий) | `xpassed` | Passed |

Если стандартного имени статуса нет (TestY переименован или переведён), плагин пробует старый id этого статуса
(Failed=1, Passed=2, Skipped=3, Broken=4, Blocked=5, Retest=6), если в проекте есть статус с таким id.
Имя, которое вы задали сами, должно существовать, иначе отправка отключается с сообщением.

## Если что-то не работает

Плагин сделан так, чтобы не мешать. Выберите самый маленький переключатель, который поможет.

### Выключить плагин целиком

- Запускайте pytest без `--testy`. Тогда плагин вообще ничего не делает (маркеры `@pytest.mark.testy` остаются безвредными).
- Или запретите загрузку: `pytest -p no:testy`. Тогда опций `--testy-...` не существует, не передавайте их.
  Учтите также, что пропадают фикстура `testy_attach` и регистрация маркера: тесты с `testy_attach` упадут с ошибкой,
  а `--strict-markers` пожалуется на неизвестный маркер `testy`.
  Если используете `-p no:testy` в CI, зарегистрируйте маркер сами в `pytest.ini`: `markers = testy(*case_ids): TestY case ids`.

### Выключить одну возможность

Все дополнения необязательны. Чтобы выключить, не передавайте опцию или верните значение по умолчанию:

| Возможность | Как выключить |
|---|---|
| CI-метаданные в атрибутах результата (включены по умолчанию) | `--testy-no-ci-meta` или `TESTY_CI_META=false` |
| Ваши атрибуты | не передавайте `--testy-attr` / `TESTY_ATTRS` |
| Вложения | `--testy-attach=none` (значение по умолчанию) |
| Результаты шагов | не передавайте `--testy-steps` |
| Тест-ран | не передавайте `--testy-run-name` / `--testy-run-id` |
| Длительность | не передавайте `--testy-send-duration` |
| Фильтрация по плану | не передавайте `--testy-only-plan` / `--testy-rerun-failed` |
| Дочерние планы | не передавайте `--testy-include-child-plans` |
| Ссылка на Allure в комментариях | не передавайте `--testy-allure-url` |
| Строгий режим | не передавайте `--testy-strict`; если его включили `.env` или ini, задайте в окружении `TESTY_STRICT=false` |
| Ничего не отправлять, но оставить плагин | `--testy-dry-run` |

Флаги командной строки умеют только включать. Чтобы выключить то, что включено в `.env` или ini, задайте переменную окружения
со значением `false` (например `TESTY_STEPS=false`) или уберите её из файла.

### Таблица неполадок

Сообщения выводятся в блоке `TestY` в конце вывода pytest, строками `warning: ...`. Текст у вас может немного отличаться там,
где в сообщении есть подробности (id, имена, текст сервера). Тексты сообщений приведены на английском, как их выводит плагин.

| Симптом или сообщение | Что это значит | Что делать |
|---|---|---|
| `TESTY_URL (or --testy-url) is required`, `TESTY_PROJECT_ID ... is required`, `--testy-plan (or TESTY_PLAN_ID) is required`, `set TESTY_TOKEN, or both TESTY_USERNAME and TESTY_PASSWORD`, в конце `reporting disabled` | Не хватает обязательных настроек. | Задайте их в `.env`, окружении или ini, либо передайте `--testy-plan`. Для проверки без TestY используйте `--testy-dry-run`. |
| `[.env: none found searching upward from ...]` или `[.env: loaded /path/.env]` | Показывает, какой `.env` использован. «none found» значит, что в разрешённых папках `.env` нет. | Положите `.env` в корень проекта рядом с `.git` или экспортируйте переменные. См. правила поиска выше. |
| `TESTY_URL must be an http(s) URL`, `TESTY_URL must not contain credentials` | Адрес неверный. | Используйте `https://host` без логина и пароля внутри. |
| `POST /api/token/: invalid username or password`, `HTTP 401`, `no credentials configured` | TestY отклонил вход или токен. | Проверьте `TESTY_TOKEN` либо логин и пароль. Убедитесь, что токен не истёк. |
| `authentication failed while sending results: ...` | Данные для входа отклонены при отправке (например, 401 или 403 на результатах). | То же, что выше; проверьте, что у пользователя есть право добавлять результаты в этом проекте. Остальные результаты не отправляются. |
| `JWT login unavailable (...); falling back to /api/token/obtain/` | Старый TestY без JWT: при каждом запуске плагин создаёт новый постоянный токен. | Создайте личный токен и используйте `TESTY_TOKEN`. |
| `case ids not found in plan N: 1, 2` | Этих кейсов нет в плане N, для них ничего не отправлено. | Добавьте кейсы в план в TestY, исправьте id или укажите правильный id плана. |
| `project requires result attributes X; pass them via --testy-attr key=value` | У проекта есть обязательные атрибуты результата. Результат отклонён (HTTP 400). | Передайте каждый: `--testy-attr key=value` или `TESTY_ATTRS=key=value`. |
| `test runs are not available (TestY older than 2.2?); results are sent without run_id` | На сервере нет API тест-ранов. | Обновите TestY до 2.2+ или не используйте `--testy-run-name` / `--testy-run-id`. |
| `run N not found`, `run N belongs to project X, not Y` | Такого рана нет или он в другом проекте. | Проверьте `--testy-run-id` и `TESTY_PROJECT_ID`. Результаты отправляются без рана. |
| `test run not set up (...)`, `the test run name is empty after formatting` | Ран не удалось найти или создать, либо шаблон имени дал пустую строку. | Прочитайте текст в скобках; исправьте шаблон (например, `{build}` пуст вне CI). |
| `attachments are not supported by this TestY (HTTP 404)`, `no permission to upload attachments (HTTP 403)`, `attachment upload failed (...); attachments disabled` | Плагин прекратил загружать файлы и отправляет результаты без них. | Используйте `--testy-attach=none`, обновите TestY или запросите право. |
| `attachment 'x' is N bytes, over --testy-attach-max-mb; skipped` | Файл слишком большой. | Увеличьте `--testy-attach-max-mb` или приложите файл поменьше. |
| `case N: steps not matched to the TestY case: 'Login'` | Имя или номер шага не совпадает с шагами кейса в TestY. | Используйте точные названия шагов из кейса (или `index=`). |
| `case N: steps not sent, cannot read the case (...)` | Кейс не удалось загрузить из TestY. | Проверьте id кейса и права. Сам результат при этом отправляется. |
| `statuses could not be resolved by name; using legacy status ids` | Список статусов не прочитан, поэтому использованы старые id 1–6. | Проверьте, что проект существует, а токен может читать статусы. На очень старом TestY это нормально. |
| `status 'X' not found by name; using legacy id N`, `no TestY status found for outcome 'x' ('Name')`, `no status id for outcome 'x' ...; results not sent` | Стандартного имени статуса нет в вашем TestY. | Задайте соответствие: `--testy-status key=СуществующееИмя`. |
| `configured status name(s) not found in the project: [...]; available: [...]` | Имя, заданное в `--testy-status`, не существует. Отправка отключена. | Возьмите одно из доступных имён. |
| `TestY is unreachable, remaining results are not sent: ...`, `not sent (connection/auth failure): N` | Ошибка соединения (отказ, DNS, таймаут). После первой такой ошибки плагин перестаёт отправлять (предохранитель). | Проверьте адрес, VPN и прокси. Увеличьте `--testy-timeout`, если сервер медленный. Повторите позже. |
| `result not confirmed (read timeout, not resent): ...` | TestY не ответил вовремя. Плагин не отправляет повторно, чтобы не создать дубль. Второй таймаут останавливает отправку. | Посмотрите в TestY, есть ли результат. Увеличьте `--testy-timeout`. |
| `failed to send results: ...` | TestY отклонил один результат. | Прочитайте текст сервера в сообщении. |
| `unexpected redirect (301) ... update TESTY_URL to the final address` | Адрес перенаправляет (например, с http на https). Плагин редиректы не выполняет. | Укажите конечный адрес в `TESTY_URL`. |
| `loaded N of M plan tests; later pages failed (...)` | План загружен только частично. | Повторите запуск. С `--testy-only-plan` или `--testy-rerun-failed` в этом случае запускаются все тесты. |
| `--testy-only-plan: the plan is not available; running all tests` | Фильтр не сработал, ни один тест не отброшен. | Исправьте соединение или id плана либо используйте `--testy-strict`, чтобы падать. |
| `no failed cases in plan; N tests deselected (pytest exits with code 5: no tests collected)` | При `--testy-rerun-failed` в плане нет упавших кейсов. | Это ожидаемо. В CI считайте код 5 успехом для этого шага. |
| `a second plugin tried to register the same --testy options ...` (usage error) или `a copied 1.x testy_plugin.py (...) shadows the installed compatibility module` | В проекте остался старый файл 1.x. | Удалите `testy_plugin.py`. См. [Переход с 1.x](#переход-с-1x). |
| `TestY: ...: invalid testy marker` (usage error, код 4) | В маркере неверный id, например текст или ноль. | Используйте положительные целые: `@pytest.mark.testy(1156)`. |
| Блока `TestY` нет вовсе | Ни у одного собранного теста нет маркера `testy` или не передан `--testy`. | Добавьте маркеры и `--testy`. |
| `TLS verification is disabled`, `TESTY_URL uses plain http://` | Предупреждения о небезопасных настройках. | Используйте `https://`, а для частного CA `TESTY_VERIFY_SSL=/path/ca.pem`. |

### Подробные логи

Плагин пишет в логгер `pytest_testy`. Предупреждения (WARNING) пишутся всегда; `INFO` показывает каждый отправленный результат
(`TestY: case 1156 (test 42) -> Passed`); `DEBUG` добавляет детали, например обновление токена.

```bash
pytest --testy --testy-plan=105 --log-cli-level=DEBUG
```

Секреты в этих логах скрываются.

### Что происходит при ошибках

| | По умолчанию (не строгий режим) | С `--testy-strict` |
|---|---|---|
| Неверные или отсутствующие настройки, ошибка входа, план не загрузился | Предупреждение в сводке. Отправка выключается. Тесты идут как обычно. | Pytest останавливается до тестов с usage error (код 4). |
| Необязательная возможность не подготовилась (дочерние планы, тест-ран) | Заметка. Возможность пропускается, остальное работает. | Usage error (код 4). |
| Результат не отправлен, кейса нет в плане, план загружен частично, проблема с необязательным полем или вложением | Заметка. | Если сами тесты прошли, код возврата становится 1. |
| Результаты тестов и код возврата | Плагин их никогда не меняет. | Меняет только как показано выше. |

Исключения в обычном режиме, все намеренные:

- Неверное значение `@pytest.mark.testy(...)` при включённом `--testy` это usage error (код 4).
- Оставшийся файл `testy_plugin.py` от 1.x это usage error.
- `--testy-only-plan` и `--testy-rerun-failed` отбрасывают тесты намеренно; если ничего не осталось, pytest завершается с кодом 5.

## Совместимость и проверка

Verified end-to-end against a real TestY 2.2.1 (tag `release/2.2.1`, commit `b7dd0ee`) on 2026-12-18.
По-русски: сквозная проверка на настоящем TestY 2.2.1 (тег `release/2.2.1`, коммит `b7dd0ee`) выполнена 18.12.2026.

Как проверяли: локальный бэкенд TestY без Docker, настоящая база PostgreSQL, а Redis заменён встроенными в память аналогами.
70 автоматических live-тестов (`tests/live/`) запускают плагин на этом сервере и затем читают через API TestY то,
что TestY реально сохранил. Сценарии, которые настоящий сервер не воспроизведёт по требованию (ошибки 5xx, таймауты,
истекающие токены, TestY старше 2.2), покрыты юнит-тестами с подменой HTTP.

Проверено:

- Вход по токену, по JWT (логин и пароль) и запасной вариант через старый obtain-токен.
- Отображение статусов.
- Вложения.
- Тест-раны.
- Шаги.
- Фильтрация по плану (`--testy-only-plan`, `--testy-rerun-failed`).
- Дочерние планы.
- xdist.
- Обязательные атрибуты результата.
- Длительность.

Не проверено:

- Работа за reverse proxy или nginx с HTTPS.
- Пользователи с ограниченными ролями.
- Версии TestY, отличные от 2.2.1.

Старые версии TestY: для тест-ранов нужен TestY 2.2 или новее, для пользовательских статусов 1.3.3 или новее.
На старых серверах плагин деградирует мягко: переходит на старые id статусов и отправляет результаты без рана.

Для `execution_time` в TestY единица не определена, и TestY это поле не показывает. По умолчанию отправляются секунды.

CI запускает эти live-тесты на pull request (точные ветки и запуск у себя описаны в [CONTRIBUTING.md](CONTRIBUTING.md)).

## Переход с 1.x

1. Установите пакет (см. [Установка](#установка)).
2. **Удалите скопированный в проект файл `testy_plugin.py`. Этот шаг обязателен.**
   Если оставить его вместе с `pytest_plugins = ["testy_plugin"]`, pytest остановится с usage error
   («a second plugin tried to register the same --testy options»). Если оставить и только импортировать из него,
   ваши id в `@testy.id` будут молча игнорироваться, а плагин покажет предупреждение.
3. Поправьте `conftest.py`. Строку `pytest_plugins = ["testy_plugin"]` можно убрать: плагин теперь подключается сам.
   Если оставить, всё продолжит работать: установленный пакет содержит совместимый модуль `testy_plugin`, двойной регистрации нет.
   `from testy_plugin import testy` тоже продолжает работать. В новом коде используйте `@pytest.mark.testy(1156)` или `from pytest_testy import testy`.
4. Проверьте id. В 1.x id привязывались к имени функции, теперь к самому тесту, поэтому работают классы, методы и параметризация,
   а несколько тестов могут делить один кейс.
5. Статусы изменились: теперь они ищутся по имени в вашем проекте (старые id 1–6 только запасной вариант). Ошибки в setup и teardown
   теперь отправляются как Broken (раньше терялись). xfail даёт Skipped, xpass даёт Passed, строгий xpass даёт Failed.
   Изменить можно через `--testy-status`.
6. Вход изменился: используйте `TESTY_TOKEN` (личный токен) вместо логина и пароля. С логином и паролем плагин теперь входит через JWT.
   Прежнее поведение, новый постоянный токен при каждом запуске, осталось только как запасной вариант.
7. Файл `.env` теперь читает сам плагин (только с `--testy`), и в `os.environ` он не копируется. Если другому коду нужны эти переменные из `.env`,
   загрузите их сами.
8. В CI добавьте `--testy-strict`, если проблема с отправкой должна ломать сборку. В 1.x ошибки только печатались.
9. Проверьте: `pytest --testy --testy-dry-run`.

Подробнее в [CHANGELOG.md](CHANGELOG.md).

## Справочник

Приоритет: командная строка > настоящее окружение > `.env` > ini. Для адреса: командная строка > настоящее окружение > ini > `.env`.
Флаги (`--testy-strict` и т. п.) умеют только включать; чтобы выключить значение из `.env` или ini, задайте переменную окружения `false`.
Булевы значения: `1`, `true`, `yes`, `on` и `0`, `false`, `no`, `off`.

| Настройка | Опция CLI | Переменная окружения | ini-ключ | По умолчанию |
|---|---|---|---|---|
| Включить плагин | `--testy` | | | выкл. |
| Адрес TestY | `--testy-url` | `TESTY_URL` | `testy_url` | нет (обязательно) |
| Id проекта | `--testy-project` | `TESTY_PROJECT_ID` | `testy_project_id` | нет (обязательно) |
| Id тест-плана | `--testy-plan` | `TESTY_PLAN_ID` | `testy_plan` | нет (обязательно) |
| Личный токен | | `TESTY_TOKEN` | | нет |
| Логин | | `TESTY_USERNAME` | | нет |
| Пароль | | `TESTY_PASSWORD` | | нет |
| Проверка TLS: `true`, `false` или путь к файлу CA | `--testy-verify-ssl` | `TESTY_VERIFY_SSL` | `testy_verify_ssl` | `true` |
| Таймаут HTTP, секунды | `--testy-timeout` | `TESTY_TIMEOUT` | `testy_timeout` | `30` |
| Макс. длина комментария | `--testy-max-comment` | `TESTY_MAX_COMMENT_LENGTH` | `testy_max_comment_length` | `4000` |
| Переопределение статусов `ключ=Имя` (в CLI повторять; в env через запятую; в ini по одному на строку) | `--testy-status` | `TESTY_STATUS_MAP` | `testy_status_map` | см. таблицу соответствия |
| Пробный запуск | `--testy-dry-run` | `TESTY_DRY_RUN` | `testy_dry_run` | выкл. |
| Строгий режим | `--testy-strict` | `TESTY_STRICT` | `testy_strict` | выкл. |
| Вложения: `none`, `failed`, `all` | `--testy-attach` | `TESTY_ATTACH` | `testy_attach` | `none` |
| Макс. размер вложения, МБ | `--testy-attach-max-mb` | `TESTY_ATTACH_MAX_MB` | `testy_attach_max_mb` | `20` |
| Только тесты из плана | `--testy-only-plan` | `TESTY_ONLY_PLAN` | `testy_only_plan` | выкл. |
| Только кейсы с последним упавшим статусом | `--testy-rerun-failed` | `TESTY_RERUN_FAILED` | `testy_rerun_failed` | выкл. |
| Имена статусов, считающихся упавшими (через запятую) | `--testy-failed-statuses` | `TESTY_FAILED_STATUSES` | `testy_failed_statuses` | `Failed,Broken` (статусы, назначенные для `failed` и `error`) |
| CI-метаданные в атрибутах | `--testy-no-ci-meta` (выключает) | `TESTY_CI_META` | `testy_ci_meta` | вкл. |
| Дополнительные атрибуты результата `key=value` (в CLI повторять; в env через запятую; в ini по одному на строку) | `--testy-attr` | `TESTY_ATTRS` | `testy_attrs` | нет |
| Режим отправки: `live` или `session` | `--testy-report-mode` | `TESTY_REPORT_MODE` | `testy_report_mode` | `live` |
| Имя тест-рана (шаблон) | `--testy-run-name` | `TESTY_RUN_NAME` | `testy_run_name` | нет |
| Id тест-рана | `--testy-run-id` | `TESTY_RUN_ID` | `testy_run_id` | нет |
| Отправлять результаты шагов | `--testy-steps` | `TESTY_STEPS` | `testy_steps` | выкл. |
| Отправлять длительность | `--testy-send-duration` | `TESTY_SEND_DURATION` | `testy_send_duration` | выкл. |
| Единица длительности: `s` или `ms` | `--testy-duration-unit` | `TESTY_DURATION_UNIT` | `testy_duration_unit` | `s` |
| Включать дочерние планы | `--testy-include-child-plans` | `TESTY_INCLUDE_CHILD_PLANS` | `testy_include_child_plans` | выкл. |
| Шаблон ссылки на Allure | `--testy-allure-url` | `TESTY_ALLURE_URL` | `testy_allure_url` | нет |

Ещё одна переменная, `TESTY_ENVIRONMENT` (или `CI_ENVIRONMENT_NAME`), настройкой не является: она отправляется как атрибут `ci_environment`.
CI-метаданные (`ci_provider`, `ci_build_url`, `ci_job_id`, `ci_pipeline_id`, `ci_commit_sha`, `ci_branch`, `ci_environment`) читаются из переменных
GitHub Actions, GitLab CI, Jenkins и TeamCity (по возможности), есть и общий запасной вариант. Токены оттуда никогда не читаются.

## Ссылки

- [CHANGELOG.md](CHANGELOG.md): что менялось в каждой версии.
- [CONTRIBUTING.md](CONTRIBUTING.md): настройка для разработки, запуск live-тестов.
- [examples/](examples/README.md): примеры тестов.
- Лицензия: MIT, см. [LICENSE](LICENSE).
