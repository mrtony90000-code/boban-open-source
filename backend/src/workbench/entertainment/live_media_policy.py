"""Entertainment-only observed redirect parser; the network layer owns grants.

Douyin pull CDN nodes answer some requests with an HTTP 302 to a public IPv4 edge. Each new node name used to
need its own release, so sources are now admitted by *trusted live pull CDN*
rule instead of by node spelling:

* plain HTTP on port 80 (the engine only consults this hook for HTTP; an HTTPS
  source can never be delegated to a bare IP because TLS cannot vouch for it);
* a canonical lower-case ASCII DNS name (no IP literal, no empty/edge-hyphen
  labels) strictly *under* one of ``PULL_CDN_DOMAINS``;
* for the shared parents, some sub-label carries ``pull`` as a hyphen token
  (``pull-cold-f5``, ``pull-hs-f5.flive``, ``ali-pull``), so image/API hosts
  under the same parent are never a delegation source. ``ks-live-pull.com`` is a
  pull-only parent and needs no extra token.

The *target* stays as narrow as before: one canonical ``http://<public IPv4>``
with port 80, no userinfo/fragment, checked by ``public_ip`` (private, loopback,
link-local, CGNAT, multicast, reserved and documentation ranges are refused),
and only one delegation per capture (a fresh policy instance per capture).
SafeMediaInput must still prove the 302 came from the current authorized,
pinned source peer before calling this hook, connects to the IP literal without
DNS, and keeps its own ``max_redirects`` cap. Existing domain redirects keep
their own guards.

HTTPS sources: ``pull-flv-c13-admin.douyincdn.com``
answers some rooms with an HTTPS 302 to a third-party CDN edge
(``rw965n.jomodns.com``, a Baidu Cloud CDN edge with a valid ``*.jomodns.com``
certificate). The engine consults ``parse_tls_redirect`` only after the source
connection was TLS-authenticated and the 302 came from its pinned peer. The rule
admits, by rule rather than by node or CDN name:

* the same trusted pull-CDN source grammar as above, on ``https``/443 only;
* a target that is ``https`` on 443 with a canonical lower-case ASCII DNS name
  of at least two labels (no IP literal, no userinfo/fragment, no ``localhost``
  or private-use suffix such as ``.local``/``.internal``/``.arpa``);
* nothing else: the target's certificate is verified for its own hostname by
  the normal TLS context, every DNS answer must be a public address
  (``public_ip``; private, loopback, link-local, CGNAT and reserved answers fail
  the hop), the scheme can never drop to HTTP, and the one-delegation budget is
  shared with the HTTP edge rule, so a second cross-domain hop is refused.
"""

from __future__ import annotations

import ipaddress
import logging
import re
from threading import Lock
from urllib.parse import urlsplit

from workbench.media.network import NetworkPolicy, Origin, public_ip
from workbench.media.types import MediaError

log = logging.getLogger(__name__)

Q6_SOURCE = ("http", "pull-flv-q6.douyincdn.com", 80)
F5_SOURCE = ("http", "pull-hs-f5.flive.douyincdn.com", 80)
L13_SOURCE = ("http", "pull-flv-l13.douyincdn.com", 80)
DELEGATION_SOURCES = frozenset((Q6_SOURCE, F5_SOURCE, L13_SOURCE))
# Live pull CDN parents (Douyin, Kuaishou). Every one is also in LIVE_DOMAINS, so
# the source already passed the initial host allowlist before it could answer.
PULL_CDN_DOMAINS = (
    "douyincdn.com",
    "douyinliving.com",
    "kwaicdn.com",
    "kwimgs.com",
    "yximgs.com",
    "ksyuncdn.com",
    "kwai.net",
    "ks-live-pull.com",
)
PULL_ONLY_DOMAINS = frozenset(("ks-live-pull.com",))
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
_PULL_TOKEN = re.compile(r"(?:^|-)pull(?:-|$)", re.ASCII)
# Names that never denote a public CDN edge, refused before any DNS lookup. DNS
# answers are additionally checked by the network layer, so this is defence in depth.
_PRIVATE_SUFFIXES = (
    "localhost",
    "local",
    "localdomain",
    "internal",
    "intranet",
    "lan",
    "home",
    "corp",
    "private",
    "arpa",
    "test",
    "example",
    "invalid",
    "onion",
)


def _pull_cdn_host(host) -> bool:
    if type(host) is not str or not host.isascii() or len(host) > 253 or host != host.lower():
        return False
    labels = host.split(".")
    if not all(_LABEL.fullmatch(label) for label in labels):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    for parent in PULL_CDN_DOMAINS:
        if host.endswith("." + parent):
            sub = host[: -len(parent) - 1].split(".")
            if parent in PULL_ONLY_DOMAINS:
                return True
            return any(_PULL_TOKEN.search(label) for label in sub)
    return False


def _canonical_dns_name(host) -> bool:
    if type(host) is not str or not host.isascii() or len(host) > 253 or host != host.lower():
        return False
    labels = host.split(".")
    if len(labels) < 2 or not all(_LABEL.fullmatch(label) for label in labels):
        return False
    if labels[-1].isdigit():
        return False  # numeric TLD: an IPv4 spelling, never a DNS name
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        pass
    return labels[-1] not in _PRIVATE_SUFFIXES and labels[0] != "localhost"


def tls_delegation_source(source) -> bool:
    return (
        isinstance(source, Origin)
        and source.scheme == "https"
        and source.port == 443
        and _pull_cdn_host(source.host)
    )


def delegation_source(source) -> bool:
    return isinstance(source, Origin) and (
        (source.scheme, source.host, source.port) in DELEGATION_SOURCES
        or (source.scheme == "http" and source.port == 80 and _pull_cdn_host(source.host))
    )


def _original_target(url: str) -> str:
    parsed = urlsplit(url)
    # Keep signed path/query bytes, including a deliberately empty '?' suffix.
    return (parsed.path or "/") + ("?" + parsed.query if "?" in url else "")


class EntertainmentLivePolicy:
    """A fresh instance belongs to one capture; successful delegation is spent."""

    policy_id = "entertainment-live-delegation-v6"

    def __init__(self, allowed_domains, *, allow_http=True):
        self._base = NetworkPolicy(tuple(allowed_domains), allow_http=allow_http)
        self._delegation_used = False
        self._lock = Lock()

    def parse(self, url: str) -> Origin:
        if type(url) is not str:
            raise MediaError("invalid_locator")
        origin = self._base.parse(url)
        return Origin(origin.scheme, origin.host, origin.port, _original_target(url))

    def parse_observed_http_redirect(self, source: Origin, url: str) -> Origin:
        """Parse, never authorize, an exact source's canonical IPv4 target.

        No status is supplied to this hook: the existing network engine invokes
        it only for its verified HTTP 302 branch. Other 3xx-to-IP responses stay
        rejected by that engine. No TLS or domain ownership claim is made here.
        """
        if not delegation_source(source):
            raise MediaError("host_not_allowed")
        if type(url) is not str or "#" in url:
            raise MediaError("invalid_locator")
        try:
            parsed = urlsplit(url)
            host = parsed.hostname
            address = ipaddress.IPv4Address(host)
            if (
                parsed.scheme != "http"
                or str(address) != host
                or parsed.netloc not in (host, host + ":80")
                or parsed.username is not None
                or parsed.password is not None
                or parsed.port not in (None, 80)
            ):
                raise ValueError
        except (ValueError, TypeError):
            raise MediaError("host_not_allowed") from None
        public_ip(host)
        # Reuse the original URL/port/playlist rules without widening _base.
        origin = NetworkPolicy(
            (host,), allow_http=self._base.allow_http, allow_ip_literals=True, allowed_ports=(80,)
        ).parse(url)
        target = Origin(origin.scheme, origin.host, origin.port, _original_target(url))
        self._spend_delegation()
        return target

    def parse_tls_redirect(self, source: Origin, url: str) -> Origin:
        """Parse, never authorize, one HTTPS pull node's HTTPS 302 to another domain.

        The engine calls this only for a 302 read from the pinned, TLS-authenticated
        source connection. Connecting to the returned origin still verifies the
        target certificate for its own hostname and refuses any non-public DNS
        answer. Never promotes the target to an initial source.
        """
        if not tls_delegation_source(source):
            raise MediaError("host_not_allowed")
        if type(url) is not str or "#" in url:
            raise MediaError("invalid_locator")
        try:
            parsed = urlsplit(url)
            host = parsed.hostname
            port = parsed.port
        except (ValueError, TypeError):
            raise MediaError("host_not_allowed") from None
        if (
            parsed.scheme != "https"
            or parsed.username is not None
            or parsed.password is not None
            or port not in (None, 443)
            or parsed.netloc not in (host, f"{host}:443")
            or not _canonical_dns_name(host)
        ):
            raise MediaError("host_not_allowed")
        # Reuse the URL grammar (length, control bytes, playlists) for this one host.
        origin = NetworkPolicy((host,), allowed_ports=(443,)).parse(url)
        if origin.scheme != "https" or origin.host != host:
            raise MediaError("host_not_allowed")
        target = Origin(origin.scheme, origin.host, origin.port, _original_target(url))
        self._spend_delegation()
        # Host names only (never path/query): lets journald confirm real c13-style hops.
        log.info("live media tls delegation source=%s target=%s", source.host, host)
        return target

    def _spend_delegation(self):
        with self._lock:
            if self._delegation_used:
                raise MediaError("host_not_allowed")
            self._delegation_used = True


def live_media_policy(allowed_domains, *, allow_http=True) -> EntertainmentLivePolicy:
    """Factory used once for each new entertainment capture, never shared."""
    return EntertainmentLivePolicy(allowed_domains, allow_http=allow_http)
