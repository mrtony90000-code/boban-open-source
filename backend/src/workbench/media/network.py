"""Direct, pinned public HTTP(S); redirects and DNS are checked at every hop."""

import http.client
import ipaddress
import math
import queue
import re
import socket
import ssl
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

from workbench.media.input_stop import (
    InputAuthorizationError,
    InputLocatorExpired,
    PlannedInputStop,
)
from workbench.media.observations import ReceivedChunk, receipt_anchor
from workbench.media.ownership import (
    close_resource,
    reclaim_resource,
    register,
    register_thread,
    require_supported,
)
from workbench.media.resolution import DeadlineResolver, Resolution
from workbench.media.transfer_evidence import add_seconds, elapsed, stamp
from workbench.media.types import MediaError, MediaLimits, SourceLocator

_dns_slots = threading.BoundedSemaphore(4)
_MAX_CONNECT_ADDRESSES = 4


def public_ip(value: str) -> str:
    try:
        address = ipaddress.ip_address(value)
        if "%" in value:
            raise MediaError("scoped_address_rejected")
        mapped = getattr(address, "ipv4_mapped", None)
        six_to_four = getattr(address, "sixtofour", None)
        teredo = getattr(address, "teredo", None)
        nat64 = isinstance(address, ipaddress.IPv6Address) and (
            address in ipaddress.ip_network("64:ff9b::/96")
            or address in ipaddress.ip_network("64:ff9b:1::/48")
        )
        if (
            not address.is_global
            or address.is_multicast
            or nat64
            or (mapped and not mapped.is_global)
            or (six_to_four and not six_to_four.is_global)
            or (teredo and any(not part.is_global for part in teredo))
        ):
            raise MediaError("non_public_address")
        return str(address)
    except ValueError:
        raise MediaError("invalid_address") from None


def resolve_public(host: str, port: int, timeout: float, *, cancelled=None) -> tuple[str, ...]:
    """Bounded caller wait and at most four outstanding OS resolver calls."""
    if not _dns_slots.acquire(blocking=False):
        raise MediaError("resolver_busy")
    result = queue.Queue(maxsize=1)

    def work():
        try:
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            result.put(tuple(dict.fromkeys(row[4][0] for row in addresses)))
        except Exception:
            result.put(None)
        finally:
            _dns_slots.release()

    resolver_thread = threading.Thread(target=work, daemon=True)
    resolver_receipt = register_thread(resolver_thread, "media_dns_resolver")
    resolver_thread.start()
    deadline = time.monotonic() + timeout
    while True:
        if cancelled is not None and cancelled.is_set():
            raise MediaError("cancelled")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise MediaError("dns_timeout")
        try:
            addresses = result.get(timeout=min(0.05, remaining))
            break
        except queue.Empty:
            continue
    # The result (including a bounded failure sentinel) is published only after
    # the worker has put its answer; retain the receipt but release the finished
    # thread object from the owner.
    resolver_thread.join(timeout=0)
    if not resolver_thread.is_alive() and resolver_receipt is not None:
        resolver_receipt.confirmed_closed = True
        reclaim_resource(resolver_receipt)
    if not addresses:
        raise MediaError("dns_failed")
    return tuple(public_ip(address) for address in addresses)


@dataclass(frozen=True)
class Origin:
    scheme: str
    host: str
    port: int
    target: str = field(repr=False)


@dataclass(frozen=True)
class RejectedOrigin:
    scheme: str
    hostname: str
    port: int


@dataclass(frozen=True)
class OriginRejection:
    stage: str
    hop: int
    http_status: int | None
    origin: RejectedOrigin
    request_origin: RejectedOrigin | None
    selected_public_address: str | None
    connected_public_peer: str | None
    target_matches_selected_address: bool
    target_matches_connected_peer: bool
    target_in_dns_answers: bool


def _safe_origin(url):
    # Diagnostic only: no path, query, userinfo, header or arbitrary error text.
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if (
            parsed.scheme not in ("http", "https")
            or parsed.username is not None
            or not host.isascii()
            or "%" in host
            or len(host) > 253
            or not 1 <= port <= 65535
        ):
            return None
        try:
            host = str(ipaddress.ip_address(host))
        except ValueError:
            label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
            if len(host) > 253 or re.fullmatch(rf"{label}(?:[.]{label})*", host) is None:
                return None
        return RejectedOrigin(parsed.scheme, host, port)
    except (ValueError, TypeError, UnicodeError):
        return None


def _reject_origin(
    exc,
    url,
    *,
    stage,
    hop,
    status=None,
    request_origin=None,
    selected_address=None,
    connected_peer=None,
    addresses=(),
):
    origin = _safe_origin(url)
    if origin is not None:
        exc.origin_rejection = OriginRejection(
            stage,
            hop,
            status,
            origin,
            _safe_origin(request_origin) if request_origin is not None else None,
            selected_address,
            connected_peer,
            origin.hostname == selected_address,
            origin.hostname == connected_peer,
            origin.hostname in addresses,
        )


def origin_rejection_evidence(exc):
    value = getattr(exc, "origin_rejection", None)
    return asdict(value) if type(value) is OriginRejection else None


@dataclass(frozen=True)
class NetworkPolicy:
    allowed_domains: tuple[str, ...]
    allow_http: bool = False
    # IP literals are opt-in because a hostname allowlist must not silently become
    # an arbitrary address allowlist. A policy that enables this still has to
    # enumerate the literal in ``allowed_domains``.
    allow_ip_literals: bool = False
    # Most media origins use their scheme's default port. A reviewed policy may
    # enumerate a narrow alternate port for one exact host.
    allowed_ports: tuple[int, ...] | None = None

    def parse(self, url: str) -> Origin:
        if len(url) > 16384 or any(ord(char) < 33 or ord(char) == 127 for char in url):
            raise MediaError("invalid_locator")
        try:
            parsed = urlsplit(url)
            host = (parsed.hostname or "").rstrip(".").encode("idna").decode().lower()
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
        except (ValueError, UnicodeError):
            raise MediaError("invalid_locator") from None
        if parsed.scheme not in ("https", "http") or not host or parsed.username is not None:
            raise MediaError("invalid_locator")
        if parsed.fragment or "\\" in url:
            raise MediaError("invalid_locator")
        if parsed.scheme == "http" and not self.allow_http:
            raise MediaError("plain_http_disabled")
        domains = tuple(domain.rstrip(".").lower() for domain in self.allowed_domains)
        try:
            ip_literal = ipaddress.ip_address(host)
        except ValueError:
            ip_literal = None
        if ip_literal is not None:
            if not self.allow_ip_literals or not any(host == domain for domain in domains):
                raise MediaError("host_not_allowed")
        elif not any(host == domain or host.endswith("." + domain) for domain in domains if domain):
            raise MediaError("host_not_allowed")
        allowed_ports = self.allowed_ports
        if allowed_ports is None:
            allowed_ports = (443 if parsed.scheme == "https" else 80,)
        if port not in allowed_ports:
            raise MediaError("invalid_locator")
        if parsed.path.lower().endswith((".m3u8", ".m3u", ".mpd")):
            raise MediaError("nested_playlist_unsupported")
        return Origin(
            parsed.scheme,
            host,
            port,
            (parsed.path or "/") + ("?" + parsed.query if parsed.query else ""),
        )


class PinnedConnection(http.client.HTTPConnection):
    def __init__(self, origin: Origin, address: str, timeout: float):
        super().__init__(origin.host, origin.port, timeout=timeout)
        self.origin, self.address = origin, public_ip(address)
        self.wire_socket = None
        self.tls_authenticated = False
        self._aborted = threading.Event()
        self._socket_lock = threading.Lock()

    def _own_socket(self, sock):
        # abort can win before a socket exists, or while wrap_socket swaps its fd.
        # Register only while holding the same latch checked by abort; never revive
        # a request after its watcher has already delivered cancellation.
        with self._socket_lock:
            if self._aborted.is_set():
                sock.close()
                raise MediaError("cancelled")
            self.wire_socket = sock

    def connect(self):
        # No second DNS lookup. HTTPS still authenticates the original hostname.
        self.tls_authenticated = False
        if self._aborted.is_set():
            raise MediaError("cancelled")
        family = socket.AF_INET6 if ":" in self.address else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            self._own_socket(sock)
            sock.settimeout(self.timeout)
            endpoint = (
                (self.address, self.port, 0, 0)
                if family == socket.AF_INET6
                else (self.address, self.port)
            )
            sock.connect(endpoint)
            if public_ip(sock.getpeername()[0]) != self.address:
                raise MediaError("peer_address_mismatch")
            self.connected_public_peer = self.address
            if self.origin.scheme == "https":
                sock = ssl.create_default_context().wrap_socket(
                    sock, server_hostname=self.origin.host, do_handshake_on_connect=False
                )
                self._own_socket(sock)
                sock.do_handshake()
                self.tls_authenticated = True
            with self._socket_lock:
                if self._aborted.is_set():
                    raise MediaError("cancelled")
                self.sock = sock
                self.wire_socket = sock
        except BaseException:
            sock.close()
            raise

    def abort(self):
        # HTTPConnection may relinquish sock for Connection: close while HTTPResponse
        # still holds its makefile. Shutdown that same socket to interrupt slow headers/body.
        self._aborted.set()
        with self._socket_lock:
            current = self.wire_socket
        if current is not None:
            try:
                current.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            current.close()
        self.close()


@dataclass
class InputReceipt:
    source_id: str
    transport_security: str = "unknown"
    bytes_received: int = 0
    redirects: int = 0
    outcome: str = "pending"
    phase: str = "not_started"
    exception_kind: str | None = None
    http_status: int | None = None
    read_calls: int = 0
    read_bytes: int = 0
    read_seconds: float | None = 0.0
    last_read_seconds: float | None = None
    max_read_seconds: float | None = 0.0
    elapsed_seconds: float | None = None
    phase_times_ns: list[tuple[str, int]] = field(default_factory=list)
    first_byte_ns: int | None = None

    def mark(self, phase, clock):
        self.phase = phase
        if len(self.phase_times_ns) < 64:
            try:
                value = clock()
                if type(value) in (int, float) and math.isfinite(value):
                    self.phase_times_ns.append((phase, round(value * 1_000_000_000)))
            except Exception:
                pass  # Optional observation never becomes input authority.


def _exception_kind(exc):
    # Never serialize an exception name, message, errno text, URL or HTTP header.
    for error_type, kind in (
        (TimeoutError, "timeout"),
        (ConnectionResetError, "connection_reset"),
        (ConnectionAbortedError, "connection_aborted"),
        (BrokenPipeError, "broken_pipe"),
        (ssl.SSLError, "tls"),
        (http.client.IncompleteRead, "incomplete_read"),
        (http.client.HTTPException, "http_error"),
        (OSError, "os_error"),
    ):
        if isinstance(exc, error_type):
            return kind
    return "other"


_PINNED_REQUEST_IMPL = PinnedConnection.request


class MediaStream:
    """Cancellable iterator for A09/normalizer; cancellation owns this request only."""

    def __init__(self, client, locator, limits):
        self.cancelled = threading.Event()
        self.receipt = InputReceipt(locator.source_id)
        self.iterator = client.stream(
            locator, limits, receipt=self.receipt, cancelled=self.cancelled
        )

    def __iter__(self):
        return self.iterator

    def cancel(self):
        self.cancelled.set()


class ObservedMediaStream:
    """Owned cancellable input; anchors originate at read1, never at iterator consumption."""

    def __init__(self, client, locator, limits):
        self.cancelled = threading.Event()
        self.receipt = InputReceipt(locator.source_id)
        self.termination = client.termination
        self.last_anchor = None
        self._pending_read = None
        self.iterator = self._iterate(client, locator, limits)

    def _iterate(self, client, locator, limits):
        def receive(anchor):
            self.last_anchor = anchor

        def receive_chunk(chunk):
            if self._pending_read is not None:
                raise MediaError("observed_read_not_consumed")
            self._pending_read = chunk

        stream = client.stream(
            locator,
            limits,
            receipt=self.receipt,
            cancelled=self.cancelled,
            on_received=receive,
            on_received_chunk=receive_chunk,
        )
        try:
            for data in stream:
                chunk = self.take_pending_read()
                if chunk is None or chunk.data != data:
                    raise MediaError("observed_read_missing")
                yield chunk
        finally:
            stream.close()

    def __iter__(self):
        return self.iterator

    def cancel(self):
        self.cancelled.set()

    def take_pending_read(self):
        """After read interruption only: transfer the last returned bytes exactly once.

        The caller decides capture-window eligibility from the original anchor. A hard
        cancellation must not decode/publish these bytes. Retention is at most 64 KiB.
        """
        chunk, self._pending_read = self._pending_read, None
        return chunk


class SafeMediaInput:
    media_ownership_protocol = "media-ownership-v1"

    def __init__(
        self,
        policy: NetworkPolicy,
        *,
        resolver=resolve_public,
        connector=PinnedConnection,
        clock=time.monotonic,
        authorize=None,
        wall_clock=lambda: datetime.now(UTC),
        clock_epoch=None,
        termination=None,
        capture_timing=None,
        deadline_mono=None,
        observation_clock=time.monotonic,
        finite_read=False,
    ):
        self.policy, self.resolver, self.connector, self.clock = policy, resolver, connector, clock
        self.observation_clock = observation_clock
        if deadline_mono is not None and (
            type(deadline_mono) not in (int, float) or not math.isfinite(deadline_mono)
        ):
            raise MediaError("invalid_time_limit")
        self.deadline_mono = deadline_mono
        if (
            type(finite_read) is not bool
            or finite_read
            and (termination is not None or capture_timing is not None)
        ):
            raise MediaError("finite_read_requires_unobserved_body")
        self.finite_read = finite_read
        if isinstance(resolver, DeadlineResolver) and resolver.clock is not clock:
            raise MediaError("dns_clock_domain_mismatch")
        # An allowlisted URL alone is not a run grant; A03/A09 inject a bounded-run guard.
        self.authorize = authorize
        self.termination = termination
        self.wall_clock = wall_clock
        self.clock_epoch = clock_epoch or "receive-clock-" + uuid4().hex
        self.capture_timing = capture_timing

    def open(self, locator, limits):
        return MediaStream(self, locator, limits)

    def open_observed(self, locator, limits):
        if self.finite_read:
            raise MediaError("finite_read_requires_unobserved_body")
        return ObservedMediaStream(self, locator, limits)

    def stream(
        self,
        locator: SourceLocator,
        limits: MediaLimits,
        *,
        receipt: InputReceipt,
        cancelled=None,
        on_received=None,
        on_received_chunk=None,
    ):
        if self.finite_read and (on_received is not None or on_received_chunk is not None):
            raise MediaError("finite_read_requires_unobserved_body")
        if self.authorize is None:
            raise MediaError("media_run_not_authorized")
        read_timing = self.capture_timing.new_input() if self.capture_timing is not None else None
        deadline, url = self.clock() + limits.wall_seconds, locator.url
        if self.deadline_mono is not None:
            deadline = min(deadline, self.deadline_mono)
        if self.termination is not None:
            deadline = min(deadline, self.termination.plan.deadline_mono_ns / 1_000_000_000)
        connection, response = None, None
        delegated_origin = None  # One actual TLS response's next hop, never an initial grant.
        finite_read_deadline = None
        done, interrupted = threading.Event(), []
        termination = self.termination
        watcher_errors = []
        observed_start = stamp(self.observation_clock)

        def observe(kind, trigger, *, error=False):
            if termination is not None:
                termination.observe(kind, trigger, error=error)

        def authorize():
            try:
                self.authorize()
            except InputLocatorExpired:
                if termination is not None and termination.expire("source_authorization"):
                    termination.raise_planned()
                observe("authorization_denied", "source_authorization", error=True)
                raise
            except InputAuthorizationError:
                observe("authorization_denied", "source_authorization", error=True)
                raise

        def deadline_stop(trigger):
            if termination is not None and termination.expire(trigger):
                return "planned_input_stop"
            observe("media_error", trigger, error=True)
            return "media_deadline"

        def watch():
            while not done.wait(0.05):
                try:
                    reason = (
                        "cancelled"
                        if cancelled is not None and cancelled.is_set()
                        else (deadline_stop("network_timer") if self.clock() >= deadline else None)
                    )
                    read_deadline = finite_read_deadline
                    if reason is None and read_deadline is not None:
                        if self.clock() >= read_deadline and finite_read_deadline is read_deadline:
                            # A completed/replaced read cannot inherit this sample.
                            reason = "finite_body_read_timeout"
                except Exception as exc:
                    reason = "media_input_watchdog_failed"
                    failure = MediaError(reason)
                    failure.__cause__ = exc  # In-process only; never serialized or logged here.
                    watcher_errors.append(failure)
                    if termination is not None:
                        termination.mark_error()
                        try:
                            observe("media_error", "network_timer", error=True)
                        except Exception:
                            pass  # The fixed failure still owns abort if even the clock failed.

                if reason:
                    interrupted.append(reason)
                    current = connection
                    if current is not None:
                        try:
                            getattr(current, "abort", current.close)()
                        except Exception:
                            pass
                    return

        watcher = threading.Thread(target=watch, daemon=True)
        watcher_receipt = register_thread(watcher, "media_network_watcher")
        watcher.start()

        def timeout():
            if watcher_errors:
                raise watcher_errors[0] from watcher_errors[0].__cause__
            if "finite_body_read_timeout" in interrupted:
                raise TimeoutError("finite_body_read_timeout")
            if termination is not None:
                termination.raise_planned()
            if cancelled is not None and cancelled.is_set():
                observe("cancelled", "network_check")
                raise MediaError("cancelled")
            remaining = deadline - self.clock()
            if remaining <= 0:
                reason = deadline_stop("network_check")
                if termination is not None:
                    termination.raise_planned()
                raise MediaError(reason)
            return min(remaining, limits.io_timeout_seconds)

        try:
            for hop in range(limits.max_redirects + 1):
                receipt.http_status = None
                receipt.mark("authorization", self.observation_clock)
                authorize()
                try:
                    origin = (
                        delegated_origin if delegated_origin is not None else self.policy.parse(url)
                    )
                    delegated_origin = None
                except MediaError as exc:
                    _reject_origin(exc, url, stage="initial", hop=hop)
                    raise
                resolution = None
                # A reviewed policy may return an exact public IP literal. It is
                # already the destination and must not be sent through a hostname
                # DNS resolver (which would both broaden the route and make an A
                # query for a literal meaningless). The same public-address
                # check used for DNS answers still owns the connection boundary.
                receipt.mark("dns", self.observation_clock)
                try:
                    ip_literal = ipaddress.ip_address(origin.host)
                except ValueError:
                    ip_literal = None
                if ip_literal is not None:
                    addresses = (public_ip(origin.host),)
                elif isinstance(self.resolver, DeadlineResolver):
                    require_supported(self.resolver, "resolver")
                    resolution = self.resolver.resolve(
                        origin.host, origin.port, timeout(), cancelled=cancelled
                    )
                    if not isinstance(resolution, Resolution):
                        raise MediaError("dns_resolution_invalid")
                    resolution.require_current(self.clock())
                    addresses = resolution.addresses
                elif self.resolver is resolve_public:
                    addresses = self.resolver(
                        origin.host, origin.port, timeout(), cancelled=cancelled
                    )
                else:
                    # Injected offline resolver ports must themselves be bounded.
                    require_supported(self.resolver, "resolver")
                    addresses = self.resolver(origin.host, origin.port, timeout())
                if not addresses:
                    raise MediaError("dns_failed")
                addresses = tuple(public_ip(address) for address in addresses)
                authorize()  # Current route/owner may expire or be revoked during DNS.
                # A single DNS/DoH resolution is the complete candidate set for this hop.
                # Connect/TLS may try a bounded number of its addresses before any HTTP
                # request starts. Once request() is entered, the route is fixed: response
                # failures are never replayed on another IP.
                candidates = addresses[:_MAX_CONNECT_ADDRESSES]
                last_connect_error = None
                for address in candidates:
                    receipt.mark("authorization", self.observation_clock)
                    authorize()
                    if resolution is not None:
                        resolution.require_current(self.clock())
                    receipt.mark("connect", self.observation_clock)
                    connection = self.connector(origin, address, timeout())
                    connection_receipt = register(connection, "media_connection")
                    try:
                        timeout()  # Cancellation may have won while the connector was created.
                        # PinnedConnection exposes its socket establishment as a
                        # pre-request step. Other test/adapter HTTPConnection ports
                        # retain stdlib lazy connect semantics and must not be called
                        # here: entering request() is their point of no return.
                        if (
                            isinstance(connection, PinnedConnection)
                            and type(connection).request is _PINNED_REQUEST_IMPL
                        ):
                            connection.connect()
                    except Exception as exc:
                        last_connect_error = exc
                        try:
                            close_resource(connection, connection_receipt)
                        except Exception:
                            pass
                        connection = None
                        # Planned cancellation, expired authorization/deadline, and a
                        # stale resolution fail closed rather than moving to a new route.
                        if isinstance(exc, (InputAuthorizationError, PlannedInputStop)):
                            raise
                        if isinstance(exc, MediaError) and exc.code in {
                            "cancelled",
                            "media_deadline",
                            "dns_resolution_expired",
                            "dns_resolution_invalid",
                        }:
                            raise
                        continue
                    break
                else:
                    if last_connect_error is not None:
                        raise last_connect_error
                    raise MediaError("media_connect_failed")
                timeout()
                if resolution is not None:
                    resolution.require_current(self.clock())
                receipt.mark("request", self.observation_clock)
                connection.request(
                    "GET",
                    origin.target,
                    headers={
                        "User-Agent": "BloggerWorkbench/1",
                        "Accept-Encoding": "identity",
                        "Connection": "close",
                    },
                )
                receipt.mark("headers", self.observation_clock)
                response = connection.getresponse()
                receipt.http_status = (
                    response.status
                    if type(response.status) is int and 100 <= response.status <= 599
                    else None
                )
                response_receipt = register(response, "media_response")
                timeout()
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader("Location")
                    if not location or hop == limits.max_redirects:
                        raise MediaError("redirect_limit")
                    next_url = urljoin(url, location)
                    try:
                        try:
                            next_origin = self.policy.parse(next_url)
                        except MediaError:
                            parse_tls_redirect = getattr(self.policy, "parse_tls_redirect", None)
                            parse_http_redirect = getattr(
                                self.policy, "parse_observed_http_redirect", None
                            )
                            if not (
                                response.status == 302
                                and isinstance(connection, PinnedConnection)
                                and connection.origin == origin
                                and connection.address == address
                                and getattr(connection, "connected_public_peer", None) == address
                            ):
                                raise
                            # Location comes from this pinned response. The TLS
                            # branch additionally requires authenticated TLS;
                            # the explicit HTTP edge branch makes no TLS claim.
                            # Neither permits the target as a stream's primary.
                            # urljoin can discard an empty query delimiter, so do
                            # not reconstruct the target's signed request bytes.
                            if (getattr(connection, "tls_authenticated", False) is True
                                    and parse_tls_redirect is not None):
                                next_origin = parse_tls_redirect(origin, location)
                            elif origin.scheme == "http" and parse_http_redirect is not None:
                                next_origin = parse_http_redirect(origin, location)
                            else:
                                raise
                            next_url = location
                            delegated_origin = next_origin
                    except MediaError as exc:
                        _reject_origin(
                            exc,
                            next_url,
                            stage="redirect",
                            hop=hop + 1,
                            status=receipt.http_status,
                            request_origin=url,
                            selected_address=address,
                            connected_peer=(
                                getattr(connection, "connected_public_peer", None)
                                if isinstance(connection, PinnedConnection)
                                else None
                            ),
                            addresses=addresses,
                        )
                        raise
                    if origin.scheme == "https" and next_origin.scheme == "http":
                        raise MediaError("tls_downgrade_rejected")
                    close_resource(response, response_receipt)
                    close_resource(connection, connection_receipt)
                    connection = None
                    receipt.redirects += 1
                    url = next_url
                    continue
                if response.status != 200:
                    raise MediaError(f"media_http_{response.status}")
                mime = (response.getheader("Content-Type") or "").split(";")[0].lower()
                if "mpegurl" in mime or mime == "application/dash+xml":
                    raise MediaError("nested_playlist_unsupported")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise MediaError("content_encoding_unsupported")
                length = response.getheader("Content-Length")
                if length is not None and (
                    not length.isdecimal() or int(length) > limits.max_input_bytes
                ):
                    raise MediaError("input_byte_limit")
                receipt.transport_security = "tls" if origin.scheme == "https" else "plain_http"
                while True:
                    receipt.mark("authorization", self.observation_clock)
                    authorize()
                    wait = timeout()
                    wire_socket = getattr(connection, "wire_socket", None) or connection.sock
                    # HTTPResponse closes its file/socket as soon as a finite
                    # entity is fully read. With Connection: close the retained
                    # wire_socket can already be closed before read1 returns b"".
                    # Still perform that EOF read and the length check below;
                    # do not touch the stale socket or treat arbitrary EBADF as EOF.
                    response_closed = getattr(response, "isclosed", lambda: False)()
                    deadline_limited_read = bool(
                        wire_socket
                        and not response_closed
                        and wait < limits.io_timeout_seconds
                        and termination is not None
                        and deadline == termination.plan.deadline_mono_ns / 1_000_000_000
                    )
                    receipt.mark("body_read", self.observation_clock)
                    if wire_socket and not response_closed:
                        wire_socket.settimeout(wait)
                    try:
                        timing_start = read_timing.start() if read_timing is not None else None
                        timing_failed = True
                        observed_read_start = stamp(self.observation_clock)
                        receipt.read_calls += 1
                        try:
                            # A finite work body may fill the existing 64 KiB IO
                            # unit across small buffered TLS records. Its caller
                            # still reauthorizes before writing every returned unit.
                            # Live arrival anchors keep the original read1 boundary.
                            read = response.read if self.finite_read else response.read1
                            if self.finite_read:
                                # Buffered read can contain multiple recv calls. Each
                                # unit retains ONE original inactivity-sized budget;
                                # the existing watcher aborts the owned connection.
                                finite_read_deadline = min(deadline, self.clock() + wait)
                            try:
                                chunk = read(
                                    min(65536, limits.max_input_bytes - receipt.bytes_received + 1)
                                )
                                if finite_read_deadline is not None:
                                    if self.clock() >= finite_read_deadline:
                                        timeout()  # Preserve a global deadline/cancel first.
                                        raise TimeoutError("finite_body_read_timeout")
                            except Exception:
                                if "finite_body_read_timeout" in interrupted:
                                    timeout()  # The owned abort can surface as a socket OSError.
                                raise
                            finally:
                                finite_read_deadline = None
                            timing_failed = False
                            if type(chunk) is bytes:
                                receipt.read_bytes += len(chunk)
                        finally:
                            seconds = elapsed(self.observation_clock, observed_read_start)
                            receipt.last_read_seconds = seconds
                            receipt.read_seconds = add_seconds(receipt.read_seconds, seconds)
                            receipt.max_read_seconds = (
                                None
                                if seconds is None or receipt.max_read_seconds is None
                                else max(receipt.max_read_seconds, seconds)
                            )
                            if read_timing is not None:
                                read_timing.finish(
                                    timing_start,
                                    failed=timing_failed,
                                    size=0
                                    if timing_failed
                                    else len(chunk)
                                    if type(chunk) is bytes
                                    else None,
                                )
                    except TimeoutError:
                        # The *configured timeout of this read* was the frozen locator
                        # deadline, not an earlier generic inactivity timeout. A matching
                        # clock/owner proof can explain this owned stop; arbitrary socket
                        # errors and ordinary io_timeout_seconds remain real errors.
                        if deadline_limited_read and self.clock() >= deadline:
                            deadline_stop("read_timeout")
                            termination.raise_planned()
                        raise
                    if chunk and receipt.bytes_received == 0:
                        phase = receipt.phase
                        receipt.mark("first_byte", self.observation_clock)
                        receipt.phase = phase
                        if receipt.phase_times_ns and receipt.phase_times_ns[-1][0] == "first_byte":
                            receipt.first_byte_ns = receipt.phase_times_ns[-1][1]
                    if chunk and (on_received is not None or on_received_chunk is not None):
                        # Capture before timeout, parsing, ffmpeg feeding or consumer backpressure.
                        # This is application read-return time, not a NIC or broadcaster clock.
                        anchor = receipt_anchor(
                            receipt.bytes_received,
                            chunk,
                            utc=self.wall_clock(),
                            monotonic_seconds=self.clock(),
                            clock_epoch=self.clock_epoch,
                        )
                        if on_received is not None:
                            on_received(anchor)
                        if on_received_chunk is not None:
                            on_received_chunk(ReceivedChunk(chunk, anchor))
                    if not chunk and (termination is None or not termination.planned()):
                        observe(
                            "cancelled"
                            if cancelled is not None and cancelled.is_set()
                            else "natural_eof",
                            "transport_return",
                        )
                    timeout()
                    if not chunk:
                        if length is not None and receipt.bytes_received != int(length):
                            raise MediaError("truncated_input")
                        receipt.outcome = "complete"
                        return
                    receipt.bytes_received += len(chunk)
                    if receipt.bytes_received > limits.max_input_bytes:
                        raise MediaError("input_byte_limit")
                    receipt.mark("body_consumer", self.observation_clock)
                    yield chunk
        except PlannedInputStop:
            if watcher_errors:
                raise watcher_errors[0] from watcher_errors[0].__cause__
            receipt.outcome = "planned_input_stop"
            raise
        except InputAuthorizationError:
            receipt.exception_kind = "authorization"
            receipt.outcome = "input_authorization_denied"
            raise
        except MediaError as exc:
            receipt.exception_kind = "media_error"
            if watcher_errors:
                raise watcher_errors[0] from watcher_errors[0].__cause__
            if exc.code == "cancelled" and termination is not None:
                termination.raise_planned()
            if exc.code != "cancelled":
                observe("media_error", "transport_return", error=True)
            receipt.outcome = (
                interrupted[0] if exc.code == "cancelled" and interrupted else exc.code
            )
            error = MediaError(receipt.outcome)
            if type(getattr(exc, "origin_rejection", None)) is OriginRejection:
                error.origin_rejection = exc.origin_rejection
            raise error from None
        except Exception as exc:
            receipt.exception_kind = _exception_kind(exc)
            if watcher_errors:
                raise watcher_errors[0] from watcher_errors[0].__cause__
            observe("media_error", "transport_return", error=True)
            # An arbitrary socket failure cannot be promoted by a concurrent planned stop.
            receipt.outcome = (
                interrupted[0]
                if interrupted and interrupted[0] in ("cancelled", "media_deadline")
                else "media_transport_failed"
            )
            raise MediaError(receipt.outcome) from None
        finally:
            receipt.elapsed_seconds = elapsed(self.observation_clock, observed_start)
            primary = sys.exc_info()[1]
            if read_timing is not None:
                read_timing.close()
            done.set()
            watcher.join(timeout=0.2)
            if not watcher.is_alive() and watcher_receipt is not None:
                watcher_receipt.confirmed_closed = True
                reclaim_resource(watcher_receipt)
            cleanup_failed = False
            if response is not None:
                try:
                    close_resource(response, response_receipt)
                except Exception:
                    cleanup_failed = True
            if connection is not None:
                try:
                    close_resource(connection, connection_receipt)
                except Exception:
                    cleanup_failed = True
            if cleanup_failed or watcher.is_alive():
                failure = MediaError("media_network_cleanup_incomplete")
                if primary is not None:
                    primary.add_note(failure.code)
                else:
                    raise failure
