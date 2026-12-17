"""Attachment payloads: the redacted failure report and user files, with the size cap."""

from __future__ import annotations

import contextlib
import mimetypes
import os
from collections.abc import Callable
from dataclasses import dataclass

from pytest_testy.redact import Redactor
from pytest_testy.results import CaseResult

DEFAULT_MIME = "application/octet-stream"
_FAILED_KEYS = ("failed", "error")


@dataclass
class Upload:
    name: str
    data: bytes
    mime: str


def guess_mime(name: str, mime: str | None = None) -> str:
    """TestY rejects a file part without a MIME type, so there is always a fallback."""
    return mime or mimetypes.guess_type(name)[0] or DEFAULT_MIME


def wanted(mode: str, res: CaseResult) -> bool:
    return mode == "all" or (mode == "failed" and res.key in _FAILED_KEYS)


def failure_report(res: CaseResult, status_name: str) -> str:
    lines = [f"case {res.case_id}: {status_name}"]
    for node in res.nodes:
        lines.append(f"\n=== {node.nodeid}: {node.key} ({node.duration:.2f}s) ===")
        for when in ("setup", "call", "teardown"):
            text = node.texts.get(when)
            if text:
                lines.append(f"\n--- {when} ---\n{text}")
        if not node.texts:
            lines.append("(no failure details or captured output)")
    return "\n".join(lines) + "\n"


def _is_text(mime: str) -> bool:
    return mime.startswith("text/") or mime in ("application/json", "application/xml")


def build_uploads(
    res: CaseResult,
    status_name: str,
    mode: str,
    redactor: Redactor,
    max_bytes: int,
    note: Callable[[str], None],
) -> list[Upload]:
    """Everything to upload for one case. Oversized or unreadable files are skipped with a note."""
    if not wanted(mode, res):
        return []
    uploads: list[Upload] = []
    report = redactor.redact(failure_report(res, status_name)).encode("utf-8", "replace")
    if len(report) > max_bytes:
        note(f"case {res.case_id}: failure report is {len(report)} bytes (over the limit); skipped")
    else:
        uploads.append(Upload(f"testy-case-{res.case_id}.txt", report, "text/plain"))
    for node in res.nodes:
        for record in node.files:
            try:
                size = os.path.getsize(record.path)
                if size > max_bytes:
                    note(
                        f"attachment {record.name!r} is {size} bytes, over "
                        f"--testy-attach-max-mb; skipped"
                    )
                    continue
                with open(record.path, "rb") as handle:
                    data = handle.read()
            except OSError as exc:
                note(f"attachment {record.name!r} could not be read: {exc}")
                continue
            mime = guess_mime(record.name, record.mime)
            if _is_text(mime):
                with contextlib.suppress(UnicodeDecodeError):  # not really text: upload as is
                    data = redactor.redact(data.decode("utf-8")).encode("utf-8")
            uploads.append(Upload(record.name, data, mime))
    return uploads
