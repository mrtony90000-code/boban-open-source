"""A finite in-memory PCM queue; no credentials, network, DB or implicit replay."""

import asyncio
import hashlib
import threading
from collections import deque

from .models import ExecutionDenied


class BoundedPcmFeed:
    def __init__(self, identity, *, maximum_ms=20_000):
        if not isinstance(identity, str) or not identity or not 1000 <= maximum_ms <= 60_000:
            raise ExecutionDenied("asr_stream_feed_bound")
        self.identity, self.maximum_ms = identity, maximum_ms
        self.maximum_bytes = maximum_ms * 32
        self._lock = threading.Lock()
        self._parts, self._pending, self._total = deque(), 0, 0
        self._closed = False
        self._sha = hashlib.sha256()

    @property
    def accepted_bytes(self):
        with self._lock:
            return self._total

    @property
    def sha256(self):
        with self._lock:
            return self._sha.hexdigest()

    def push(self, pcm):
        if not isinstance(pcm, bytes) or not pcm or len(pcm) % 2:
            raise ExecutionDenied("asr_stream_pcm_invalid")
        with self._lock:
            if self._closed or self._total + len(pcm) > self.maximum_bytes:
                raise ExecutionDenied("asr_stream_feed_closed_or_full")
            # At most eight seconds of unsent PCM; a slow supplier must not
            # backpressure the real recording or consume an ever-growing queue.
            if self._pending + len(pcm) > 256_000:
                raise ExecutionDenied("asr_stream_feed_backpressure")
            self._parts.append(pcm)
            self._pending += len(pcm)
            self._total += len(pcm)
            self._sha.update(pcm)
            if self._total == self.maximum_bytes:
                self._closed = True

    def close(self, *, discard_pending=False):
        with self._lock:
            self._closed = True
            if discard_pending:
                # Drop unsent preview only. Accepted-byte/hash history stays
                # intact; a failed/unknown paid window is never replayed.
                self._parts.clear()
                self._pending = 0

    async def packets(self, *, remaining):
        """Small bounded waits leave cancellation, owner stop and the receiver live."""
        pending = bytearray()
        while True:
            if remaining() <= 0:
                raise ExecutionDenied("run_deadline")
            with self._lock:
                part = self._parts.popleft() if self._parts else None
                if part is not None:
                    self._pending -= len(part)
                done = self._closed and not self._parts
            if part is not None:
                pending.extend(part)
            while len(pending) >= 6400:
                chunk = bytes(pending[:6400])
                del pending[:6400]
                yield chunk, done and not pending
            if done:
                if pending:
                    yield bytes(pending), True
                elif not part:
                    # A final empty packet closes an exactly aligned live stream.
                    yield b"", True
                break
            if part is None:
                await asyncio.sleep(0.02)
