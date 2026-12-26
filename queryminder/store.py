"""File I/O for the to-do Markdown file: encoding-preserving reads, atomic
writes with retry (OneDrive/Obsidian may briefly lock the file), and a cheap
change signature used for polling."""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

Signature = tuple[int, int]  # (mtime_ns, size)

LOCK_WAIT = 8.0  # s to wait for another device's lock before giving up
LOCK_STALE = 5.0  # s a lock must sit unchanged before it counts as abandoned (a save takes ms)


class ChangedElsewhere(OSError):
    """The file kept changing while we tried to save."""


@dataclass(frozen=True)
class Snapshot:
    text: str  # normalized to "\n"
    signature: Signature | None


class TodoFile:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        self._newline = "\n"
        self._bom = False

    def signature(self) -> Signature | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def read(self) -> Snapshot:
        before = self.signature()  # taken first: a change during the read is seen by the next poll
        raw = self._retry(self.path.read_bytes)
        self._bom = raw.startswith(b"\xef\xbb\xbf")
        decoded = raw.decode("utf-8-sig")
        self._newline = "\r\n" if "\r\n" in decoded else "\n"
        return Snapshot(decoded.replace("\r\n", "\n"), before)

    def write(self, text: str, guard: Callable[[], bool] | None = None) -> Snapshot | None:
        """Atomic write. ``guard`` runs right before the file is replaced; if it returns
        False nothing is written and the result is None."""
        target = Path(os.path.realpath(self.path)) if self.path.is_symlink() else self.path
        data = text.replace("\n", self._newline).encode("utf-8")
        if self._bom:
            data = b"\xef\xbb\xbf" + data
        fd, tmp = tempfile.mkstemp(prefix=".queryminder-", suffix=".tmp", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            if os.name != "nt" and target.exists():
                with contextlib.suppress(OSError):
                    shutil.copymode(target, tmp)  # mkstemp files are private to the user
            if guard is not None and not guard():
                os.unlink(tmp)
                return None
            self._retry(lambda: os.replace(tmp, target))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return Snapshot(text, self.signature())

    def update(self, edit: Callable[[str], str]) -> Snapshot:
        """Read the *current* file, apply ``edit`` and write it back.

        A lock file keeps other devices running this app out meanwhile. Programs that
        don't know the lock (Obsidian) are covered by checking that the file is unchanged
        right before replacing it, and starting over if not. ``edit`` may therefore run
        more than once.
        """
        with self._lock() as still_ours:
            for _ in range(5):
                current = self.read()
                new_text = edit(current.text)
                if new_text == current.text:
                    return current
                saved = self.write(
                    new_text, guard=lambda: still_ours() and self.signature() == current.signature
                )
                if saved is not None:
                    return saved
                if not still_ours():
                    break
        raise ChangedElsewhere("the file is being changed elsewhere, try again")

    @contextlib.contextmanager
    def _lock(self):
        """Exclusive-create lock file next to the to-do file (works over SMB, unlike flock).
        A lock left behind by a crash is removed once it sat unchanged for LOCK_STALE
        seconds, measured on our own clock because the NAS clock may differ."""
        lock = self.path.with_name(f".{self.path.name}.lock")
        token = uuid.uuid4().hex.encode()
        deadline = time.monotonic() + LOCK_WAIT
        seen: tuple[bytes, float] | None = None

        def holder() -> bytes | None:
            try:
                return lock.read_bytes()
            except OSError:
                return None

        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(token)
                break
            except (FileExistsError, PermissionError):  # Windows: PermissionError while being deleted
                now, other = time.monotonic(), holder()
                if other is not None:
                    if seen is None or seen[0] != other:
                        seen = (other, now)
                    elif now - seen[1] > LOCK_STALE:
                        seen = None
                        with contextlib.suppress(OSError):
                            lock.unlink()
                        continue
                if now > deadline:
                    raise ChangedElsewhere("another device is saving, or the folder is read-only")
                time.sleep(0.05)
        try:
            yield lambda: holder() == token
        finally:
            if holder() == token:
                with contextlib.suppress(OSError):
                    self._retry(lock.unlink)

    @staticmethod
    def _retry(fn, attempts: int = 8, delay: float = 0.1):
        for i in range(attempts):
            try:
                return fn()
            except PermissionError:
                if i == attempts - 1:
                    raise
                time.sleep(delay * (i + 1))


# --------------------------------------------------------------------------- choosing a file

NEW, EMPTY, OK, INCOMPLETE = "new", "empty", "ok", "incomplete"


def inspect_file(path: str | os.PathLike[str]) -> str:
    """``new`` (doesn't exist), ``empty``, ``ok`` (has Today + Done) or ``incomplete``."""
    from . import model

    p = Path(path)
    if not p.exists():
        return NEW
    text = p.read_bytes().decode("utf-8-sig")
    if not text.strip():
        return EMPTY
    return OK if model.has_section(text, model.TODAY) and model.has_section(text, model.DONE) else INCOMPLETE


def initialise_file(path: str | os.PathLike[str]) -> None:
    """Create a new file (or fill an empty one) with the Today / Rest / Done sections."""
    from . import model

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    TodoFile(p).write(model.NEW_FILE_TEMPLATE)


def add_missing_sections(path: str | os.PathLike[str]) -> None:
    """Append the missing Today / Done sections to an existing file; nothing else changes."""
    from . import model

    TodoFile(path).update(model.ensure_sections)
