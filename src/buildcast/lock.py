"""A lock that keeps two data updates from running at the same time."""

import fcntl
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

LOCK_PATH = Path("data/update.lock")


@contextmanager
def update_lock(path: Path = LOCK_PATH) -> Iterator[None]:
    """Hold the lock while a data update runs, or exit if another update holds it.

    The operating system releases the lock when the process ends, even if it is killed. The file
    itself stays: only the lock on it counts.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another data update is running. Wait until it ends.") from None
        yield
