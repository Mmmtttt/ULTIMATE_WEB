"""Cross-process serialization for desktop services sharing startup files."""

import os
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def startup_lock(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Closing the descriptor also releases the lock after abnormal termination.
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield
