"""Explicit cancellable resolver port; legacy three-argument fixtures remain supported."""

import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

from workbench.media.types import MediaError


@dataclass(frozen=True)
class Resolution:
    addresses: tuple[str, ...]
    expires_monotonic: float

    def require_current(self, now):
        if not math.isfinite(self.expires_monotonic) or now >= self.expires_monotonic:
            raise MediaError("dns_resolution_expired")


class DeadlineResolver(ABC):
    """Nominal port: never probe capability by swallowing a resolver's TypeError."""

    # Expiry and caller checks must share this exact clock callable/domain. Controlled
    # subclasses may declare a fixture clock; GoogleDoH uses the actual monotonic clock.
    clock = staticmethod(time.monotonic)

    @abstractmethod
    def resolve(self, host, port, timeout, *, cancelled=None) -> Resolution:
        raise NotImplementedError
