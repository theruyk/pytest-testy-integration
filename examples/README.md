# Trying the plugin against a fake TestY

Terminal 1 (prints every result the server receives):

    python -m tests.fake_testy --port 8000 --cases 1156,1157,1158

Terminal 2:

    TESTY_URL=http://127.0.0.1:8000 TESTY_PROJECT_ID=1 TESTY_TOKEN=personal-token-123456 \
        pytest examples --testy --testy-plan=1

Use `TESTY_USERNAME=user TESTY_PASSWORD=pass` instead of the token to try JWT login
(`--proxy-next` emits proxy-style pagination links; `--no-jwt` makes the server behave like an old instance and triggers the legacy fallback).
Add `--testy-dry-run` to see the mapping without any network traffic.
