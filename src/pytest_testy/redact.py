"""Secret redaction and comment truncation helpers."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

SECRET_ENV_NAME = re.compile(r"PASSWORD|TOKEN|SECRET|KEY", re.IGNORECASE)
MIN_SECRET_LENGTH = 6
MASK = "***"

_AUTH_HEADER = re.compile(r"(?i)\b(authorization\s*[:=]\s*)(?:bearer|token)\s+\S+")


def secrets_from_env(environ: Mapping[str, str]) -> list[str]:
    """Values of env vars whose names look like secrets (and are long enough to matter)."""
    return [
        value
        for name, value in environ.items()
        if SECRET_ENV_NAME.search(name) and len(value) >= MIN_SECRET_LENGTH
    ]


class Redactor:
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        unique = {s for s in secrets if s}
        # Longest first so a secret that contains another one is masked as a whole.
        self._secrets = sorted(unique, key=len, reverse=True)

    def extended(self, more: Iterable[str]) -> Redactor:
        return Redactor([*self._secrets, *more])

    def redact(self, text: str) -> str:
        for secret in self._secrets:
            if len(secret) >= MIN_SECRET_LENGTH:
                text = text.replace(secret, MASK)
            else:
                # Short secrets (e.g. a 4-char password) must not mangle "passed" or "failed":
                # mask them only as standalone words.
                text = re.sub(rf"(?<!\w){re.escape(secret)}(?!\w)", MASK, text)
        return _AUTH_HEADER.sub(rf"\1{MASK}", text)


def truncate(text: str, limit: int) -> str:
    """Cut ``text`` to at most ``limit`` characters, marking the cut."""
    if len(text) <= limit:
        return text
    marker = f"\n... [truncated {len(text) - limit} chars]"
    if limit <= len(marker):
        return text[:limit]
    # The marker length depends on the digit count; recompute until stable (<=2 passes).
    keep = limit - len(marker)
    marker = f"\n... [truncated {len(text) - keep} chars]"
    keep = max(0, limit - len(marker))
    return text[:keep] + marker
