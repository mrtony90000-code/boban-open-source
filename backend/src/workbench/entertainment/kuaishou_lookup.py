"""Kuaishou first-step lookup: search summaries first, one bounded check, check again on pick.

Same shape as ``douyin_lookup``: a search summary is shown at once
and marked 待核对, never taken as identity. At most one profile check runs during the query
(the summary that carries the platform's 快手号 match, or whose 快手号 equals the input),
and the account the user picks is checked again on its own before it is confirmed.
"""

import asyncio
import re
import unicodedata
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from .account_lookup import KUAISHOU_HOSTS
from .store import now

VERSION = "kuaishou-lookup-v1"
# The whole query answers within this, search and the one exact-match check included.
LOOKUP_SECONDS = 20
# The single exact-match check during a query; the summaries are already in hand by then.
EXACT_CHECK_SECONDS = 8
# Below this much time left in the whole query the exact-match check is skipped and the
# summaries are returned as they are (a late check used to lose them all).
MIN_CHECK_SECONDS = 2
# The check made when the user picks a summary (Douyin uses the same 14 s).
PICK_CHECK_SECONDS = 14
# A link / numeric id check that the data service answers slowly must
# not hold the page for the whole budget. A link gets this long, then falls back to a
# candidate built from the link itself; a numeric id is searched first (the search knows ids).
LINK_CHECK_SECONDS = 8
ID_SEARCH_SECONDS = 8
# Profile-check failures that only mean "could not read it now" (not a wrong account).
UNREAD_CODES = frozenset({"public_timeout", "public_unavailable", "public_response_invalid"})
SHORT_HOSTS = {"v.kuaishou.com", "v.m.chenzhongtech.com"}
EID = re.compile(r"3x[a-z0-9]{10,25}")
_URL_CHARS = r"[A-Za-z0-9\-._~:/?#@!$&()*+;=%]"
URL = re.compile(
    r"https?://" + _URL_CHARS + "+"
    r"|(?<![A-Za-z0-9@._/:-])(?:[A-Za-z0-9-]+\.)*(?:kuaishou|chenzhongtech|gifshow|kwai)\.com/"
    + _URL_CHARS
    + "*",
    re.IGNORECASE,
)
TRAILING = "，。,.!！?？)）]】;；:：'\"》>"
AVATAR_HOSTS = ("yximgs.com", "kwimgs.com", "kwai.net", "kwaicdn.com")


class LookupError(ValueError):
    pass


def _host_ok(host, families):
    host = (host or "").lower()
    return any(host == f or host.endswith("." + f) for f in families)


def ks_host(host):
    return bool(host) and bool(KUAISHOU_HOSTS.search(host.lower()))


def profile_url_key(url):
    """(kind, value) from a Kuaishou profile/live-room URL; ("not_profile", "") for a work.

    Only the path counts: share links carry the *sharer's* id in ``userId=``, so query
    parameters are never read as the account.
    """
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme not in ("http", "https")
        or not ks_host(host)
        or parsed.username
        or parsed.password
        or parsed.port
    ):
        return None
    path = unquote(parsed.path).rstrip("/")
    match = re.fullmatch(r"/(profile|fw/user|u)/([A-Za-z0-9_.-]{1,64})", path)
    if match:
        where, key = match[1], match[2]
        if key.isdigit():
            return "user_id", key
        if EID.fullmatch(key):
            return "eid", key
        if where == "u":
            # live.kuaishou.com/u/<快手号>: a visible handle, matched through the search.
            return "handle", key
        return "eid", key
    if re.match(r"/(?:fw/)?(?:photo|short-video|long-video|video|live)(?:/|$)", path):
        return "not_profile", ""
    return None


def kuaishou_input(value):
    """(kind, value): share_url / user_id / eid / handle / nickname. Raises ValueError."""
    text = unicodedata.normalize("NFKC", value or "").strip().lstrip("﻿")
    urls = []
    for found in URL.findall(text):
        url = "https://" + re.sub(r"^https?://", "", found.rstrip(TRAILING), flags=re.IGNORECASE)
        if url not in urls:
            urls.append(url)
    if urls:
        if len(urls) != 1:
            raise ValueError("account_query_ambiguous")
        url = urls[0]
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if not ks_host(host) or parsed.username or parsed.password or parsed.port:
            raise ValueError("account_url_invalid")
        key = profile_url_key(url)
        if key is None and host in SHORT_HOSTS and parsed.path.strip("/"):
            return "share_url", url
        if key is None:
            raise ValueError("account_url_invalid")
        if key[0] == "not_profile":
            raise ValueError("account_share_not_profile")
        return key
    text = re.sub(r"^快手(?:号|ID)\s*[:：]\s*", "", text, flags=re.IGNORECASE).strip()
    text = text.removeprefix("@").strip()
    if not text:
        raise ValueError("account_query_invalid")
    if text.isdigit() and text.isascii():
        return "user_id", text
    if EID.fullmatch(text):
        return "eid", text
    return ("handle" if re.fullmatch(r"[A-Za-z0-9_.-]+", text) else "nickname"), text


def ks_avatar(user):
    """A browser-safe https avatar from a Kuaishou user: http is upgraded (the image CDNs
    answer https), only the known image hosts are kept."""
    values = []
    for field in ("headurl", "headUrl", "head_url"):
        if isinstance(user.get(field), str):
            values.append(user[field])
    for field in ("headurls", "headUrls"):
        items = user.get(field)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("url"), str):
                    values.append(item["url"])
                elif isinstance(item, str):
                    values.append(item)
    for url in values:
        url = url.strip()
        if url.lower().startswith("http://"):
            url = "https://" + url[7:]
        try:
            parsed = urlsplit(url)
        except ValueError:
            continue
        if (
            parsed.scheme == "https"
            and not parsed.username
            and not parsed.password
            and parsed.port in (None, 443)
            and _host_ok(parsed.hostname, AVATAR_HOSTS)
        ):
            return url
    return None


_EID_KEYS = ("eid", "userEid", "user_eid")


def ks_eid(user):
    """The account's homepage id (3x…) from an eid field of the user block itself, or None.

    only the user block's own eid field counts. Other parts of a search row and
    nested links (a work, a prefetch block, a share link) may name someone else, and a wrong
    eid would point the live-room connection at another streamer."""
    if not isinstance(user, dict):
        return None
    for key in _EID_KEYS:
        found = user.get(key)
        if isinstance(found, str) and EID.fullmatch(found):
            return found
    return None


def homepage(eid):
    return "https://www.kuaishou.com/profile/" + eid if eid else None


def _count(value):
    if type(value) is int and 0 <= value < 10**10:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value.strip()):
        return int(value.strip())
    # Real search rows write large counts as "2.5k" / "1.2w" / "3.4万": kept as approximate
    # (the summary numbers are shown as 约 anyway).
    if isinstance(value, str):
        match = re.fullmatch(r"([0-9]{1,6}(?:\.[0-9]{1,2})?)\s*([kKwW万])", value.strip())
        if match:
            scale = 1000 if match[2] in "kK" else 10000
            return int(round(float(match[1]) * scale))
    return None


def _uid(value):
    value = str(value) if type(value) is int else value
    return value if isinstance(value, str) and re.fullmatch(r"[0-9]{1,32}", value) else None


def summaries(result):
    """Search rows as summary candidates (待核对). The data service's own 快手号 match mark
    is kept so the caller can pin that row."""
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict):
        raise LookupError("public_response_invalid")
    rows = data.get("mixFeeds")
    if rows is None:
        rows = data.get("users")
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise LookupError("public_response_invalid")
    values, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        user = row.get("user") if isinstance(row.get("user"), dict) else row
        uid = _uid(user.get("user_id") if "user_id" in user else user.get("userId"))
        name = user.get("user_name") or user.get("userName") or user.get("nickname")
        if not uid or not isinstance(name, str) or not name.strip() or uid in seen:
            continue
        seen.add(uid)
        handle = user.get("kwaiId") if isinstance(user.get("kwaiId"), str) else ""
        # The user block first: the row may also carry other people (e.g. a work's author).
        eid = ks_eid(user)
        exact_mark = any(
            isinstance(v, str) and ("快手号匹配" in v or "Kwai ID Match" in v)
            for v in (
                row.get("hint"),
                row.get("exactMatchTip"),
                user.get("hint"),
                user.get("exactMatchTip"),
            )
        )
        values.append(
            {
                "id": "ks-lookup-" + uuid4().hex,
                "platform": "kuaishou",
                "uid": uid,
                "nickname": name.strip(),
                "handle": "",
                "summary_unique_hint": handle.strip(),
                "bio": user.get("user_text") if isinstance(user.get("user_text"), str) else "",
                "avatar": ks_avatar(user),
                "eid": eid,
                "url": homepage(eid),
                "followers": None,
                "declared_works": None,
                "summary_followers": _count(user.get("fansCount")),
                "summary_works": _count(user.get("photoCount")),
                "summary_exact_mark": exact_mark,
                "source": "public_search_summary",
                "searched_at": result.get("_fetched_at") or now(),
                "lookup_match": "nickname_candidate",
                "lookup_incomplete": False,
                "lookup_verification": {
                    "status": "summary",
                    "version": VERSION,
                    "token": uuid4().hex,
                    "source": "search",
                },
            }
        )
        if len(values) == 20:
            break
    return values


def profile_identity(result, key):
    """The profile behind ``key``. A numeric key must come back as itself; for an eid key
    the answer is only "the account the data service returns for this link" and is shown
    for the user to confirm (the answer carries no eid to compare)."""
    data = result.get("data")
    if not isinstance(data, dict):
        raise LookupError("public_response_invalid")
    profile = data.get("userProfile") if isinstance(data.get("userProfile"), dict) else {}
    user = profile.get("profile") if isinstance(profile.get("profile"), dict) else None
    if not user:
        raise LookupError("profile_identity_unverified")
    uid = _uid(user.get("user_id"))
    if not uid or int(uid) <= 0:
        raise LookupError("profile_identity_unverified")
    if str(key).isdigit() and uid != str(key):
        raise LookupError("profile_identity_mismatch")
    # An answer that names its own homepage id must name the one asked for.
    returned = ks_eid(user)
    if returned and EID.fullmatch(str(key)) and returned != key:
        raise LookupError("profile_identity_mismatch")
    return profile, user, uid


def normalize(result, key, *, source):
    profile, user, uid = profile_identity(result, key)
    counts = profile.get("ownerCount") if isinstance(profile.get("ownerCount"), dict) else {}
    handle = user.get("kwaiId") if isinstance(user.get("kwaiId"), str) else ""
    # The eid the user pasted is kept as this candidate's homepage id (the user confirms the
    # account by sight); for a numeric key, whatever homepage id the answer itself carries.
    eid = key if EID.fullmatch(str(key)) else ks_eid(user)
    return {
        "id": "ks-" + uid,
        "platform": "kuaishou",
        "uid": uid,
        "eid": eid,
        "nickname": user.get("user_name") or "未返回昵称",
        "handle": handle,
        "bio": user.get("user_text") or user.get("description") or "",
        "avatar": ks_avatar(user),
        "url": homepage(eid),
        "followers": _count(counts.get("fan")),
        "declared_works": _count(counts.get("photo_public")),
        "source": "public_profile",
        "checked_at": result.get("_fetched_at") or now(),
        "lookup_verification": {
            "status": "verified",
            "version": VERSION,
            "source": source,
            "token": uuid4().hex,
        },
    }


# The data service now and then answers a lookup with an HTTP error
# (4xx/5xx) that works again right after.
# One more try, only while enough of the budget is left for a whole attempt.
RETRY_CODES = frozenset({"public_unavailable"})
RETRY_MIN_SECONDS = 6


async def public_retry(provider, owner, operation, query, deadline):
    """``provider.public`` with one retry on a data-service HTTP error, never past
    ``deadline`` (event-loop time): the retry only starts with ≥ RETRY_MIN_SECONDS left."""
    from .providers import ProviderError

    try:
        return await provider.public(owner, operation, query)
    except ProviderError as error:
        left = deadline - asyncio.get_running_loop().time()
        if str(error) not in RETRY_CODES or left < RETRY_MIN_SECONDS:
            raise
    return await provider.public(owner, operation, query)


async def lookup_profile(provider, owner, key, *, seconds=None, source="profile"):
    from .providers import ProviderError

    seconds = PICK_CHECK_SECONDS if seconds is None else seconds
    if not isinstance(key, str) or not (key.isdigit() or EID.fullmatch(key)):
        raise ProviderError("profile_identity_unverified")
    try:
        async with asyncio.timeout(seconds) as limit:
            raw = await public_retry(
                provider, owner, "ks_lookup_profile", {"user_id": key}, limit.when()
            )
            return normalize(raw, key, source=source)
    except TimeoutError:
        raise ProviderError("public_timeout") from None
    except LookupError as error:
        raise ProviderError(str(error)) from None


# Confirming a search pick waits for its homepage check, and the data service
# sometimes takes 10 s+ for one account. For a strong pick (「ID 一致」, or a 快手号 match
# whose check did not finish within the lookup), that check starts in the background as soon
# as the lookup answers. Confirming then joins the same check — no second call — or finds its
# answer in the 10-minute lookup cache. The check is never skipped: a pick that was not
# checked yet is checked at confirm as before.
PREFETCH_MAX = 64
# (provider, owner, uid) -> asyncio.Task. Keyed by the provider object itself (not id(), which
# can be reused after it is collected); a task of another event loop is never joined.
_prefetch = {}


def prefetch_check(provider, owner, uid):
    """Start the pick check for ``uid`` in the background (once per provider/owner/uid)."""
    if not isinstance(uid, str) or not uid.isdigit():
        return
    loop = asyncio.get_running_loop()
    key = (provider, owner, uid)
    running = _prefetch.get(key)
    if running is not None and not running.done() and running.get_loop() is loop:
        return
    for old in [k for k, task in _prefetch.items() if task.done() or task.get_loop() is not loop]:
        _prefetch.pop(old, None)
    if len(_prefetch) >= PREFETCH_MAX:
        return

    async def check():
        return await lookup_profile(provider, owner, uid, source="pick")

    task = loop.create_task(check())
    # A failed background check is simply redone at confirm; never an unhandled error.
    task.add_done_callback(lambda done: done.cancelled() or done.exception())
    _prefetch[key] = task


IDENTITY_CODES = frozenset({"profile_identity_mismatch", "profile_identity_unverified"})


async def pick_check(provider, owner, uid):
    """The check made when the user confirms a summary pick.

    A background check of the same uid that is still running is joined (no second call). A
    finished one is not reused as such: its answer is in the 10-minute lookup cache, which
    keeps the freshness rule. A background answer naming someone else is final;
    one that only timed out or failed is checked again within what is left of the limit.
    """
    from .providers import ProviderError

    loop = asyncio.get_running_loop()
    key = (provider, owner, uid)
    task = _prefetch.get(key)
    began = loop.time()
    if task is not None and not task.done() and task.get_loop() is loop:
        try:
            result = await asyncio.wait_for(asyncio.shield(task), PICK_CHECK_SECONDS)
        except ProviderError as error:
            if str(error) in IDENTITY_CODES:
                _prefetch.pop(key, None)
                raise
        except asyncio.CancelledError:
            # The background check itself was cancelled (e.g. shutting down): check again.
            # A cancellation of this confirm request goes on as a cancellation.
            current = asyncio.current_task()
            if not task.cancelled() or (current is not None and current.cancelling()):
                raise
        except Exception:  # noqa: BLE001 - timed out or failed: check again below
            pass
        else:
            _prefetch.pop(key, None)
            return result
    _prefetch.pop(key, None)
    left = min(
        PICK_CHECK_SECONDS, max(MIN_CHECK_SECONDS, PICK_CHECK_SECONDS - (loop.time() - began))
    )
    return await lookup_profile(provider, owner, uid, seconds=left, source="pick")


async def share_target(provider, owner, url):
    """Where a v.kuaishou.com share link points: the free redirect only (no paid call)."""
    from .providers import ProviderError

    expand = getattr(provider, "expand_share_link", None)
    for _hop in range(2):
        location = None
        if expand:
            try:
                async with asyncio.timeout(4):
                    location = await expand(url, hosts=ks_host)
            except TimeoutError:
                location = None
        if not location:
            break
        key = profile_url_key(location)
        if key and key[0] == "not_profile":
            raise ProviderError("account_share_not_profile")
        if key:
            return key
        host = (urlsplit(location).hostname or "").lower()
        if host not in SHORT_HOSTS:
            break
        url = location
    raise ProviderError("account_share_unexpanded")


def link_unread(eid):
    """A link whose homepage could not be read now: a summary-type candidate with only the
    link's homepage id. It is never confirmed as it is (service.confirm refuses it, store
    requires a uid): the page offers 「再读一次主页」, and the user confirms the account only
    once its avatar and name were read and shown."""
    return {
        "id": "ks-lookup-" + uuid4().hex,
        "platform": "kuaishou",
        "uid": None,
        "nickname": "链接里的快手账号",
        "handle": "",
        "summary_unique_hint": "",
        "bio": "主页资料暂时没读到，点下面「再读一次主页」再查一次。",
        "avatar": None,
        "eid": eid,
        "url": homepage(eid),
        "followers": None,
        "declared_works": None,
        "summary_followers": None,
        "summary_works": None,
        "summary_exact_mark": False,
        "summary_handle_match": None,
        "source": "homepage_link",
        "searched_at": now(),
        "lookup_match": "link_unread",
        "lookup_incomplete": True,
        "lookup_verification": {
            "status": "summary",
            "version": VERSION,
            "token": uuid4().hex,
            "source": "link",
        },
    }


def rank(candidates, value):
    key = value.casefold()

    def match(c):
        hint = (c.get("summary_unique_hint") or "").casefold()
        nickname = str(c.get("nickname") or "").casefold()
        if c.get("summary_exact_mark") or (hint and hint == key):
            return "exact"
        if nickname == key:
            return "nickname"
        if (hint and key in hint) or key in nickname:
            return "partial"
        return None

    order = {"exact": 0, "nickname": 1}
    ranked = [{**c, "summary_handle_match": match(c)} for c in candidates]
    return sorted(ranked, key=lambda c: order.get(c["summary_handle_match"], 2))


async def resolve(provider, owner, query):
    from .providers import ProviderError

    try:
        kind, value = kuaishou_input(query)
    except ValueError as error:
        raise ProviderError(str(error)) from None
    try:
        async with asyncio.timeout(LOOKUP_SECONDS) as budget:
            if kind == "share_url":
                kind, value = await share_target(provider, owner, value)

            def left():  # what is left of the whole lookup
                return max(0.1, budget.when() - asyncio.get_running_loop().time() - 0.2)

            if kind == "user_id":
                # The search answers an id with that account's summary (「用户ID匹配」), usually
                # in 2–4 s; the pick is checked on its own when the user confirms it.
                try:
                    # Its own limit, so a slow search still leaves the homepage check room
                    # (otherwise ~20 s before account_id_unread).
                    async with asyncio.timeout(min(ID_SEARCH_SECONDS, left())) as search_limit:
                        raw = await public_retry(
                            provider,
                            owner,
                            "ks_lookup_search",
                            {"keyword": value},
                            search_limit.when(),
                        )
                    same = [c for c in summaries(raw) if c["uid"] == value]
                except (ProviderError, LookupError, TimeoutError):
                    same = []
                if same:
                    prefetch_check(provider, owner, value)
                    return [
                        {
                            **same[0],
                            "summary_handle_match": None,
                            "lookup_match": "user_id_summary",
                        }
                    ]
                try:
                    full = await lookup_profile(
                        provider,
                        owner,
                        value,
                        seconds=min(PICK_CHECK_SECONDS, left()),
                        source="user_id",
                    )
                except ProviderError as error:
                    if str(error) in UNREAD_CODES:
                        raise ProviderError("account_id_unread") from None
                    raise
                return [{**full, "lookup_match": "profile_link", "lookup_incomplete": False}]
            if kind == "eid":
                try:
                    full = await lookup_profile(
                        provider,
                        owner,
                        value,
                        seconds=min(LINK_CHECK_SECONDS, left()),
                        source="link",
                    )
                except ProviderError as error:
                    if str(error) not in UNREAD_CODES:
                        raise
                    # Could not read the homepage now: offer the link itself to confirm by
                    # sight (opens the homepage); confirming checks it again.
                    return [link_unread(value)]
                # The returned account is a candidate for the user to recognise, not proof.
                return [{**full, "lookup_match": "link_candidate", "lookup_incomplete": False}]
            raw = await public_retry(
                provider, owner, "ks_lookup_search", {"keyword": value}, budget.when()
            )
            candidates = rank(summaries(raw), value)
            top = candidates[0] if candidates else None
            left = budget.when() - asyncio.get_running_loop().time() - 0.5
            seconds = min(EXACT_CHECK_SECONDS, left)
            checked = False
            if top and top["summary_handle_match"] == "exact" and seconds >= MIN_CHECK_SECONDS:
                checked = True
                try:
                    full = await lookup_profile(
                        provider, owner, top["uid"], seconds=seconds, source="search"
                    )
                    same = bool(full["handle"]) and full["handle"].casefold() == value.casefold()
                    nickname = str(full.get("nickname") or "").casefold() == value.casefold()
                    # Only checked facts: the eid is what the profile answer itself carries,
                    # and "快手号一致" stays only when the checked 快手号 really matches.
                    candidates[0] = {
                        **full,
                        "summary_handle_match": "exact"
                        if same
                        else "nickname"
                        if nickname
                        else None,
                        "lookup_match": "handle_exact" if same else "nickname_candidate",
                        "lookup_incomplete": False,
                    }
                except ProviderError as error:
                    if str(error) == "profile_identity_mismatch":
                        candidates.pop(0)
                    else:
                        checked = False  # could not be read in time: try again behind
            if top and top["summary_handle_match"] == "exact" and not checked:
                prefetch_check(provider, owner, top["uid"])
            return candidates
    except TimeoutError:
        raise ProviderError("public_timeout") from None
    except LookupError as error:
        raise ProviderError(str(error)) from None
