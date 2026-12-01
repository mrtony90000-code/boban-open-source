"""陪跑页的「门铃」（SSE）。

建议状态一写入（新卡、卡片改版、主卡换了、建议暂停/恢复……），本进程就按场次「按一下门铃」；
页面开着一条 ``GET /api/entertainment/live/{sid}/doorbell``（text/event-stream），收到后立刻
拉一次原来的轮询接口。门铃只说「有新内容」和两个版本号，不带卡片内容；内容仍然只走轮询，
所以门铃断了、被关掉、或者连接数满了，页面照常每 1.5 秒轮询，只是慢一点。

部署要点：

- 卡片在哪个进程里写，门铃就在哪个进程里按。陪跑在工作进程上时，页面通过已有的直连前缀
  ``/api/entertainment/live/w/wN/<sid>/doorbell`` 连到那个工作进程（Caddy 不用改：前缀已经
  直连，``flush_interval -1`` 已设）。中控不转发门铃：本场不在中控上时回 404，页面只轮询。
- 每条连接最多 ``STREAM_SECONDS`` 秒（默认 20 秒）就由服务端正常结束，页面马上重连。这样
  发布挂维护门之后 30 秒的排空检查（deploy_core.wait_for_zero）和 uvicorn 停机都不会被长连接
  拖住；重连的开销（每场每 20 秒一次很小的请求）远小于 1.5 秒一次的轮询。
- 心跳（SSE 注释行）每 ``PING_SECONDS`` 秒一次，顺带核对本场仍在进行、仍归本进程。
- 每个进程最多 ``MAX_STREAMS`` 条、每场最多 ``MAX_PER_SESSION`` 条；超了回 429，页面退避重试。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import signal
import threading
from collections.abc import Callable

STREAM_SECONDS = 20.0
PING_SECONDS = 8.0
# Rings closer together than this are sent as one (a round often saves twice in a row).
SETTLE_SECONDS = 0.08
# About 100 concurrent sessions in total (capacity plan), a page or two each; the workers hold
# 15 each. The controller alone (workers off) must still fit all of them.
MAX_STREAMS = 400
MAX_PER_SESSION = 6
# Last fingerprint per session, kept across the reconnect gap (else the first bookkeeping save
# after every 20 s reconnect would ring); bounded, the oldest go first.
SEEN_KEEP = 2048
# What the page shows from the advice state: a change here is worth a ring.
VISIBLE_KEYS = (
    "reply_version",
    "active_advice",
    "active_cards",
    "recent_cards",
    # Not "status": every round flips it running → waiting, and the page needs nothing from
    # that sooner than its next poll (review of this PR: two extra reads per round).
    "paused",
    "enabled",
)


def enabled(settings) -> bool:
    """Switch ``live_doorbell_enabled`` (default on); off: 404, the page only polls."""
    return (settings or {}).get("live_doorbell_enabled", True) is not False


def stream_seconds(settings) -> float:
    """``live_doorbell_stream_seconds``, 5–25 (must end well inside the 30 s release drain)."""
    try:
        value = float((settings or {}).get("live_doorbell_stream_seconds", STREAM_SECONDS))
    except (TypeError, ValueError):
        return STREAM_SECONDS
    return value if 5 <= value <= 25 else STREAM_SECONDS


def versions(state) -> dict:
    """The two numbers a page compares with what it already has."""
    state = state or {}
    return {
        "v": int(state.get("version") or 0),
        "rv": int(state.get("reply_version") or 0),
    }


def fingerprint(state) -> str:
    block = {key: state.get(key) for key in VISIBLE_KEYS}
    raw = json.dumps(block, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


class Full(Exception):
    """Too many open doorbells (this process, or this session)."""


class Subscription:
    def __init__(self, bell: Doorbell, key, loop: asyncio.AbstractEventLoop):
        self.bell, self.key, self.loop = bell, key, loop
        self.event = asyncio.Event()
        self.info: dict | None = None
        self.closed = False

    def _wake(self, info):
        # On the subscription's own loop (call_soon_threadsafe from ring()).
        self.info = info
        self.event.set()

    async def wait(self, timeout: float) -> dict | None:
        """The latest ring since the last call, or None after ``timeout`` seconds."""
        if not self.event.is_set():
            try:
                await asyncio.wait_for(self.event.wait(), timeout)
            except TimeoutError:
                return None
        # Let a burst of saves settle into one ring.
        await asyncio.sleep(SETTLE_SECONDS)
        self.event.clear()
        info, self.info = self.info, None
        return info

    def close(self):
        if not self.closed:
            self.closed = True
            self.bell._drop(self)


class Doorbell:
    """Process-wide: (owner, sid) → open subscriptions. ``ring`` is safe from any thread."""

    def __init__(self, *, max_streams=MAX_STREAMS, max_per_session=MAX_PER_SESSION):
        self.max_streams, self.max_per_session = max_streams, max_per_session
        self._lock = threading.Lock()
        self._subs: dict[tuple[str, str], set[Subscription]] = {}
        self._seen: dict[tuple[str, str], str] = {}
        self.streams = 0
        self.rings = 0
        # Set when the process is stopping: every stream says bye at once (see watch_shutdown).
        self.closing = False

    def open(self, owner: str, sid: str) -> Subscription:
        loop = asyncio.get_running_loop()
        key = (owner, sid)
        with self._lock:
            subs = self._subs.get(key, set())
            if (
                self.closing
                or self.streams >= self.max_streams
                or len(subs) >= self.max_per_session
            ):
                raise Full()
            sub = Subscription(self, key, loop)
            subs.add(sub)
            self._subs[key] = subs
            self.streams += 1
        return sub

    def _drop(self, sub: Subscription):
        with self._lock:
            subs = self._subs.get(sub.key)
            if subs and sub in subs:
                subs.discard(sub)
                self.streams -= 1
                if not subs:
                    self._subs.pop(sub.key, None)

    def saved(self, owner: str, state: dict):
        """Called after an advice state is written. Rings only when something the page shows
        changed (most saves are round bookkeeping) and only when a page is listening."""
        sid = (state or {}).get("session_id")
        if not owner or not sid:
            return
        key = (owner, sid)
        if key not in self._subs:  # unlocked peek: no page listening, nothing to do
            return
        mark = fingerprint(state)
        with self._lock:
            if self._seen.get(key) == mark:
                return
            self._seen.pop(key, None)
            self._seen[key] = mark
            while len(self._seen) > SEEN_KEEP:
                self._seen.pop(next(iter(self._seen)))
        self.ring(owner, sid, versions(state))

    def ring(self, owner: str, sid: str, info: dict | None = None):
        info = dict(info or {})
        with self._lock:
            subs = list(self._subs.get((owner, sid), ()))
            if subs:
                self.rings += 1
        for sub in subs:
            try:
                sub.loop.call_soon_threadsafe(sub._wake, info)
            except RuntimeError:  # that loop is closed (process stopping, tests)
                sub.close()

    def close_all(self):
        """The process is stopping: wake every stream so it ends now (on the loop thread)."""
        self.closing = True
        with self._lock:
            subs = [sub for group in self._subs.values() for sub in group]
        for sub in subs:
            try:
                sub.loop.call_soon_threadsafe(sub._wake, {})
            except RuntimeError:
                sub.close()

    def stats(self) -> dict:
        with self._lock:
            return {"streams": self.streams, "sessions": len(self._subs), "rings": self.rings}


DOORBELL = Doorbell()


def response(sub: Subscription, body, **kwargs):
    """The event-stream response. The subscription is released when the response ends however
    it ends: a request cancelled before the body's first step (client gone while the headers
    were being sent, a workspace reset) never runs the body's ``finally`` (the slot
    then leaked until the process restarted)."""
    from starlette.responses import StreamingResponse

    class _Doorbell(StreamingResponse):
        async def __call__(self, scope, receive, send):
            try:
                await super().__call__(scope, receive, send)
            finally:
                try:
                    await body.aclose()
                finally:
                    sub.close()

    return _Doorbell(body, **kwargs)


def watch_shutdown(bell: Doorbell | None = None) -> bool:
    """Call once in the app's startup. uvicorn waits for open responses before it stops (and
    only then runs the app's shutdown), so a doorbell would hold a restart for up to
    STREAM_SECONDS. uvicorn has installed its own SIGTERM/SIGINT handler by the time the app
    starts: wrap it so that a stop first tells every stream to say bye. Nothing is installed
    outside uvicorn (tests, other servers); the wrapper only schedules work on the loop (a
    signal handler must not take the bell's lock)."""
    bell = bell or DOORBELL
    if threading.current_thread() is not threading.main_thread():
        return False
    loop = asyncio.get_running_loop()
    installed = False
    for number in (signal.SIGTERM, signal.SIGINT):
        previous = signal.getsignal(number)
        owner = getattr(previous, "__self__", None)
        if not callable(previous) or not type(owner).__module__.startswith("uvicorn"):
            continue

        def handler(signum, frame, previous=previous):
            bell.closing = True
            try:
                loop.call_soon_threadsafe(bell.close_all)
            except RuntimeError:
                pass
            previous(signum, frame)

        signal.signal(number, handler)
        installed = True
    return installed


def admit(live, owner: str, sid: str, *, worker_role: bool, bell: Doorbell | None = None):
    """(term, subscription) for a page allowed to listen here, else a plain ServiceError (the
    page then only polls). ``term``: the worker's assignment term (None on the controller)."""
    from .live import ACTIVE
    from .service import ServiceError

    if not enabled(live.settings):
        raise ServiceError("live_doorbell_off", "实时提醒已关闭，页面会自动刷新。", 404)
    value = live.require(owner, sid)
    if value.get("status") not in ACTIVE:
        raise ServiceError("live_doorbell_inactive", "这一场已经结束。", 404)
    term = None
    if worker_role:
        term = live.worker_terms.get((owner, sid))
        if term is None:
            raise ServiceError("live_doorbell_elsewhere", "页面会自动刷新。", 404)
    elif live.workers is not None:
        # The cards of a session a worker runs are written there: the controller never rings.
        try:
            worker, _ = live.workers.route(sid)
        except Exception:  # noqa: BLE001 - unknown: let the page poll
            worker = True
        if worker is not None:
            raise ServiceError("live_doorbell_elsewhere", "页面会自动刷新。", 404)
    try:
        sub = (bell or DOORBELL).open(owner, sid)
    except Full:
        raise ServiceError("live_doorbell_busy", "页面会自动刷新。", 429) from None
    return term, sub


def sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode()


async def stream(
    sub: Subscription,
    *,
    first: dict,
    still_mine: Callable[[], str | None],
    seconds: float,
    ping: float | None = None,
    clock=None,
):
    """The event stream of one page connection.

    ``first``: the versions as of now (the page reads at once if it is behind: it may have
    missed a ring while reconnecting). ``still_mine()``: None while the session runs here,
    otherwise the reason it ended (sent as ``end``; the page stops reconnecting until a poll
    shows a running session again).
    """
    loop = asyncio.get_running_loop()
    clock = clock or loop.time
    ping = PING_SECONDS if ping is None else ping
    deadline = clock() + seconds
    try:
        # retry: EventSource-style hint; our page uses fetch and its own back-off.
        yield b"retry: 3000\n" + sse("ready", first)
        while True:
            left = deadline - clock()
            if left <= 0:
                yield sse("bye", {"reason": "rotate"})
                return
            info = await sub.wait(min(ping, left))
            if sub.bell.closing:
                yield sse("bye", {"reason": "restart"})
                return
            if info is not None:
                yield sse("ring", info)
                continue
            reason = still_mine()
            if reason:
                yield sse("end", {"reason": reason})
                return
            yield b": ping\n\n"
    finally:
        sub.close()
