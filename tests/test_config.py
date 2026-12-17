from __future__ import annotations

from typing import Any

import pytest

from pytest_testy.config import ConfigError, PluginConfig, parse_bool
from pytest_testy.status import DEFAULT_STATUS_MAP


class FakeConfig:
    def __init__(self, options: dict[str, Any] | None = None, ini: dict[str, Any] | None = None):
        self.options = options or {}
        self.ini = ini or {}

    def getoption(self, name: str, default: Any = None) -> Any:
        return self.options.get(name, default)

    def getini(self, name: str) -> Any:
        return self.ini.get(name, [] if name == "testy_status_map" else "")


ENV = {"TESTY_URL": "https://t.example.com/", "TESTY_PROJECT_ID": "3", "TESTY_TOKEN": "abcdef"}


def make(options: dict[str, Any] | None = None, ini: dict[str, Any] | None = None, **env: str):
    environ = {**ENV, **env}
    opts = {"testy_plan": "5", **(options or {})}
    return PluginConfig.from_pytest(FakeConfig(opts, ini), environ)  # type: ignore[arg-type]


def test_defaults_and_trailing_slash_stripped() -> None:
    cfg = make()
    assert cfg.url == "https://t.example.com"
    assert (cfg.project_id, cfg.plan_id) == (3, 5)
    assert cfg.auth_mode == "token"
    assert cfg.verify is True and cfg.timeout == 30.0 and cfg.max_comment_length == 4000
    assert cfg.status_map == DEFAULT_STATUS_MAP
    assert not cfg.dry_run and not cfg.strict


def test_precedence_cli_over_env_over_ini() -> None:
    ini = {"testy_url": "https://ini.example.com", "testy_timeout": "1", "testy_project_id": "1"}
    assert make(ini=ini).url == "https://t.example.com"  # env beats ini
    assert make(ini=ini, TESTY_TIMEOUT="2").timeout == 2.0  # env beats ini
    cfg = make(
        {"testy_url": "https://cli.example.com", "testy_timeout": "9"}, ini, TESTY_TIMEOUT="2"
    )
    assert cfg.url == "https://cli.example.com" and cfg.timeout == 9.0  # CLI beats env
    env = {k: v for k, v in ENV.items() if k != "TESTY_URL"}
    cfg = PluginConfig.from_pytest(
        FakeConfig({"testy_plan": "5"}, ini),
        env,  # type: ignore[arg-type]
    )
    assert cfg.url == "https://ini.example.com"  # ini used when nothing else is set


def test_status_map_layers_merge_per_key() -> None:
    cfg = make(
        {"testy_status": ["xfailed=Retest"]},
        {"testy_status_map": ["error=Blocked", "failed=Retest"]},
        TESTY_STATUS_MAP="failed=Broken, skipped=Blocked",
    )
    assert cfg.status_map["error"] == "Blocked"  # ini
    assert cfg.status_map["failed"] == "Broken"  # env over ini
    assert cfg.status_map["skipped"] == "Blocked"  # env
    assert cfg.status_map["xfailed"] == "Retest"  # CLI
    assert cfg.status_map["passed"] == "Passed"  # default


@pytest.mark.parametrize(
    ("env", "options", "fragment"),
    [
        ({"TESTY_URL": "ftp://x"}, {}, r"http\(s\) URL"),
        ({"TESTY_URL": "https://u:p@x.example.com"}, {}, "credentials"),
        ({"TESTY_PROJECT_ID": "abc"}, {}, "must be an integer"),
        ({"TESTY_PROJECT_ID": "-1"}, {}, "must be positive"),
        ({"TESTY_TIMEOUT": "0"}, {}, "TESTY_TIMEOUT"),
        ({"TESTY_TIMEOUT": "x"}, {}, "TESTY_TIMEOUT"),
        ({"TESTY_VERIFY_SSL": "/does/not/exist.pem"}, {}, "TESTY_VERIFY_SSL"),
        ({"TESTY_STRICT": "maybe"}, {}, "expected true/false"),
        ({"TESTY_STATUS_MAP": "bogus=Passed"}, {}, "unknown outcome"),
        ({"TESTY_STATUS_MAP": "failed"}, {}, "key=StatusName"),
        ({}, {"testy_plan": "x"}, "--testy-plan"),
    ],
)
def test_validation_errors(env: dict[str, str], options: dict[str, Any], fragment: str) -> None:
    with pytest.raises(ConfigError, match=fragment):
        make(options, **env)


def test_missing_required_values_are_all_reported() -> None:
    with pytest.raises(ConfigError) as exc:
        PluginConfig.from_pytest(FakeConfig(), {})  # type: ignore[arg-type]
    msg = str(exc.value)
    for fragment in ("TESTY_URL", "TESTY_PROJECT_ID", "--testy-plan", "TESTY_TOKEN"):
        assert fragment in msg


def test_username_without_password_is_rejected() -> None:
    env = {"TESTY_URL": "https://x", "TESTY_PROJECT_ID": "1", "TESTY_USERNAME": "u"}
    with pytest.raises(ConfigError, match="TESTY_TOKEN"):
        PluginConfig.from_pytest(FakeConfig({"testy_plan": "1"}), env)  # type: ignore[arg-type]


def test_jwt_mode_and_token_preferred() -> None:
    env = {"TESTY_URL": "https://x", "TESTY_PROJECT_ID": "1"}
    jwt = {**env, "TESTY_USERNAME": "u", "TESTY_PASSWORD": "pw"}
    cfg = PluginConfig.from_pytest(FakeConfig({"testy_plan": "1"}), jwt)  # type: ignore[arg-type]
    assert cfg.auth_mode == "jwt" and cfg.secrets == ["pw"]
    both = {**jwt, "TESTY_TOKEN": "tt"}
    assert PluginConfig.from_pytest(FakeConfig({"testy_plan": "1"}), both).auth_mode == "token"  # type: ignore[arg-type]


def test_dry_run_needs_nothing() -> None:
    cfg = PluginConfig.from_pytest(FakeConfig({"testy_dry_run": True}), {})  # type: ignore[arg-type]
    assert cfg.dry_run


def test_verify_values(tmp_path: Any) -> None:
    assert make(TESTY_VERIFY_SSL="false").verify is False
    assert make(TESTY_VERIFY_SSL="TRUE").verify is True
    bundle = tmp_path / "ca.pem"
    bundle.write_text("x")
    assert make(TESTY_VERIFY_SSL=str(bundle)).verify == str(bundle)


def test_secrets_not_in_repr() -> None:
    cfg = make(TESTY_PASSWORD="hunter2hunter2")
    assert "abcdef" not in repr(cfg) and "hunter2" not in repr(cfg)


def test_parse_bool() -> None:
    assert parse_bool(" Yes ", "x") is True
    assert parse_bool("0", "x") is False
