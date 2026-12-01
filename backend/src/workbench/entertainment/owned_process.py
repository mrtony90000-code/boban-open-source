"""Register subprocess ownership before spawn and retain it until pipes and exit drain."""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager, contextmanager

from .workspace_reset import (
    WorkspaceResetError,
    bind_lease,
    capture_lease,
    check_lease,
    current_lease,
)


@asynccontextmanager
async def owned_process(store, *args, kind="subprocess", **options):
    process = None
    opening = None
    stopped = threading.Event()
    finished = threading.Event()

    def stop():
        stopped.set()
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass

    handle = None
    if store is not None:
        lease = check_lease(store)
        handle = store.registry.track_resource(lease, kind=kind, stop=stop, done=finished.is_set)

    async def drain():
        nonlocal process
        try:
            if opening is not None and process is None:
                process = await opening
            stop()
            if process is not None:
                try:
                    await process.communicate()
                except RuntimeError:
                    # An owner reader interrupted by cancellation may still be waiting on
                    # one of the pipes; asyncio then refuses a second reader. The child
                    # was killed above, so confirm its real exit without competing for
                    # the pipe instead of leaving a dead process registered forever.
                    await process.wait()
        finally:
            # A failed spawn owns no child. An unconfirmed exit stays registered.
            if process is None or process.returncode is not None:
                finished.set()
                if handle is not None:
                    handle.release()

    async def open_checked():
        # A queued spawn must recheck after it actually gets CPU time.
        if stopped.is_set():
            raise asyncio.CancelledError
        if store is not None:
            check_lease(store, lease)
        return await asyncio.create_subprocess_exec(*args, **options)

    try:
        opening = asyncio.create_task(open_checked())
        process = await asyncio.shield(opening)
        if stopped.is_set():
            stop()
            raise asyncio.CancelledError
        yield process
    finally:
        # Repeated cancellation cannot discard the actual spawn/exit lifecycle.
        cleanup = asyncio.create_task(drain())
        cleanup.add_done_callback(lambda task: task.exception() if not task.cancelled() else None)
        await asyncio.shield(cleanup)


@contextmanager
def shutdown_lease(store, owner):
    """Normal lifecycle entry can capture once; expired/reset work never upgrades itself."""
    current = current_lease()
    try:
        lease = current if current is not None else capture_lease(store, owner)
        if lease.owner != owner:
            yield False
            return
        check_lease(store, lease)
    except WorkspaceResetError:
        yield False
        return
    with bind_lease(lease):
        yield True
