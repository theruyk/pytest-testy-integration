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
by failure details; `attributes` carries `{"pytest_nodeids": [...]}`. `execution_time` is not sent.
Only the final attempt of rerun tests (pytest-rerunfailures) counts. Case ids missing from the plan are listed
in the terminal summary.

## xdist

Only the controller process authenticates and sends; workers only tag their reports. `-n N` therefore
yields exactly one result per case.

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

A local fake TestY for manual runs is described in [examples/README.md](examples/README.md).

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

Локальный фейковый TestY для ручных запусков описан в [examples/README.md](examples/README.md).

Лицензия: MIT.
