"""Per-media-execution resource receipts; no global enumeration or cleanup.

Registration happens in the creating thread's explicit context. Child-thread
exit probes capture their exact object; ContextVar propagation is not assumed.
"""

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock

PROTOCOL = "media-ownership-v1"
_CURRENT = ContextVar("workbench_owned_media", default=None)


@dataclass
class OwnedResource:
    kind: str
    value: object = field(repr=False)
    probe: Callable[[], bool] | None = field(default=None, repr=False)
    confirmed_closed: bool = False

    def refresh(self):
        if not self.confirmed_closed and self.probe is not None:
            try:
                self.confirmed_closed = self.probe() is True
            except Exception:
                pass
        return self.confirmed_closed

    def reclaim(self):
        """Drop the heavyweight object after closure has been proven.

        The receipt itself remains in ``MediaOwnership.resources`` so the
        execution audit retains its registration count and resource kind.  A
        failed or still-running resource keeps both the object and its probe;
        callers must never use this helper as a best-effort close.
        """
        if self.confirmed_closed:
            self.value = None
            self.probe = None


@dataclass(frozen=True)
class ResourceSnapshot:
    contract: str
    registered: int
    unresolved_kinds: tuple[str, ...]
    unsupported_ports: tuple[str, ...]
    participants: tuple[str, ...]
    closed: bool


class MediaOwnership:
    def __init__(self):
        self.resources: list[OwnedResource] = []
        self.participants: set[str] = set()
        self.unsupported: set[str] = set()
        self.lock = Lock()

    @contextmanager
    def activated(self):
        token = _CURRENT.set(self)
        try:
            yield self
        finally:
            _CURRENT.reset(token)

    def snapshot(self, *, require_capture=False):
        with self.lock:
            pending = tuple(sorted({item.kind for item in self.resources if not item.refresh()}))
            supported = not self.unsupported and (
                not require_capture or "capture_service" in self.participants
            )
            return ResourceSnapshot(
                PROTOCOL,
                len(self.resources),
                pending,
                tuple(sorted(self.unsupported)),
                tuple(sorted(self.participants)),
                supported and not pending,
            )


def participate(name):
    owner = _CURRENT.get()
    if owner is not None:
        with owner.lock:
            owner.participants.add(name)


def require_supported(port, name):
    owner = _CURRENT.get()
    if owner is not None and getattr(port, "media_ownership_protocol", None) != PROTOCOL:
        with owner.lock:
            owner.unsupported.add(name)


def register(value, kind, probe=None):
    owner = _CURRENT.get()
    if owner is None:
        return None
    receipt = OwnedResource(kind, value, probe)
    with owner.lock:
        owner.resources.append(receipt)
    return receipt


def register_thread(thread, kind):
    def joined():
        if thread.ident is None:
            return False
        thread.join(timeout=0)
        return not thread.is_alive()

    return register(thread, kind, joined)


def register_process(child):
    def reaped():
        if child.poll() is None:
            return False
        child.wait(timeout=0)
        return True

    return register(child, "decoder_process", reaped)


def register_pipe(pipe):
    return register(pipe, "decoder_pipe", lambda: pipe.closed is True)


def close_resource(value, receipt=None):
    value.close()  # successful return is the port's close acknowledgement
    if receipt is not None:
        receipt.confirmed_closed = True
        receipt.reclaim()


def reclaim_resource(receipt):
    """Release a proven-closed resource while preserving its audit receipt."""
    if receipt is not None:
        receipt.reclaim()
