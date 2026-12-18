"""Worker-side recording of steps and user attachments (``testy.step`` / ``testy.attach``).

Records live on the running test item and are drained into each phase report's
``user_properties`` (JSON-friendly, so they cross the xdist worker -> controller boundary).
Only the controller ever talks to TestY.
"""

from __future__ import annotations

import logging
import mimetypes
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

logger = logging.getLogger("pytest_testy")

STEPS_PROPERTY = "testy_steps"
ATTACH_PROPERTY = "testy_attachments"
MARKER_NAME = "testy"
_ERROR_LIMIT = 500


@dataclass
class StepRecord:
    name: str
    index: int | None
    status: str  # passed | failed | skipped
    error: str | None = None

    def to_json(self) -> list[Any]:
        return [self.name, self.index, self.status, self.error]

    @classmethod
    def from_json(cls, raw: list[Any]) -> StepRecord:
        name, index, status, error = raw
        return cls(str(name), None if index is None else int(index), str(status), error)


@dataclass
class AttachRecord:
    path: str
    name: str
    mime: str | None
    temp: bool = False  # a copy we made from bytes; the controller deletes it after upload

    def to_json(self) -> list[Any]:
        return [self.path, self.name, self.mime, self.temp]

    @classmethod
    def from_json(cls, raw: list[Any]) -> AttachRecord:
        path, name, mime, temp = raw
        return cls(str(path), str(name), mime, bool(temp))


@dataclass
class ItemData:
    steps: list[StepRecord] = field(default_factory=list)
    attachments: list[AttachRecord] = field(default_factory=list)


ITEM_KEY: pytest.StashKey[ItemData] = pytest.StashKey()


class _State:
    current: pytest.Item | None = None
    attach_mode: str = "none"
    tmpdir: str | None = None
    tmp_owned: bool = False  # only the controller (the process that uploads) deletes the dir


state = _State()


def set_current(item: pytest.Item | None) -> None:
    state.current = item


def _data(item: pytest.Item) -> ItemData:
    if ITEM_KEY not in item.stash:
        item.stash[ITEM_KEY] = ItemData()
    return item.stash[ITEM_KEY]


def drain(item: pytest.Item) -> list[tuple[str, Any]]:
    """Move everything recorded since the last phase into ``user_properties`` entries."""
    data = item.stash.get(ITEM_KEY, None)
    if data is None:
        return []
    props: list[tuple[str, Any]] = []
    if data.steps:
        props.append((STEPS_PROPERTY, [s.to_json() for s in data.steps]))
    if data.attachments:
        props.append((ATTACH_PROPERTY, [a.to_json() for a in data.attachments]))
    data.steps.clear()
    data.attachments.clear()
    return props


def _linked(item: pytest.Item) -> bool:
    return item.get_closest_marker(MARKER_NAME) is not None


# -- steps ------------------------------------------------------------------------------
@contextmanager
def step(name: str | int, index: int | None = None) -> Iterator[None]:
    """Record a named step of the current test: ``with testy.step("Login"): ...``.

    ``testy.step(2)`` or ``testy.step("Login", index=2)`` also fix the 1-based position of the
    step in the TestY case. Exceptions propagate unchanged.
    """
    if isinstance(name, bool) or not isinstance(name, (str, int)):
        raise TypeError(f"step name must be a string or an index, got {name!r}")
    label = name if isinstance(name, str) else f"step {name}"
    if isinstance(name, int):
        if index is not None:
            raise TypeError("pass either testy.step(<index>) or testy.step(<name>, index=<n>)")
        index = name
    if not label.strip():
        raise ValueError("step name must not be empty")
    if index is not None and (isinstance(index, bool) or not isinstance(index, int) or index < 1):
        raise ValueError(f"step index is 1-based, got {index!r}")
    item = state.current
    status, error = "passed", None
    try:
        yield
    except BaseException as exc:
        skipped = isinstance(exc, (pytest.skip.Exception, pytest.xfail.Exception))
        status = "skipped" if skipped else "failed"
        error = f"{type(exc).__name__}: {exc}"[:_ERROR_LIMIT]
        raise
    finally:
        if item is not None:
            _data(item).steps.append(StepRecord(label.strip(), index, status, error))


# -- attachments ------------------------------------------------------------------------
def _tempdir() -> str:
    if state.tmpdir is None or not os.path.isdir(state.tmpdir):
        state.tmpdir = tempfile.mkdtemp(prefix="testy-attach-")
        state.tmp_owned = True
    return state.tmpdir


def ensure_tempdir() -> str:
    """The controller's temp dir (created on first use); handed to xdist workers."""
    return _tempdir()


def use_tempdir(path: str) -> None:
    """Workers write into the controller's directory and never delete it."""
    state.tmpdir, state.tmp_owned = path, False


def cleanup_tempdir() -> None:
    """Remove the whole directory (if this process owns it): nothing may outlive the session."""
    if state.tmpdir and state.tmp_owned:
        shutil.rmtree(state.tmpdir, ignore_errors=True)
    state.tmpdir, state.tmp_owned = None, False


def discard(record: AttachRecord) -> None:
    """Delete a temp copy (and its directory when it became empty)."""
    if not record.temp:
        return
    path = Path(record.path)
    try:
        path.unlink(missing_ok=True)
        path.parent.rmdir()
    except OSError:
        pass  # the directory still holds other files, or it is already gone


def attach(
    source: str | os.PathLike[str] | bytes | bytearray,
    name: str | None = None,
    mime: str | None = None,
) -> None:
    """Attach a file (path) or raw bytes to the current test's TestY result.

    Uploaded only when the case is reported and ``--testy-attach`` allows it (``failed``: only
    failed/broken cases, ``all``: every case); otherwise a silent no-op.
    """
    item = state.current
    if item is None or state.attach_mode == "none" or not _linked(item):
        return
    try:
        if isinstance(source, (bytes, bytearray)):
            label = name or "attachment" + (mimetypes.guess_extension(mime or "") or ".bin")
            fd, path = tempfile.mkstemp(dir=_tempdir(), suffix=Path(label).suffix)
            with os.fdopen(fd, "wb") as handle:
                handle.write(bytes(source))
            record = AttachRecord(path, label, mime, temp=True)
        else:
            file = Path(os.fspath(source))
            if not file.is_file():
                logger.warning("testy.attach: %s is not a file; skipped", file)
                return
            record = AttachRecord(str(file.resolve()), name or file.name, mime)
    except OSError as exc:
        logger.warning("testy.attach failed: %s", exc)
        return
    _data(item).attachments.append(record)
