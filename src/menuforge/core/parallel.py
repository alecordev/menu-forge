"""Bounded parallel map for I/O-bound work."""

import itertools
import os
import threading
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait

from menuforge.errors import Cancelled


def default_workers() -> int:
    return min(32, (os.cpu_count() or 4) + 4)


def pmap[T, R](
    fn: Callable[[T], R],
    items: Iterable[T],
    *,
    workers: int,
    cancel: threading.Event | None = None,
) -> Iterator[R]:
    """Apply ``fn`` to ``items`` on a thread pool; yield results as they finish.

    Submission is windowed, so a generator over millions of files is consumed
    lazily instead of being materialised into futures up front. Order is not
    preserved. The first exception propagates and stops further submission.
    """
    iterator = iter(items)
    if workers <= 1:
        for item in iterator:
            if cancel is not None and cancel.is_set():
                raise Cancelled
            yield fn(item)
        return

    window = workers * 4
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="menuforge") as pool:
        pending: set[Future[R]] = {
            pool.submit(fn, item) for item in itertools.islice(iterator, window)
        }
        try:
            while pending:
                done, pending = wait(pending, return_when=FIRST_COMPLETED)
                if cancel is not None and cancel.is_set():
                    raise Cancelled
                for future in done:
                    yield future.result()
                for item in itertools.islice(iterator, len(done)):
                    pending.add(pool.submit(fn, item))
        finally:
            for future in pending:
                future.cancel()
