"""First-step public lookup only. Search summaries never become account identity."""

import asyncio
import re
from urllib.parse import urlsplit
from uuid import uuid4

from .account_lookup import SEC_UID, douyin_input, profile_url_key
from .store import now

VERSION = "douyin-lookup-v1"
# the exact 抖音号 step (exact profile + profile check) gets its own share of the
# shared 20 s budget. An unknown handle can take ~5 s to answer 400; the rest is left for the
# existing search fallback.
EXACT_SECONDS = 8


class LookupError(ValueError):
    pass


def numeric(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,32}", value) and int(value) > 0
        else None
    )


def business_ok(data):
    for field, allowed in (("status_code", (0,)), ("code", (0, 200))):
        if field in data and (type(data[field]) is not int or data[field] not in allowed):
            raise LookupError("public_source_rejected")


def profile_identity(result, sec):
    data = result.get("data")
    if not isinstance(data, dict):
        raise LookupError("public_response_invalid")
    business_ok(data)
    user = data.get("user")  # WebV4 live_user is deliberately not a profile identity source.
    if not isinstance(user, dict) or not user:
        raise LookupError("public_response_invalid")
    if user.get("sec_uid") != sec or not numeric(user.get("uid")):
        raise LookupError("profile_identity_mismatch")
    return user


def exact_target(result):
    """sec_uid and current 抖音号 from the exact-handle profile (web profile v2).

    The answer carries no uid, so it is only a pointer: identity still comes from the
    independent profile check in ``lookup_profile``.
    """
    data = result.get("data")
    if not isinstance(data, dict):
        raise LookupError("public_response_invalid")
    business_ok(data)
    user = data.get("user_info")
    if not isinstance(user, dict):
        raise LookupError("public_response_invalid")
    sec, handle = user.get("sec_uid"), user.get("unique_id")
    if not isinstance(sec, str) or not SEC_UID.fullmatch(sec):
        raise LookupError("profile_identity_unverified")
    if not isinstance(handle, str) or not handle.strip():
        raise LookupError("public_response_invalid")
    return {"sec_uid": sec, "unique_id": handle}


def lookup_avatar(user):
    """Choose a browser image already supplied by the data source; never rewrite signed URLs."""
    unknown = []
    for field in (
        "avatar_thumb",
        "avatar_medium",
        "avatar_168x168",
        "avatar_300x300",
        "avatar_larger",
        "avatar_url",
    ):
        value = user.get(field)
        urls = value.get("url_list", []) if isinstance(value, dict) else [value]
        if not isinstance(urls, list):
            continue
        for url in urls:
            if not isinstance(url, str):
                continue
            try:
                parsed = urlsplit(url)
                host = parsed.hostname or ""
                if (
                    parsed.scheme != "https"
                    or parsed.username
                    or parsed.password
                    or parsed.port not in (None, 443)
                    or not any(
                        host == family or host.endswith("." + family)
                        for family in ("douyinpic.com", "douyincdn.com")
                    )
                ):
                    continue
            except ValueError:
                continue
            path = parsed.path.lower()
            if path.endswith((".jpeg", ".jpg", ".png", ".webp", ".gif")):
                return url
            if not path.endswith((".heic", ".heif")):
                unknown.append(url)
    return unknown[0] if unknown else None


def summary_count(user, *keys):
    for key in keys:
        value = user.get(key)
        if type(value) is int and 0 <= value < 10**10:
            return value
    return None


def summaries(result, source):
    data = result.get("data")
    if not isinstance(data, dict):
        raise LookupError("public_response_invalid")
    business_ok(data)
    page = (
        data.get("data") if source == "billboard" and isinstance(data.get("data"), dict) else data
    )
    business_ok(page)
    rows = page.get("user_list")
    if not isinstance(rows, list):
        raise LookupError("public_response_invalid")
    values = []
    seen = set()
    for row in rows[:20]:
        if not isinstance(row, dict):
            continue
        user = row.get("user_info") if isinstance(row.get("user_info"), dict) else row
        sec = user.get("sec_uid") or user.get("sec_user_id")
        if not sec and isinstance(user.get("user_id"), str) and SEC_UID.fullmatch(user["user_id"]):
            sec = user["user_id"]
        if not isinstance(sec, str) or not SEC_UID.fullmatch(sec) or sec in seen:
            continue
        seen.add(sec)
        image = lookup_avatar(user)
        values.append(
            {
                "id": "dy-lookup-" + uuid4().hex,
                "platform": "douyin",
                "sec_uid": sec,
                "uid": numeric(user.get("uid")),
                "nickname": user.get("nickname") or user.get("nick_name") or "昵称未返回",
                "handle": "",
                "summary_unique_hint": user.get("unique_id")
                if isinstance(user.get("unique_id"), str)
                else "",
                "bio": user.get("signature") or "",
                "avatar": image,
                "url": "https://www.douyin.com/user/" + sec,
                "followers": None,
                "declared_works": None,
                # K12: the search summary's own counts, shown as approximate until the profile
                # check; identity and the confirmed numbers still come from that check.
                "summary_followers": summary_count(user, "follower_count", "fans_cnt"),
                "summary_works": summary_count(user, "aweme_count", "publish_cnt"),
                "source": "public_search_summary",
                "searched_at": result.get("_fetched_at") or now(),
                "lookup_match": "nickname_candidate",
                "lookup_incomplete": bool(page.get("has_more")),
                "lookup_verification": {
                    "status": "summary",
                    "version": VERSION,
                    "token": uuid4().hex,
                    "source": source,
                },
            }
        )
    if rows and not values:
        raise LookupError("profile_identity_unverified")
    return values


async def lookup_profile(provider, owner, sec):
    from .providers import ProviderError

    try:
        return await _lookup_profile(provider, owner, sec)
    except TimeoutError:
        raise ProviderError("public_timeout") from None


async def _lookup_profile(provider, owner, sec):
    from .providers import ProviderError

    if not isinstance(sec, str) or not SEC_UID.fullmatch(sec):
        raise ProviderError("profile_identity_unverified")
    async with asyncio.timeout(14):
        for op in ("dy_lookup_profile_app", "dy_lookup_profile_web"):
            try:
                raw = await provider.public(owner, op, {"sec_user_id": sec})
                user = profile_identity(raw, sec)
                value = provider.normalize_profile(raw, "douyin", sec)
                value["handle"] = (
                    user.get("unique_id") if isinstance(user.get("unique_id"), str) else ""
                )
                value["public_handles"] = [value["handle"]] if value["handle"] else []
                value["avatar"] = lookup_avatar(user)
                return {
                    **value,
                    "source": "public_profile",
                    "lookup_verification": {
                        "status": "verified",
                        "version": VERSION,
                        "source": op,
                        "token": uuid4().hex,
                    },
                }
            except (ProviderError, LookupError) as error:
                if str(error) in (
                    "profile_identity_mismatch",
                    "profile_identity_unverified",
                ) or op.endswith("web"):
                    raise ProviderError(str(error)) from None
    raise ProviderError("public_timeout")


def rank_for_handle(candidates, value):
    """Order search summaries for a typed 抖音号: likely exact matches first.

    The search summary's unique_id can be an old handle (see lookup-speed delivery), so a
    match only moves the candidate up and is shown as "待主页核对"; identity still comes
    from the independent profile check. Stable sort keeps the platform order otherwise.
    """
    key = value.casefold()

    def match(c):
        hint = (c.get("summary_unique_hint") or "").casefold()
        nickname = str(c.get("nickname") or "").casefold()
        if hint and hint == key:
            return "exact"
        if nickname == key:
            return "nickname"
        if (hint and key in hint) or key in nickname:
            return "partial"
        return None

    # "partial" only gets a badge: it must not push the platform's own first hit out of the
    # two profile checks (the real account's summary handle can be old or missing).
    order = {"exact": 0, "nickname": 1}
    ranked = [{**c, "summary_handle_match": match(c)} for c in candidates]
    return sorted(ranked, key=lambda c: order.get(c["summary_handle_match"], 2))


def verify_order(ranked, original):
    """At most two profile checks: the best match first, then the platform's first hit."""
    picks = ranked[:1]
    for c in original[:1] + ranked[1:]:
        if len(picks) == 2:
            break
        if all(p["id"] != c["id"] for p in picks):
            picks.append(c)
    return picks


def numeric_neighbour(candidate, value, checked_handles):
    """A different all-digit 抖音号 returned for an all-digit query.

    For an auto-assigned numeric 抖音号 the DOU+ index answers with accounts whose numbers
    share a prefix (10000000012 for 10000000047). Those are never the typed account, and
    listing a dozen of them reads as "found something". An alphanumeric summary hint can be
    an old handle (letters and digits against digits only), so only digit-vs-digit mismatches are dropped.
    """
    if not value.isdigit() or candidate.get("summary_handle_match"):
        return False
    hint = candidate.get("summary_unique_hint") or ""
    checked = checked_handles.get(candidate["id"])
    if checked is not None and checked.isdigit() and checked != value and not hint:
        return True  # the profile check itself showed another numeric 抖音号
    return hint.isdigit() and value not in hint and (checked is None or checked != value)


async def share_target(provider, owner, url):
    """sec_uid behind a v.douyin.com share link: from the data source."""
    from .providers import ProviderError

    expand = getattr(provider, "expand_share_link", None)
    location = None
    if expand:
        try:
            async with asyncio.timeout(3):  # leave the shared 20 s budget for the data source
                location = await expand(url)
        except TimeoutError:
            location = None
    if location:
        key = profile_url_key(location)
        if key == "not_profile":
            raise ProviderError("account_share_not_profile")
        if key:
            return key
    raw = await provider.public(owner, "dy_lookup_resolve", {"url": url})
    value = raw.get("data")
    if not isinstance(value, str) or not SEC_UID.fullmatch(value):
        raise ProviderError("profile_identity_unverified")
    return value


def drop_profile_cache(invalidate, owner, sec):
    """Drop both cached profile checks of one account (workspace errors propagate)."""
    for op in ("dy_lookup_profile_app", "dy_lookup_profile_web"):
        invalidate(owner, op, {"sec_user_id": sec})


async def handle_exact(provider, owner, value, verified):
    """Exact 抖音号 first. None means "fall back to the search", never an error.

    Every verified profile is kept in ``verified`` (by sec_uid) so the search fallback can
    reuse it instead of checking the same account twice.

    The profile-check cache never expires, so an account that changed its 抖音号 after it
    was cached would keep showing the old one. When the exact answer itself carries the
    typed 抖音号 but the checked profile shows another one, that account's two profile
    caches are dropped and it is checked once more within the same deadline.
    """
    from .providers import ProviderError

    def same(full):
        return full["handle"].casefold() == value.casefold()

    try:
        async with asyncio.timeout(EXACT_SECONDS):
            raw = await provider.public(owner, "dy_lookup_exact", {"unique_id": value})
            target = exact_target(raw)
            sec = target["sec_uid"]
            full = await lookup_profile(provider, owner, sec)
            verified[sec] = full
            invalidate = getattr(provider, "invalidate_public_cache", None)
            # Only when the exact answer itself carries the typed 抖音号 is the cached
            # profile suspected stale; otherwise the account simply is not this handle.
            if not same(full) and invalidate and target["unique_id"].casefold() == value.casefold():
                verified.pop(sec)  # the cached copy is no longer trusted
                drop_profile_cache(invalidate, owner, sec)
                full = await lookup_profile(provider, owner, sec)
                verified[sec] = full
    except (ProviderError, LookupError, TimeoutError):
        # Cancellation from the outer deadline passes through as CancelledError, so it is
        # never swallowed here as this step's own timeout.
        return None
    if not same(full):
        return None
    return {**full, "lookup_match": "handle_exact", "lookup_incomplete": False}


async def resolve(provider, owner, query):
    from .providers import ProviderError

    try:
        kind, value = douyin_input(query)
    except ValueError as error:
        raise ProviderError(str(error)) from None
    candidates = []
    rejected = set()
    checked_handles = {}
    verified = {}
    try:
        async with asyncio.timeout(20):
            if kind == "share_url":
                value = await share_target(provider, owner, value)
                kind = "sec_uid"
            if kind == "sec_uid":
                return [
                    {
                        **await lookup_profile(provider, owner, value),
                        "lookup_match": "profile_link",
                        "lookup_incomplete": False,
                    }
                ]
            if kind == "handle":
                exact = await handle_exact(provider, owner, value, verified)
                if exact:
                    return [exact]
            try:
                raw = await provider.public(
                    owner, "dy_lookup_search", {"keyword": value, "count": 20, "cursor": 0}
                )
                candidates = summaries(raw, "douplus")
            except (ProviderError, LookupError):
                raw = await provider.public(
                    owner, "dy_lookup_search_billboard", {"keyword": value, "cursor": 0}
                )
                candidates = summaries(raw, "billboard")
            if kind == "nickname":
                return candidates
            ranked = rank_for_handle(candidates, value)
            checks = verify_order(ranked, candidates)
            candidates = ranked
            for candidate in checks:
                try:
                    full = verified.get(candidate["sec_uid"]) or await lookup_profile(
                        provider, owner, candidate["sec_uid"]
                    )
                    if candidate["uid"] and candidate["uid"] != full["uid"]:
                        raise ProviderError("profile_identity_mismatch")
                    checked_handles[candidate["id"]] = full["handle"]
                    if full["handle"].casefold() == value.casefold():
                        return [
                            {**full, "lookup_match": "handle_exact", "lookup_incomplete": False}
                        ]
                except (ProviderError, TimeoutError) as error:
                    if str(error) == "profile_identity_mismatch":
                        rejected.add(candidate["id"])
            candidates = [
                c
                for c in candidates
                if c["id"] not in rejected and not numeric_neighbour(c, value, checked_handles)
            ]
            if rejected and not candidates:
                raise ProviderError("profile_identity_mismatch")
            if value.isdigit():
                # W-4：纯数字按抖音号精确查。主页没核对上时，只留搜索摘要里抖音号或
                # 昵称和输入完全一致的（标「待核对」），不列一串无关账号；一个都没有就空着，
                # 页面给三步图示。
                # 主页已经核对过、看到的是另一个抖音号的，不再列（摘要里的抖音号是旧的）。
                candidates = [
                    c
                    for c in candidates
                    if c.get("summary_handle_match") == "nickname"
                    or (
                        c.get("summary_handle_match") == "exact"
                        and checked_handles.get(c["id"], value).casefold() == value.casefold()
                    )
                ]
                if not candidates:
                    return []
            return [{**c, "lookup_match": "nickname_ambiguous"} for c in candidates]
    except TimeoutError:
        candidates = [
            c
            for c in candidates
            if c["id"] not in rejected
            and not (kind == "handle" and numeric_neighbour(c, value, checked_handles))
            and not (
                kind == "handle"
                and value.isdigit()
                and not (
                    c.get("summary_handle_match") == "nickname"
                    or (
                        c.get("summary_handle_match") == "exact"
                        and checked_handles.get(c["id"], value).casefold() == value.casefold()
                    )
                )
            )
        ]
        if rejected and not candidates:
            raise ProviderError("profile_identity_mismatch") from None
        if candidates:
            return [
                {**c, "lookup_match": "nickname_ambiguous", "lookup_incomplete": True}
                for c in candidates
            ]
        raise ProviderError("public_timeout") from None
    except LookupError as error:
        raise ProviderError(str(error)) from None
