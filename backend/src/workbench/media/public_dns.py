"""Pinned Google DoH queries with optional bounded transport retry; no system fallback.

Official endpoints/IPs/SNI: developers.google.com/speed/public-dns/docs/{using,
secure-transports,doh/json}. Real connectivity must be verified separately by the runner.
"""

import hashlib
import json
import math
import re
import ssl
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode

from workbench.media.network import Origin, PinnedConnection, public_ip, resolve_public
from workbench.media.ownership import close_resource, reclaim_resource, register, register_thread
from workbench.media.resolution import DeadlineResolver, Resolution
from workbench.media.types import MediaError
from workbench.runtime.types import identifier

SYSTEM_POLICY = "system-public-v1"
GOOGLE_POLICY = "google-doh-a-pinned-v1"
BOOTSTRAP = "8.8.8.8"
DOH_HOST = "dns.google"
MAX_BODY = 65536
MAX_ANSWERS = 64
MAX_CNAME = 8
_slots = threading.BoundedSemaphore(4)
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)


def dns_name(value):
    if not isinstance(value, str) or not value.isascii():
        raise MediaError("dns_name_invalid")
    name = value.removesuffix(".").lower()
    if (
        len(name) > 253
        or "." not in name
        or all(part.isdecimal() for part in name.split("."))
        or not all(_LABEL.fullmatch(part) for part in name.split("."))
    ):
        raise MediaError("dns_name_invalid")
    return name


def resolver_description(policy_id, *, attempts=1):
    """Freeze this non-secret descriptor with the run preparation, outside provider ledgers."""
    if type(attempts) is not int or not 1 <= attempts <= 3:
        raise MediaError("dns_retry_limit_invalid")
    if policy_id == SYSTEM_POLICY and attempts != 1:
        raise MediaError("dns_retry_policy_invalid")
    if policy_id == SYSTEM_POLICY:
        value = {"policy_id": SYSTEM_POLICY, "transport": "system", "fallback": False}
    elif policy_id == GOOGLE_POLICY:
        value = {
            "policy_id": GOOGLE_POLICY,
            "endpoint": "https://dns.google/resolve",
            "bootstrap_ip": BOOTSTRAP,
            "port": 443,
            "tls_name": DOH_HOST,
            "query_type": "A",
            "dnssec_check_disabled": False,
            "cache": False,
            "fallback": False,
            "max_requests": 1,
            "max_redirects": 0,
            "max_response_bytes": MAX_BODY,
        }
    else:
        raise MediaError("dns_policy_unregistered")
    if attempts != 1:
        value["max_requests"] = attempts
        value["retry_only"] = "dns_transport_failed"
        value["shared_deadline"] = True
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    return {**value, "configuration_sha256": hashlib.sha256(encoded).hexdigest()}


@dataclass(frozen=True)
class DnsDiagnostic:
    run_id: str
    policy_id: str
    host: str
    phase: str
    observed_at: datetime
    elapsed_ms: int
    requests: int
    state: str
    reason: str | None = None
    ttl_seconds: int | None = None
    authenticated_data: bool | None = None
    query_type: str = "A"

    def as_dict(self):
        return {**asdict(self), "observed_at": self.observed_at.isoformat()}


def _strict_json(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            if key in value:
                raise ValueError
            value[key] = item
        return value

    def nonfinite(_):
        raise ValueError

    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=nonfinite)
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise MediaError("dns_json_invalid") from None


def parse_answer(raw, host):
    """Accept only one connected CNAME chain and its terminal public A records."""
    if not isinstance(raw, (str, bytes, bytearray)) or len(raw) > MAX_BODY:
        raise MediaError("dns_body_limit")
    host = dns_name(host)
    body = _strict_json(raw)
    if not isinstance(body, dict):
        raise MediaError("dns_envelope_invalid")
    if type(body.get("Status")) is not int or body["Status"] != 0:
        raise MediaError("dns_rcode_failed")
    if body.get("TC") is not False or body.get("CD") is not False:
        raise MediaError("dns_truncated_or_checking_disabled")
    if type(body.get("AD")) is not bool:
        raise MediaError("dns_authentication_state_invalid")
    questions = body.get("Question")
    if (
        not isinstance(questions, list)
        or len(questions) != 1
        or not isinstance(questions[0], dict)
        or type(questions[0].get("type")) is not int
        or questions[0]["type"] != 1
        or dns_name(questions[0].get("name")) != host
    ):
        raise MediaError("dns_question_mismatch")
    answers = body.get("Answer")
    if not isinstance(answers, list) or not 1 <= len(answers) <= MAX_ANSWERS:
        raise MediaError("dns_answer_count_invalid")
    groups = {}
    for record in answers:
        if not isinstance(record, dict):
            raise MediaError("dns_record_invalid")
        name = dns_name(record.get("name"))
        kind, ttl, data = record.get("type"), record.get("TTL"), record.get("data")
        if (
            type(kind) is not int
            or kind not in (1, 5)
            or type(ttl) is not int
            or not 0 <= ttl <= 2147483647
            or not isinstance(data, str)
        ):
            raise MediaError("dns_record_invalid")
        if kind == 1:
            address = public_ip(data)
            if ":" in address:  # An AAAA address masquerading as an A record is invalid.
                raise MediaError("dns_record_invalid")
            data = address
        else:
            data = dns_name(data)
        groups.setdefault(name, []).append((kind, ttl, data))
    current, seen, lifetime = host, set(), 2147483647
    for depth in range(MAX_CNAME + 1):
        if current in seen:
            raise MediaError("dns_cname_loop")
        seen.add(current)
        records = groups.get(current)
        if not records:
            raise MediaError("dns_chain_incomplete")
        lifetime = min(lifetime, *(record[1] for record in records))
        cnames = [record for record in records if record[0] == 5]
        if cnames:
            if len(cnames) != 1 or len(records) != 1:
                raise MediaError("dns_cname_conflict")
            if depth == MAX_CNAME:
                raise MediaError("dns_cname_depth")
            current = cnames[0][2]
            continue
        if seen != set(groups):
            raise MediaError("dns_unrelated_answer")
        addresses = tuple(dict.fromkeys(record[2] for record in records))
        return addresses, lifetime, body["AD"]
    raise MediaError("dns_chain_incomplete")


class GoogleDohResolver(DeadlineResolver):
    media_ownership_protocol = "media-ownership-v1"
    policy_id = GOOGLE_POLICY

    def __init__(self, run_id, *, diagnostics, attempts=1):
        identifier(run_id)
        if not callable(diagnostics):
            raise MediaError("dns_diagnostics_required")
        resolver_description(GOOGLE_POLICY, attempts=attempts)
        self.run_id, self.diagnostics, self.attempts = run_id, diagnostics, attempts

    def resolve(self, host, port, timeout, *, cancelled=None):
        if self.attempts == 1:
            return self._resolve_once(host, port, timeout, cancelled=cancelled)
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise MediaError("dns_timeout_invalid")
        if not math.isfinite(timeout) or not 0 < timeout <= 60:
            raise MediaError("dns_timeout_invalid")
        deadline = self.clock() + timeout
        for attempt in range(self.attempts):
            remaining = deadline - self.clock()
            if remaining <= 0:
                raise MediaError("dns_deadline")
            try:
                return self._resolve_once(host, port, remaining, cancelled=cancelled)
            except MediaError as exc:
                if exc.code != "dns_transport_failed" or attempt + 1 == self.attempts:
                    raise
        raise AssertionError("finite DNS loop exhausted")

    def _resolve_once(self, host, port, timeout, *, cancelled=None):
        host = dns_name(host)
        if type(port) is not int or port not in (80, 443):
            raise MediaError("dns_port_invalid")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise MediaError("dns_timeout_invalid")
        if not math.isfinite(timeout) or not 0 < timeout <= 60:
            raise MediaError("dns_timeout_invalid")
        start, done = self.clock(), threading.Event()
        deadline = start + timeout
        requests, ttl, ad = 0, None, None
        connection = response = watcher = watcher_receipt = None
        interrupted, acquired = [], False

        def emit(phase, state, reason=None):
            event = DnsDiagnostic(
                self.run_id,
                self.policy_id,
                host,
                phase,
                datetime.now(UTC),
                max(0, int((self.clock() - start) * 1000)),
                requests,
                state,
                reason,
                ttl,
                ad,
            )
            try:
                self.diagnostics(event)
            except Exception:
                raise MediaError("dns_diagnostic_failed") from None

        def remaining():
            if cancelled is not None and cancelled.is_set():
                raise MediaError("cancelled")
            value = deadline - self.clock()
            if value <= 0:
                raise MediaError("dns_deadline")
            return value

        def watch():
            while not done.wait(0.01):
                reason = (
                    "cancelled"
                    if cancelled is not None and cancelled.is_set()
                    else "dns_deadline"
                    if self.clock() >= deadline
                    else None
                )
                if reason:
                    interrupted.append(reason)
                    if connection is not None:
                        try:
                            connection.abort()
                        except Exception:
                            interrupted.append("dns_cleanup_failed")
                    return

        result, reason = None, None
        try:
            emit("started", "pending")
            remaining()
            acquired = _slots.acquire(blocking=False)
            if not acquired:
                raise MediaError("dns_resolver_busy")
            origin = Origin(
                "https",
                DOH_HOST,
                443,
                "/resolve?" + urlencode({"name": host, "type": "A", "cd": "0"}),
            )
            connection = PinnedConnection(origin, BOOTSTRAP, remaining())
            connection_receipt = register(connection, "media_doh_connection")
            watcher = threading.Thread(target=watch, name="workbench-doh-deadline", daemon=True)
            watcher_receipt = register_thread(watcher, "media_doh_watcher")
            watcher.start()
            remaining()
            requests = 1  # One attempt, even if connect/TLS/request fails without a receipt.
            emit("send_intent", "pending")
            remaining()
            connection.request(
                "GET",
                origin.target,
                headers={
                    "Host": DOH_HOST,
                    "Accept": "application/dns-json",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            response_receipt = register(response, "media_doh_response")
            remaining()
            if response.status != 200:
                raise MediaError("dns_http_status")
            if response.getheader("Content-Encoding", "identity").lower() != "identity":
                raise MediaError("dns_content_encoding")
            mime = (response.getheader("Content-Type", "").split(";", 1)[0]).lower().strip()
            if mime not in ("application/dns-json", "application/json"):
                raise MediaError("dns_content_type")
            length = response.getheader("Content-Length")
            if length is not None and (not length.isdecimal() or int(length) > MAX_BODY):
                raise MediaError("dns_body_limit")
            age = response.getheader("Age", "0")
            if not age.isdecimal() or int(age) > 2147483647:
                raise MediaError("dns_http_age_invalid")
            content = bytearray()
            while True:
                wait = remaining()
                wire = connection.wire_socket or connection.sock
                if wire is not None:
                    wire.settimeout(wait)
                chunk = response.read1(min(4096, MAX_BODY + 1 - len(content)))
                remaining()
                if not chunk:
                    break
                content.extend(chunk)
                if len(content) > MAX_BODY:
                    raise MediaError("dns_body_limit")
            if length is not None and len(content) != int(length):
                raise MediaError("dns_body_truncated")
            addresses, ttl, ad = parse_answer(content, host)
            remaining()
            # Request-start anchors conservatively include DNS transport time in the TTL.
            result = Resolution(addresses, start + ttl - int(age))
            result.require_current(self.clock())
        except MediaError as exc:
            reason = interrupted[0] if interrupted else exc.code
        except ssl.SSLError:
            reason = interrupted[0] if interrupted else "dns_tls_failed"
        except Exception:
            reason = interrupted[0] if interrupted else "dns_transport_failed"
        finally:
            done.set()
            try:
                if watcher is not None:
                    # Own watcher only; abort uses socket shutdown, no network wait.
                    watcher.join()
                    if watcher_receipt is not None:
                        watcher_receipt.confirmed_closed = not watcher.is_alive()
                        reclaim_resource(watcher_receipt)
            finally:
                try:
                    if response is not None:
                        close_resource(response, response_receipt)
                except Exception:
                    reason = reason or "dns_cleanup_failed"
                finally:
                    try:
                        if connection is not None:
                            close_resource(connection, connection_receipt)
                    except Exception:
                        reason = reason or "dns_cleanup_failed"
                    finally:
                        if acquired:
                            _slots.release()
            if "dns_cleanup_failed" in interrupted:
                reason = reason or "dns_cleanup_failed"
        emit("finished", "failed" if reason else "succeeded", reason)
        if reason:
            raise MediaError(reason) from None
        return result


def select_resolver(policy_id, *, run_id, diagnostics, attempts=1):
    """Trusted run assembly only. Selecting a policy does not start DNS or authorize media."""
    resolver_description(policy_id, attempts=attempts)  # Explicit policy and finite attempt count.
    identifier(run_id)
    if policy_id == SYSTEM_POLICY:
        return resolve_public
    return GoogleDohResolver(run_id, diagnostics=diagnostics, attempts=attempts)
