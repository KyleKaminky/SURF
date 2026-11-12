"""Cooperative, per-user ownership across SURF receiver entry points."""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class ReceiverBusyError(RuntimeError):
    """Another SURF operation holds the receiver lease."""


@contextmanager
def receiver_lease(path: Path | None = None) -> Iterator[int]:
    path = path or Path(
        os.environ.get("SURF_RECEIVER_LOCK_PATH", Path.home() / ".surf" / "receiver.lock")
    )
    path = path.expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Never unlink a flock file: a second inode would allow a second owner.
    with path.open("a+b") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ReceiverBusyError(
                "receiver busy: another SURF operation owns the receiver"
            ) from exc
        # Closing the last reference releases flock. A probe can inherit the
        # descriptor to keep ownership until it exits even if reaping is delayed.
        yield handle.fileno()
