"""Live-room interface. Nothing here connects anywhere.

A provider implements:

* ``resolve(account) -> room``: the account's current room, or a room with another status;
* ``events(room, stop)``: async iterator of chat / gift / like / enter events;
* ``capture(room, stop, media_dir)``: async iterator of media connection updates.

demo.py is a complete synthetic implementation; tikhub_live.py connects to real Douyin rooms.
"""

import asyncio
import contextvars
import inspect
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from .providers import ProviderError

PREPARED_EVENTS_SECONDS = 45.0


class LiveStopped(Exception):
    pass


def stamp():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


KS_START_LOOKUP = contextvars.ContextVar("ks_start_lookup", default=False)


@contextmanager
def start_lookup():
    token = KS_START_LOOKUP.set(True)
    try:
        yield
    finally:
        KS_START_LOOKUP.reset(token)


def _expires(url):
    """Signature expiry of a CDN play address. Seen on real rooms: ``expire`` in decimal
    or hexadecimal seconds, or ``t`` (with ``k``) in decimal seconds."""
    try:
        query = parse_qs(urlsplit(url or "").query)
    except ValueError:
        return None
    for key in ("expire", "t"):
        raw = (query.get(key) or [""])[0]
        if re.fullmatch(r"\d{9,11}", raw):
            seconds = int(raw)
        elif re.fullmatch(r"[0-9a-fA-F]{8}", raw):
            seconds = int(raw, 16)
        else:
            continue
        if 1_600_000_000 <= seconds <= 4_000_000_000:
            return datetime.fromtimestamp(seconds, UTC).isoformat()
    return None


async def until_stopped(awaitable, stop):
    """Cancel a child task promptly when its owning session stops."""
    if stop.is_set():
        if inspect.iscoroutine(awaitable):
            awaitable.close()
        raise LiveStopped
    task, stopped = asyncio.ensure_future(awaitable), asyncio.create_task(stop.wait())
    try:
        done, _ = await asyncio.wait({task, stopped}, return_when=asyncio.FIRST_COMPLETED)
        if task in done:
            return task.result()
        raise LiveStopped
    finally:
        for current in (task, stopped):
            if not current.done():
                current.cancel()
        await asyncio.gather(task, stopped, return_exceptions=True)


class LiveProviders:
    # None: every platform; otherwise the platforms with interaction events.
    event_platforms = None

    def __init__(self, settings, private_root, store=None):
        self.settings, self.private_root, self.store = settings, private_root, store

    async def resolve(self, account):
        raise ProviderError("live_not_connected")

    async def events(self, room, stop):
        raise ProviderError("live_not_connected")
        yield  # pragma: no cover - makes this an async generator

    async def capture(self, room, stop, media_dir):
        raise ProviderError("live_not_connected")
        yield  # pragma: no cover - makes this an async generator


def connector(settings, private_root, store=None):
    """The live provider the settings ask for: nothing is connected unless it is turned on."""
    name = settings.get("live_connector", "none")
    if name == "tikhub":
        from .tikhub_live import TikHubLiveProviders

        return TikHubLiveProviders(settings, private_root, store=store)
    if name != "none":
        raise ValueError('live_connector must be "none" or "tikhub"')
    return LiveProviders(settings, private_root, store=store)
