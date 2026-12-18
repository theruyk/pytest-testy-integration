# Examples

`test_sample.py` shows how to link tests to TestY cases and how outcomes are reported.

See the mapping without any network traffic (no URL or credentials needed):

    pytest examples --testy --testy-dry-run

Report to a real TestY (copy `.env.example` to `.env` first, or export the variables):

    TESTY_URL=https://your-testy.example.com TESTY_PROJECT_ID=1 TESTY_TOKEN=... \
        pytest examples --testy --testy-plan=1

Replace the case ids in `test_sample.py` with ids from your test plan. Use
`TESTY_USERNAME` / `TESTY_PASSWORD` instead of the token to log in with JWT.

To try the plugin against a throw-away TestY on your machine, see "Running live tests"
in [CONTRIBUTING.md](../CONTRIBUTING.md).
