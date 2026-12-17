# pytest-testy-integration

Pytest plugin that reports test results to the [TestY](https://gitlab-pub.yadro.com/testy/testy) test management system.

*[Русская версия ниже](#русская-версия)*

## Installation

```bash
pip install "git+https://github.com/theruyk/pytest-testy-integration.git"
```

Python >= 3.10, pytest >= 7. The plugin registers itself through the `pytest11` entry point.

## Quick start

```python
import pytest


@pytest.mark.testy(1156)
def test_login(): ...


@pytest.mark.testy(1157, 1158)  # one test, several cases
def test_both(): ...
```

```bash
export TESTY_URL=https://testy.example.com TESTY_PROJECT_ID=1 TESTY_TOKEN=...
pytest --testy --testy-plan=105
```

`@testy.id(1156)` (`from pytest_testy import testy`) is a thin wrapper that applies the same marker.
Markers work on functions, classes (all methods) and parametrized tests. Case ids are TestY *case*
ids, not test ids; they must be part of the plan.

## Configuration

Precedence: CLI > environment variables > ini (`pytest.ini` / `pyproject.toml`). A `.env` file in the
is searched upward from the rootdir, the test paths and the cwd and read only with `--testy`; real
environment variables win and `os.environ` is not modified.

| Setting | CLI | Env | ini |
|---|---|---|---|
| Enable | `--testy` | | |
| Base URL | `--testy-url` | `TESTY_URL` | `testy_url` |
| Project id | `--testy-project` | `TESTY_PROJECT_ID` | `testy_project_id` |
| Plan id | `--testy-plan` | `TESTY_PLAN_ID` | `testy_plan` |
| Personal token (preferred) | | `TESTY_TOKEN` | |
| Login | | `TESTY_USERNAME` + `TESTY_PASSWORD` | |
| TLS verify | `--testy-verify-ssl` | `TESTY_VERIFY_SSL` (`true`/`false`/CA path) | `testy_verify_ssl` |
| Timeout, s (default 30) | `--testy-timeout` | `TESTY_TIMEOUT` | `testy_timeout` |
| Max comment length (4000) | `--testy-max-comment` | `TESTY_MAX_COMMENT_LENGTH` | `testy_max_comment_length` |
| Status overrides | `--testy-status key=Name` (repeatable) | `TESTY_STATUS_MAP=key=Name,...` | `testy_status_map` (lines) |
| Dry run | `--testy-dry-run` | `TESTY_DRY_RUN` | `testy_dry_run` |
| Strict | `--testy-strict` | `TESTY_STRICT` | `testy_strict` |
| Attachments (`none`/`failed`/`all`, default `none`) | `--testy-attach` | `TESTY_ATTACH` | `testy_attach` |
| Attachment size cap, MB (20) | `--testy-attach-max-mb` | `TESTY_ATTACH_MAX_MB` | `testy_attach_max_mb` |
| Run only plan tests | `--testy-only-plan` | `TESTY_ONLY_PLAN` | `testy_only_plan` |
| Run only last-failed tests | `--testy-rerun-failed` | `TESTY_RERUN_FAILED` | `testy_rerun_failed` |
| Statuses counted as failed (`Failed,Broken`) | `--testy-failed-statuses A,B` | `TESTY_FAILED_STATUSES` | `testy_failed_statuses` |
| No CI metadata | `--testy-no-ci-meta` | `TESTY_CI_META=false` | `testy_ci_meta` |
| Extra attributes | `--testy-attr key=value` (repeatable) | `TESTY_ATTRS=k=v,k2=v2` | `testy_attrs` (lines) |
| Report mode (`live`/`session`) | `--testy-report-mode` | `TESTY_REPORT_MODE` | `testy_report_mode` |
| Test run by name (template) | `--testy-run-name` | `TESTY_RUN_NAME` | `testy_run_name` |
| Test run by id | `--testy-run-id` | `TESTY_RUN_ID` | `testy_run_id` |
| Step results | `--testy-steps` | `TESTY_STEPS` | `testy_steps` |
| Send `execution_time` | `--testy-send-duration` | `TESTY_SEND_DURATION` | `testy_send_duration` |
| Duration unit (`s`/`ms`) | `--testy-duration-unit` | `TESTY_DURATION_UNIT` | `testy_duration_unit` |
| Include child plans | `--testy-include-child-plans` | `TESTY_INCLUDE_CHILD_PLANS` | `testy_include_child_plans` |
| Allure link template | `--testy-allure-url` | `TESTY_ALLURE_URL` | `testy_allure_url` |

`.env` scope and precedence: CLI > real environment > ini > `.env` for `TESTY_URL` (the server that receives
your token), and CLI > real environment > `.env` > ini for the other settings. The `.env` search goes up from
the rootdir/test paths/cwd only as far as the first VCS root (`.git`/`.hg`), never into `$HOME` or above; without
a VCS root only the starting directory itself is read. A `.env` planted outside the project therefore cannot
redirect credentials.

Credentials are read from the environment / `.env` only (no CLI flags, so they never reach shell
history or `ps`). With `TESTY_TOKEN` no login request is made. With username/password the plugin logs
in via JWT (`/api/token/`, refreshed on 401); only if the instance lacks JWT does it fall back to
`/api/token/obtain/`, which creates a new persistent token on every run (a warning is logged).

## Status mapping

Statuses are looked up by name (case-insensitive) in `/api/v2/statuses/?project=`; if that fails the
legacy ids Failed=1, Passed=2, Skipped=3, Broken=4, Blocked=5, Retest=6 are used with a warning. If only some default names are
missing (renamed or localised instance), those keys use the legacy id when the project has a status with that
id; names you set yourself must exist.

| Outcome key | Meaning | Default status |
|---|---|---|
| `passed` | passed | Passed |
| `failed` | failed in call (also strict xpass) | Failed |
| `error` | error in setup or teardown | Broken |
| `skipped` | skipped | Skipped |
| `xfailed` | expected failure | Skipped |
| `xpassed` | unexpected pass, non-strict | Passed |

Override with e.g. `TESTY_STATUS_MAP=error=Blocked,xfailed=Retest`. Layers (ini, env, CLI) merge per key.

## Aggregation

One result is sent per case id. In a normal (non-xdist) run a case is sent as soon as all of its linked tests have
finished, so a killed CI job keeps what was already reported; with xdist, and for anything left over, results go
out at the end of the session. If some linked tests never ran (`-x`, Ctrl-C) the case is not reported as passed:
failures are sent with a "N of M linked tests did not run" note, other outcomes are only listed in the summary. Tests sharing a case (parametrized tests,
several tests, one marker on a class) are combined; the worst outcome wins in the order
`failed > error > skipped > xfailed > xpassed > passed`. Setup, call and teardown of one test are
combined the same way. The comment lists every pytest node id with its outcome and duration, followed
by failure details; `attributes` carries `{"pytest_nodeids": [...]}` and CI metadata. `execution_time` is only sent with `--testy-send-duration`.
Only the final attempt of rerun tests (pytest-rerunfailures) counts. Case ids missing from the plan are listed
in the terminal summary.

## xdist

Only the controller process authenticates and sends; workers only tag their reports. `-n N` therefore
yields exactly one result per case.

## Extra features

All of these are opt-in unless noted; any failing API call (for example a 404 on an older TestY) becomes
a warning in the summary and the results are still reported without that feature. `--testy-strict`
turns such problems into errors (exit 4 during setup, exit 1 after sending).

**Attachments** (`--testy-attach=failed|all`). Per case, a text file with the redacted, untruncated failure
report (traceback plus captured stdout/stderr/log) is uploaded to `/api/v2/attachments/` and linked to
the result. Files you add yourself are uploaded with it: the `testy_attach` fixture or
`testy.attach(path_or_bytes, name=None, mime=None)` (`from pytest_testy import testy`). `failed` makes the
auto-generated failure report failed/broken-only; files you attach explicitly are uploaded whenever the mode is not
`none`, whatever the outcome. The `testy_attach` fixture also works through the `testy_plugin` shim. A MIME type is always sent (guessed, else `application/octet-stream`); files over
`--testy-attach-max-mb` are skipped with a note; anything that decodes as UTF-8 (`.har`, `.yaml`, `.env`, nameless bytes) is redacted. Under xdist, workers hand file
paths (bytes are copied to a temp file) to the controller, which uploads and deletes the temp files.
Screenshot on failure (Appium/Selenium), `conftest.py`:

```python
import pytest
from pytest_testy import testy


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    driver = item.funcargs.get("driver")
    if report.when == "call" and report.failed and driver:
        testy.attach(driver.get_screenshot_as_png(), name="screenshot.png", mime="image/png")
        testy.attach(driver.page_source.encode(), name="page.xml", mime="text/xml")
```

**Plan filtering.** `--testy-only-plan` deselects tests whose case ids are not in the plan (unlinked tests
too). `--testy-rerun-failed` keeps only tests whose case's `last_status` is in the failed set (default the
`Failed` and `Broken` statuses, or `--testy-failed-statuses`); it uses `last_status` from the plan rows and
falls back to the server filter `tests/?last_status=` if rows do not carry it. `last_status` is plan-wide (the last status of the test in the plan, not of a particular run). If nothing
matches, pytest exits with code 5 (no tests collected) and the TestY summary says "no failed cases in plan; N
tests deselected". If the plan cannot be
(fully) loaded, everything runs and a note is shown. Under xdist the controller fetches the plan once and
passes the allowed case ids to the workers through `workerinput` (`pytest_configure_node`); workers never
use the network.

**CI metadata** (on by default, `--testy-no-ci-meta` disables). From environment variables only (never
tokens) for GitHub Actions, GitLab CI, Jenkins and TeamCity (best effort), with a generic fallback
(`CI`, `BUILD_URL`, `GIT_COMMIT`, ...): `ci_provider`, `ci_build_url`, `ci_job_id`, `ci_pipeline_id`,
`ci_commit_sha`, `ci_branch`, `ci_environment` (`TESTY_ENVIRONMENT` or `CI_ENVIRONMENT_NAME`) are added to
result `attributes`, plus your `--testy-attr key=value` pairs. Commas in keys are replaced by `_`, values
are redacted. If the server rejects an optional field (`attributes`, `execution_time`, `steps_results`, `attachments`), only the
field named in the 400 answer is dropped, with a warning; a rejection of `attributes`/`execution_time` is remembered
for the session, one of `steps_results`/`attachments` is per result. Projects with *required* result attributes
answer 400 "Missing following required attributes": pass them with `--testy-attr` (the plugin reports this once
and does not retry).

**Report mode.** `--testy-report-mode=session` sends everything at session end; `live` (default) sends
each case when its tests are done (under xdist everything is sent at the end).

**Test runs** (TestY 2.2+). `--testy-run-name "Nightly {date} #{build}"` finds the run by exact name in the
project (client-side match over `GET /api/v2/testrun/?project=`) or creates it; `--testy-run-id N` uses an
existing run. Templates support `{plan}`, `{date}`, `{build}`, `{build_url}`, `{job}`, `{commit}`,
`{branch}`, `{environment}`, `{provider}`. The plan's tests are added to the run (`included_tests`, `add_to_existing_run`),
as TestY otherwise leaves results unattached; `run_id` is sent with every result.

**Steps.** `with testy.step("Login"): ...` records pass/fail (with the exception) of each step; the
steps are listed in the comment. `--testy-steps` also sends `steps_results`: the case is fetched once
(`GET /api/v2/cases/{id}/`) and steps are matched by name (case-insensitive, trimmed) or by 1-based index
(`testy.step(2)` / `testy.step("Login", index=2)`); unmatched steps produce a note, steps that never ran are
omitted.

**Misc.** `--testy-send-duration` sends the summed duration as integer `execution_time` (at least 1) in
`--testy-duration-unit` (`s` default or `ms`); **TestY defines no unit for it (and does not show it), so seconds are sent by default.**
`--testy-include-child-plans` loads tests of all descendant plans (recursive, cycle and depth guards).
With allure-pytest active (`--alluredir`), `--testy-allure-url "https://ci/allure/{build}/"` adds a link
to the comment.

## Dry run and strict mode

`--testy-dry-run` is fully offline (no auth, no fetching, no credentials needed): the terminal summary
shows which case would get which status. By default any configuration, auth or network problem is a
warning and the plugin disables itself; the exit code is the tests' own. With `--testy-strict`
configuration/auth/plan errors abort with a usage error (exit 4) and failed sends or case ids not in the
plan make an otherwise green run exit 1.

## Security notes

- Prefer a personal token (`TESTY_TOKEN`); passwords are never accepted on the command line.
- Comments are redacted (configured token/password, tokens issued during the run, values of env vars
  named like `*PASSWORD*`, `*TOKEN*`, `*SECRET*`, `*KEY*` with 6+ chars) and truncated. Redaction is
  best effort: do not print secrets from tests.
- A warning is shown for `http://` URLs. Redirects are not followed. Pagination uses only the query string
  of `links.next` and appends it to `TESTY_URL`, so a hostile or proxy-misconfigured link can neither leak
  credentials nor break loading. Use `TESTY_VERIFY_SSL=/path/ca.pem` for private CAs.
- Requests have timeouts; GET requests are retried with backoff on 429/5xx, result POSTs never are. After the
  first connection failure the remaining results are not sent.

## Migration from 1.x

See [CHANGELOG.md](CHANGELOG.md). **Delete the copied `testy_plugin.py`**: with `pytest_plugins` it makes pytest
fail (a clear usage error is shown), without it your `@testy.id` ids are silently ignored (a warning is shown).
Afterwards `from testy_plugin import testy` and `pytest_plugins = ["testy_plugin"]` keep working through the
installed compatibility module, without double registration.

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev,dotenv]'
ruff check . && ruff format --check . && mypy src && pytest
```

Sample tests are in [examples/](examples/README.md); end-to-end tests against a real TestY are described in [CONTRIBUTING.md](CONTRIBUTING.md).

License: MIT.

---

# Русская версия

Плагин pytest, отправляющий результаты тестов в систему управления тестированием [TestY](https://gitlab-pub.yadro.com/testy/testy).

## Установка

```bash
pip install "git+https://github.com/theruyk/pytest-testy-integration.git"
```

Python >= 3.10, pytest >= 7. Плагин подключается автоматически через entry point `pytest11`.

## Быстрый старт

```python
import pytest


@pytest.mark.testy(1156)
def test_login(): ...


@pytest.mark.testy(1157, 1158)  # один тест, несколько кейсов
def test_both(): ...
```

```bash
export TESTY_URL=https://testy.example.com TESTY_PROJECT_ID=1 TESTY_TOKEN=...
pytest --testy --testy-plan=105
```

`@testy.id(1156)` (`from pytest_testy import testy`) - тонкая обёртка, ставящая тот же маркер.
Маркеры работают на функциях, классах (все методы) и параметризованных тестах. Нужны ID *тест-кейсов*,
а не тестов; кейсы должны входить в план.

## Конфигурация

Приоритет: CLI > переменные окружения > ini (`pytest.ini` / `pyproject.toml`). Файл `.env`
ищется вверх от rootdir, путей с тестами и текущей папки и читается только при `--testy`; реальные переменные
окружения приоритетнее, `os.environ` не изменяется.

| Параметр | CLI | Env | ini |
|---|---|---|---|
| Включить | `--testy` | | |
| URL | `--testy-url` | `TESTY_URL` | `testy_url` |
| ID проекта | `--testy-project` | `TESTY_PROJECT_ID` | `testy_project_id` |
| ID плана | `--testy-plan` | `TESTY_PLAN_ID` | `testy_plan` |
| Персональный токен (рекомендуется) | | `TESTY_TOKEN` | |
| Логин | | `TESTY_USERNAME` + `TESTY_PASSWORD` | |
| Проверка TLS | `--testy-verify-ssl` | `TESTY_VERIFY_SSL` (`true`/`false`/путь к CA) | `testy_verify_ssl` |
| Таймаут, с (30) | `--testy-timeout` | `TESTY_TIMEOUT` | `testy_timeout` |
| Макс. длина комментария (4000) | `--testy-max-comment` | `TESTY_MAX_COMMENT_LENGTH` | `testy_max_comment_length` |
| Переопределение статусов | `--testy-status key=Name` (повторяемый) | `TESTY_STATUS_MAP=key=Name,...` | `testy_status_map` (строки) |
| Dry run | `--testy-dry-run` | `TESTY_DRY_RUN` | `testy_dry_run` |
| Strict | `--testy-strict` | `TESTY_STRICT` | `testy_strict` |
| Вложения (`none`/`failed`/`all`, по умолчанию `none`) | `--testy-attach` | `TESTY_ATTACH` | `testy_attach` |
| Лимит размера вложения, МБ (20) | `--testy-attach-max-mb` | `TESTY_ATTACH_MAX_MB` | `testy_attach_max_mb` |
| Запускать только тесты плана | `--testy-only-plan` | `TESTY_ONLY_PLAN` | `testy_only_plan` |
| Запускать только упавшие в прошлый раз | `--testy-rerun-failed` | `TESTY_RERUN_FAILED` | `testy_rerun_failed` |
| Статусы "упавших" (`Failed,Broken`) | `--testy-failed-statuses A,B` | `TESTY_FAILED_STATUSES` | `testy_failed_statuses` |
| Без CI-метаданных | `--testy-no-ci-meta` | `TESTY_CI_META=false` | `testy_ci_meta` |
| Доп. атрибуты | `--testy-attr key=value` (повторяемый) | `TESTY_ATTRS=k=v,k2=v2` | `testy_attrs` (строки) |
| Режим отправки (`live`/`session`) | `--testy-report-mode` | `TESTY_REPORT_MODE` | `testy_report_mode` |
| Тест-ран по имени (шаблон) | `--testy-run-name` | `TESTY_RUN_NAME` | `testy_run_name` |
| Тест-ран по id | `--testy-run-id` | `TESTY_RUN_ID` | `testy_run_id` |
| Результаты шагов | `--testy-steps` | `TESTY_STEPS` | `testy_steps` |
| Отправлять `execution_time` | `--testy-send-duration` | `TESTY_SEND_DURATION` | `testy_send_duration` |
| Единица длительности (`s`/`ms`) | `--testy-duration-unit` | `TESTY_DURATION_UNIT` | `testy_duration_unit` |
| Вложенные планы | `--testy-include-child-plans` | `TESTY_INCLUDE_CHILD_PLANS` | `testy_include_child_plans` |
| Шаблон ссылки на Allure | `--testy-allure-url` | `TESTY_ALLURE_URL` | `testy_allure_url` |

Область и приоритет `.env`: для `TESTY_URL` (сервер, куда уходит токен) - CLI > реальное окружение > ini > `.env`,
для остальных параметров - CLI > реальное окружение > `.env` > ini. Поиск `.env` идёт вверх от rootdir/путей тестов/cwd
только до первого корня VCS (`.git`/`.hg`), никогда не заходит в `$HOME` и выше; без корня VCS читается только
сама стартовая папка. Подброшенный вне проекта `.env` не сможет перенаправить учётные данные.

Учётные данные читаются только из окружения / `.env` (флагов CLI нет, чтобы пароль не попал в историю
shell и `ps`). С `TESTY_TOKEN` запрос логина не выполняется. С логином/паролем используется JWT
(`/api/token/`, обновление при 401); только если JWT не поддерживается, выполняется откат на
`/api/token/obtain/`, который при каждом запуске создаёт новый постоянный токен (пишется предупреждение).

## Сопоставление статусов

Статусы ищутся по имени (без учёта регистра) в `/api/v2/statuses/?project=`; при ошибке используются
старые ID: Failed=1, Passed=2, Skipped=3, Broken=4, Blocked=5, Retest=6 (с предупреждением). Если не найдены только
некоторые имена по умолчанию (переименованный или локализованный инстанс), для них берётся старый ID, если такой статус
есть в проекте; имена, заданные вами явно, должны существовать.

| Ключ исхода | Значение | Статус по умолчанию |
|---|---|---|
| `passed` | пройден | Passed |
| `failed` | упал в call (и strict xpass) | Failed |
| `error` | ошибка в setup или teardown | Broken |
| `skipped` | пропущен | Skipped |
| `xfailed` | ожидаемое падение | Skipped |
| `xpassed` | неожиданный успех, не strict | Passed |

Переопределение: `TESTY_STATUS_MAP=error=Blocked,xfailed=Retest`. Слои (ini, env, CLI) объединяются по ключам.

## Агрегация

На каждый кейс отправляется один результат. В обычном запуске (без xdist) кейс уходит, как только завершились все
связанные с ним тесты, поэтому при убитом CI-задании уже отправленное сохраняется; с xdist и для всего оставшегося -
в конце сессии. Если часть связанных тестов не запускалась (`-x`, Ctrl-C), кейс не отправляется как passed: падения
уходят с пометкой "N of M linked tests did not run", остальное только перечисляется в сводке. Тесты с общим кейсом (параметризация, несколько
тестов, маркер на классе) объединяются; побеждает худший исход в порядке
`failed > error > skipped > xfailed > xpassed > passed`. Setup, call и teardown одного теста объединяются
так же. Комментарий содержит все node id с исходом и длительностью и детали ошибок; в `attributes`
передаётся `{"pytest_nodeids": [...]}`. `execution_time` не отправляется. Для перезапущенных тестов
(pytest-rerunfailures) учитывается только последняя попытка. Кейсы, отсутствующие в плане, перечисляются в итоговой сводке.

## xdist

Авторизуется и отправляет результаты только контроллер; воркеры лишь помечают отчёты. При `-n N`
на каждый кейс уходит ровно один результат.

## Дополнительные возможности

Всё это включается явно (если не сказано иное); любая ошибка API (например, 404 на старом TestY)
превращается в предупреждение в сводке, а результаты отправляются без этой функции. `--testy-strict`
делает такие проблемы ошибками (код 4 при подготовке, код 1 после отправки).

**Вложения** (`--testy-attach=failed|all`). Для кейса загружается текстовый файл с полным отчётом об
ошибке (traceback и перехваченные stdout/stderr/log) без обрезки и с маскировкой секретов, и привязывается
к результату. Свои файлы: фикстура `testy_attach` или `testy.attach(путь_или_bytes, name=None, mime=None)`
(`from pytest_testy import testy`). `failed` ограничивает автоматический отчёт об ошибке упавшими/сломанными кейсами; файлы, добавленные явно, загружаются
всегда, когда режим не `none`. Фикстура `testy_attach` доступна и через модуль-шим `testy_plugin`. MIME-тип отправляется всегда
(по расширению, иначе `application/octet-stream`); файлы больше `--testy-attach-max-mb` пропускаются с
пометкой; текстовые файлы маскируются. С xdist воркеры передают контроллеру пути к файлам (bytes
копируются во временный файл), загружает и удаляет временные файлы контроллер. Скриншот при падении
(Appium/Selenium) - см. рецепт `conftest.py` в английском разделе.

**Фильтрация по плану.** `--testy-only-plan` исключает тесты, чьих кейсов нет в плане (и несвязанные тесты).
`--testy-rerun-failed` оставляет тесты, у кейса которых `last_status` входит в набор "упавших" (по умолчанию
статусы `Failed` и `Broken` или `--testy-failed-statuses`); берётся `last_status` из строк плана, при его
отсутствии - серверный фильтр `tests/?last_status=`. `last_status` берётся по всему плану (последний статус теста в плане, а не конкретного рана). Если ничего не подошло,
pytest завершится с кодом 5, а в сводке TestY будет "no failed cases in plan; N tests deselected". Если план не загрузился (полностью), запускается всё
с пометкой. С xdist план один раз загружает контроллер и передаёт воркерам разрешённые кейсы через
`workerinput` (`pytest_configure_node`); воркеры в сеть не ходят.

**CI-метаданные** (включены по умолчанию, отключение: `--testy-no-ci-meta`). Только из переменных окружения
(токены не читаются): GitHub Actions, GitLab CI, Jenkins, TeamCity (по возможности), общий fallback.
В `attributes` результата попадают `ci_provider`, `ci_build_url`, `ci_job_id`, `ci_pipeline_id`,
`ci_commit_sha`, `ci_branch`, `ci_environment` (`TESTY_ENVIRONMENT` или `CI_ENVIRONMENT_NAME`) и ваши
`--testy-attr key=value`. Запятые в ключах заменяются на `_`, значения маскируются. Если сервер отклонил
необязательное поле (`attributes`, `execution_time`, `steps_results`, `attachments`), отбрасывается только названное в ответе 400
поле (с предупреждением); отказ по `attributes`/`execution_time` запоминается на сессию, по `steps_results`/`attachments` - нет.
При *обязательных* атрибутах TestY отвечает 400 "Missing following required attributes": передайте их через `--testy-attr`
(плагин сообщает об этом один раз и не повторяет запрос). Если в проекте есть *обязательные* атрибуты
результата, передайте их здесь.

**Режим отправки.** `--testy-report-mode=session` отправляет всё в конце сессии; `live` (по умолчанию) -
каждый кейс сразу после завершения его тестов (с xdist всё уходит в конце).

**Тест-раны** (TestY 2.2+). `--testy-run-name "Nightly {date} #{build}"` ищет ран по точному имени в проекте
или создаёт его; `--testy-run-id N` использует существующий. В шаблоне: `{plan}`, `{date}`, `{build}`,
`{build_url}`, `{job}`, `{commit}`, `{branch}`, `{environment}`, `{provider}`. Тесты плана добавляются в ран
(`included_tests`, `add_to_existing_run`), иначе TestY не привязывает результаты; `run_id` отправляется с
каждым результатом.

**Шаги.** `with testy.step("Login"): ...` записывает успех/падение шага (с исключением); шаги попадают в
комментарий. `--testy-steps` дополнительно отправляет `steps_results`: кейс запрашивается один раз
(`GET /api/v2/cases/{id}/`), шаги сопоставляются по имени (без регистра, с обрезкой пробелов) или по
номеру с 1 (`testy.step(2)` / `testy.step("Login", index=2)`); несопоставленные шаги - пометка в сводке,
не выполнявшиеся шаги не отправляются.

**Прочее.** `--testy-send-duration` отправляет суммарную длительность целым `execution_time` (не меньше 1)
в `--testy-duration-unit` (`s` по умолчанию или `ms`); **в TestY у неё нет единицы измерения (и она нигде не показывается), по умолчанию отправляются секунды.**
`--testy-include-child-plans` загружает тесты всех вложенных планов (рекурсия, защита от циклов и
глубины). Если активен allure-pytest (`--alluredir`), `--testy-allure-url "https://ci/allure/{build}/"`
добавляет ссылку в комментарий.

## Dry run и strict

`--testy-dry-run` полностью офлайн (без авторизации, запросов и учётных данных): в сводке показано,
какой кейс получит какой статус. По умолчанию любые проблемы конфигурации, авторизации или сети - это
предупреждение, плагин отключается, код возврата определяется тестами. С `--testy-strict` ошибки
конфигурации/авторизации/плана завершают запуск ошибкой использования (код 4), а неудачные отправки или
кейсы не из плана превращают успешный запуск в код 1.

## Безопасность

- Используйте персональный токен (`TESTY_TOKEN`); пароль через CLI не принимается.
- Комментарии очищаются от секретов (токен/пароль из конфигурации, токены, выданные в ходе запуска,
  значения переменных окружения с `PASSWORD`, `TOKEN`, `SECRET`, `KEY` в имени длиной от 6 символов) и
  обрезаются. Это best effort: не выводите секреты из тестов.
- Для `http://` выводится предупреждение. Редиректы не выполняются. Из `links.next` берётся только query-строка,
  которая добавляется к `TESTY_URL`: чужая или проксированная ссылка не утечёт учётные данные и не сломает загрузку.
  Для приватных CA: `TESTY_VERIFY_SSL=/path/ca.pem`.
- У запросов есть таймауты; GET повторяются с backoff при 429/5xx, POST результатов - никогда;
  после первой ошибки соединения остальные результаты не отправляются.

## Миграция с 1.x

См. [CHANGELOG.md](CHANGELOG.md). **Скопированный `testy_plugin.py` нужно удалить**: вместе с `pytest_plugins` он ломает
запуск (выводится понятная ошибка), без него ваши `@testy.id` молча игнорируются (выводится предупреждение). После
удаления `from testy_plugin import testy` и `pytest_plugins = ["testy_plugin"]` работают через установленный модуль
совместимости, без двойной регистрации.

## Разработка

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev,dotenv]'
ruff check . && ruff format --check . && mypy src && pytest
```

Примеры тестов лежат в [examples/](examples/README.md); сквозные тесты против настоящего TestY описаны в [CONTRIBUTING.md](CONTRIBUTING.md).

Лицензия: MIT.
