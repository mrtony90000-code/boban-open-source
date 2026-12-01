"""Scoped input-stop observations; no URL, arbitrary exception text or business imports."""

import threading
from dataclasses import dataclass
from datetime import datetime

from .types import MediaError


class InputAuthorizationError(MediaError):
    """A trusted capture port denied this read (not a transport exception)."""


class InputLocatorExpired(InputAuthorizationError):
    def __init__(self):
        super().__init__("capture_locator_expired")


class PlannedInputStop(MediaError):
    """Only an InputTermination with a validated first stop may issue this signal."""

    def __init__(self, observation):
        self.observation = observation
        super().__init__("planned_input_stop")


@dataclass(frozen=True)
class LocatorInputPlan:
    connection_id: str
    route_epoch: int
    generation: int
    clock_epoch: str
    expires_at: datetime
    origin_utc: datetime
    origin_mono_ns: int
    origin_mono_end_ns: int
    deadline_mono_ns: int

    def __post_init__(self):
        if (
            any(
                type(value) is not int
                for value in (
                    self.route_epoch,
                    self.generation,
                    self.origin_mono_ns,
                    self.origin_mono_end_ns,
                    self.deadline_mono_ns,
                )
            )
            or not self.connection_id
            or not self.clock_epoch
            or self.route_epoch < 1
            or self.generation < 1
            or self.expires_at.tzinfo is None
            or self.origin_utc.tzinfo is None
            or self.expires_at <= self.origin_utc
            or not 0 <= self.origin_mono_ns <= self.origin_mono_end_ns
            or self.deadline_mono_ns
            != self.origin_mono_ns
            + round((self.expires_at - self.origin_utc).total_seconds() * 1_000_000_000)
        ):
            raise MediaError("invalid_input_stop_plan")


class InputTermination:
    """First observed input ending, latched before abort, never synthesized during drain.

    Real errors remain errors even if an owned close raced them. The first event is
    retained for diagnosis; ``error_observed`` prevents a planned event masking one.
    authorize_expired checks the current owner/fence while allowing only TTL expiry.
    """

    def __init__(self, plan, *, clock, wall_clock, authorize_expired):
        self.plan = plan
        self.clock, self.wall_clock = clock, wall_clock
        self.authorize_expired = authorize_expired
        self._lock = threading.Lock()
        self._first = None
        self._error_observed = False

    def observe(self, kind, trigger, *, error=False):
        if kind not in (
            "locator_expired",
            "natural_eof",
            "media_error",
            "authorization_denied",
            "cancelled",
        ) or trigger not in (
            "read_timeout",
            "network_timer",
            "network_check",
            "source_authorization",
            "transport_return",
        ):
            raise MediaError("invalid_input_stop_observation")
        with self._lock:
            self._error_observed |= error
            if self._first is None:
                self._first = {
                    "kind": kind,
                    "trigger": trigger,
                    "observed_at": self.wall_clock().isoformat(),
                    "monotonic_ns": round(self.clock() * 1_000_000_000),
                }
            return self.snapshot_locked()

    def expire(self, trigger):
        # Stopping input needs no new permission. In particular, the network timer
        # must not wait for a DB read before aborting its owned blocked socket.
        # The reader reauthorizes before converting this observation into soft drain.
        now, mono = self.wall_clock(), round(self.clock() * 1_000_000_000)
        if now < self.plan.expires_at or mono < self.plan.deadline_mono_ns:
            return False  # Clock disagreement is not proof of a planned boundary.
        with self._lock:
            if self._first is None:
                self._first = {
                    "kind": "locator_expired",
                    "trigger": trigger,
                    "observed_at": now.isoformat(),
                    "monotonic_ns": mono,
                }
            return self._first["kind"] == "locator_expired" and not self._error_observed

    def mark_error(self):
        """A timer failure must be latched even if its clock port itself failed."""
        with self._lock:
            self._error_observed = True

    def snapshot_locked(self):
        from dataclasses import asdict

        plan = asdict(self.plan)
        plan["expires_at"] = self.plan.expires_at.isoformat()
        plan["origin_utc"] = self.plan.origin_utc.isoformat()
        return {
            "contract": "input-termination-v1",
            "plan": plan,
            "first": dict(self._first) if self._first is not None else None,
            "error_observed": self._error_observed,
        }

    def snapshot(self):
        with self._lock:
            return self.snapshot_locked()

    def planned(self):
        with self._lock:
            return (
                self._first is not None
                and self._first["kind"] == "locator_expired"
                and not self._error_observed
            )

    def raise_planned(self):
        if self.planned():
            try:
                self.authorize_expired()
            except Exception as exc:
                self.mark_error()
                try:
                    self.observe("authorization_denied", "source_authorization", error=True)
                except Exception:
                    pass  # A broken clock cannot suppress the authorization hard stop.
                if isinstance(exc, InputAuthorizationError):
                    raise
                raise InputAuthorizationError("capture_source_authorization_failed") from exc
            if self.planned():
                raise PlannedInputStop(self.snapshot())
