# pytest-testy-integration

Pytest plugin that reports test results to the [TestY](https://gitlab-pub.yadro.com/testy/testy) test management system.

*[Русская версия ниже](#русская-версия)*

## Installation

```bash
pip install "git+https://github.com/theruyk/pytest-testy-integration.git"
pip install "pytest-testy-integration[dotenv] @ git+https://github.com/theruyk/pytest-testy-integration.git"  # with .env support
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
rootdir or cwd is read only with `--testy` and python-dotenv installed; real environment variables win.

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
legacy ids Failed=1, Passed=2, Skipped=3, Broken=4, Blocked=5, Retest=6 are used with a warning.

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

Results are sent once per case id at the end of the session. Tests sharing a case (parametrized tests,
several tests, one marker on a class) are combined; the worst outcome wins in the order
`failed > error > skipped > xfailed > xpassed > passed`. Setup, call and teardown of one test are
combined the same way. The comment lists every pytest node id with its outcome and duration, followed
by failure details; `attributes` carries `{"pytest_nodeids": [...]}`. `execution_time` is not sent.
Tests that did not finish (interrupted run) are not reported. Case ids missing from the plan are listed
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
- A warning is shown for `http://` URLs. Redirects are not followed. `links.next` is followed only
  when scheme, host and port match `TESTY_URL` (behind a proxy the server may emit internal URLs; fix the
  server's site URL). Use `TESTY_VERIFY_SSL=/path/ca.pem` for private CAs.
- Requests have timeouts; GET requests are retried with backoff on 429/5xx, result POSTs never are.

## Migration from 1.x

See [CHANGELOG.md](CHANGELOG.md). `from testy_plugin import testy` and
`pytest_plugins = ["testy_plugin"]` keep working (compatibility module, no double registration), but
the copied file should be removed.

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
pip install "pytest-testy-integration[dotenv] @ git+https://github.com/theruyk/pytest-testy-integration.git"  # с поддержкой .env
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

Приоритет: CLI > переменные окружения > ini (`pytest.ini` / `pyproject.toml`). Файл `.env` в rootdir
или текущей папке читается только при `--testy` и установленном python-dotenv; реальные переменные
окружения приоритетнее.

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
старые ID: Failed=1, Passed=2, Skipped=3, Broken=4, Blocked=5, Retest=6 (с предупреждением).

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

Результат отправляется один раз на кейс в конце сессии. Тесты с общим кейсом (параметризация, несколько
тестов, маркер на классе) объединяются; побеждает худший исход в порядке
`failed > error > skipped > xfailed > xpassed > passed`. Setup, call и teardown одного теста объединяются
так же. Комментарий содержит все node id с исходом и длительностью и детали ошибок; в `attributes`
передаётся `{"pytest_nodeids": [...]}`. `execution_time` не отправляется. Незавершённые тесты
(прерванный запуск) не отправляются. Кейсы, отсутствующие в плане, перечисляются в итоговой сводке.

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
- Для `http://` выводится предупреждение. Редиректы не выполняются. `links.next` используется, только
  если схема, хост и порт совпадают с `TESTY_URL` (за прокси сервер может отдавать внутренние адреса -
  поправьте адрес сайта на сервере). Для приватных CA: `TESTY_VERIFY_SSL=/path/ca.pem`.
- У запросов есть таймауты; GET повторяются с backoff при 429/5xx, POST результатов - никогда.

## Миграция с 1.x

См. [CHANGELOG.md](CHANGELOG.md). `from testy_plugin import testy` и
`pytest_plugins = ["testy_plugin"]` продолжают работать (модуль совместимости, без двойной регистрации),
но скопированный файл лучше удалить.

## Разработка

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev,dotenv]'
ruff check . && ruff format --check . && mypy src && pytest
```

Локальный фейковый TestY для ручных запусков описан в [examples/README.md](examples/README.md).

Лицензия: MIT.
