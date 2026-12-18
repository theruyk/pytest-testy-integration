from __future__ import annotations

import os

import pytest
import responses

from pytest_testy.redact import Redactor, secrets_from_env, truncate
from tests.conftest import BASE, TOKEN, Api

MARKED = "import pytest\n@pytest.mark.testy(1)\ndef test_a(): pass\n"


def test_redactor_masks_longest_first_and_ignores_empty() -> None:
    r = Redactor(["abcdef", "abcdefXYZ", ""])
    assert r.redact("x abcdefXYZ y abcdef") == "x *** y ***"


def test_redactor_masks_auth_headers() -> None:
    assert "s3cr3t" not in Redactor().redact("Authorization: Bearer s3cr3t-value")


def test_secrets_from_env_filters_by_name_and_length() -> None:
    env = {
        "MY_PASSWORD": "longenough",
        "API_KEY": "123",
        "HOME": "/home/someone-long",
        "X_TOKEN": "tok-123456",
    }
    assert sorted(secrets_from_env(env)) == ["longenough", "tok-123456"]


@pytest.mark.parametrize("limit", [10, 50, 200])
def test_truncate_respects_limit(limit: int) -> None:
    out = truncate("x" * 1000, limit)
    assert len(out) <= limit
    assert truncate("short", 100) == "short"
    if limit >= 50:
        assert "truncated" in out


def test_comment_redacts_secrets_and_is_truncated(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.setup([1])
    monkeypatch.setenv("MY_SERVICE_KEY", "key-value-98765")
    monkeypatch.setenv("TESTY_MAX_COMMENT_LENGTH", "900")
    pytester.makepyfile(
        test_m="""
        import os, pytest
        @pytest.mark.testy(1)
        def test_leak():
            assert False, os.environ["TESTY_TOKEN"] + " " + os.environ["MY_SERVICE_KEY"] + "!" * 2000
        """
    )
    pytester.runpytest("--testy", "--testy-plan=7")
    comment = api.comment(1)
    assert TOKEN not in comment and "key-value-98765" not in comment
    assert "***" in comment and len(comment) <= 900 and "truncated" in comment


def test_default_comment_limit_applies(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1])
    pytester.makepyfile(
        test_m="import pytest\n@pytest.mark.testy(1)\ndef test_big():\n    assert False, 'y' * 20000\n"
    )
    pytester.runpytest("--testy", "--testy-plan=7")
    assert len(api.comment(1)) <= 4000


def test_http_url_warns(
    pytester: pytest.Pytester,
    testy_env: dict[str, str],
    rsps: responses.RequestsMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TESTY_URL", "http://testy.example.com")
    rsps.add(responses.GET, "http://testy.example.com/api/v2/statuses/", json=[])
    rsps.add(responses.GET, "http://testy.example.com/api/v2/tests/", json={"results": []})
    pytester.makepyfile(test_m=MARKED)
    result = pytester.runpytest("--testy", "--testy-plan=7")
    result.stdout.fnmatch_lines(["*plain http://*"])


def test_https_has_no_http_warning(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api
) -> None:
    api.setup([1])
    pytester.makepyfile(test_m=MARKED)
    assert "plain http" not in pytester.runpytest("--testy", "--testy-plan=7").stdout.str()


def test_password_cli_flag_does_not_exist(pytester: pytest.Pytester) -> None:
    result = pytester.runpytest("--testy-password=x")
    assert result.ret != 0


def test_verify_ssl_and_timeout_reach_requests(
    pytester: pytest.Pytester, testy_env: dict[str, str], api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    api.setup([1])
    monkeypatch.setenv("TESTY_VERIFY_SSL", "false")
    monkeypatch.setenv("TESTY_TIMEOUT", "12")
    pytester.makepyfile(test_m="import pytest\n@pytest.mark.testy(1)\ndef test_a(): pass\n")
    pytester.runpytest("--testy", "--testy-plan=7")
    kwargs = api.rsps.calls[0].request.req_kwargs  # type: ignore[attr-defined]
    assert kwargs["verify"] is False and kwargs["timeout"] == 12.0


def test_dotenv_only_when_enabled_and_never_mutates_environ(
    pytester: pytest.Pytester, api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("dotenv")
    api.setup([1])
    project = pytester.mkdir("proj")  # HOME is pytester.path, and $HOME is never searched
    monkeypatch.chdir(project)
    (project / ".env").write_text(f"TESTY_URL={BASE}\nTESTY_PROJECT_ID=1\nTESTY_TOKEN={TOKEN}\n")
    (project / "test_m.py").write_text("import pytest\n@pytest.mark.testy(1)\ndef test_a(): pass\n")
    pytester.runpytest()  # no --testy: .env must not be read at all
    assert api.posts == []
    pytester.runpytest("--testy", "--testy-plan=7")
    assert api.status_by_case() == {1: "Passed"}
    assert "TESTY_TOKEN" not in os.environ  # override=False semantics, no process-wide mutation


def test_real_env_beats_dotenv(
    pytester: pytest.Pytester, api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("dotenv")
    api.setup([1])
    project = pytester.mkdir("proj")
    monkeypatch.chdir(project)
    (project / ".env").write_text(
        "TESTY_URL=https://wrong.example.org\nTESTY_PROJECT_ID=1\nTESTY_TOKEN=zzzzzzzz\n"
    )
    monkeypatch.setenv("TESTY_URL", BASE)
    monkeypatch.setenv("TESTY_TOKEN", TOKEN)
    (project / "test_m.py").write_text("import pytest\n@pytest.mark.testy(1)\ndef test_a(): pass\n")
    pytester.runpytest("--testy", "--testy-plan=7")
    assert api.status_by_case() == {1: "Passed"}


def test_short_secret_only_masked_as_whole_word() -> None:
    assert Redactor(["pass"]).redact("passed: pass, 'pass'") == "passed: ***, '***'"
