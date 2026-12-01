"""Stage A: bounded, cookie-free Douyin snapshot of audience and growth signals.

Every source is optional. A failed call is recorded as a named gap and never
blocks the others or the quick portrait. Values are normalized here so the
program (not the model) owns all numbers shown to the user.
"""

from __future__ import annotations

import asyncio
import json
import re
from datetime import UTC, datetime

GENDER = {"male": "男", "female": "女", "男": "男", "女": "女"}

# Billboard portrait options verified/expected by the interface report:
# 2 gender, 3 age, 4 province, 8 interest. Only option 2 was in the formal
# five-round test; the others are validated per call and recorded as gaps.
BILLBOARD_OPTIONS = {"gender": 2, "age": 3, "province": 4, "interest": 8}

INDEX_FIELDS = {
    "Gender": "gender",
    "Age": "age",
    "Province": "province",
    "City": "city",
    "CityLabel": "city_tier",
    "DeviceBrand": "device_brand",
    "DevicePrice": "device_price",
    "FirstTag": "interest",
}

XINGTU_TYPES = {
    1: "gender",
    2: "age",
    4: "province",
    8: "device_brand",
    32: "city_tier",
    64: "interest",
    256: "city",
    1024: "crowd",
}

SOURCE_LABELS = {
    # D2: Douyin's own data products are shown only as「抖音公开数据」.
    "billboard": "抖音公开数据·粉丝画像",
    "index": "抖音公开数据·粉丝画像",
    "xingtu": "抖音公开数据·粉丝画像",
}


class SourceGap(Exception):
    pass


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _label(dimension, name):
    name = str(name or "").strip()
    if dimension == "gender":
        return GENDER.get(name.lower(), name)
    return name


def normalize_distribution(dimension, items, tgi=None, *, limit=12):
    """Return [{name, share(0-1), tgi?}] sorted by share, shares re-normalized."""
    rows = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        name = _label(dimension, item.get("name", item.get("distribution_key")))
        value = _number(item.get("value", item.get("distribution_value")))
        if not name or value is None or value < 0:
            continue
        rows.append([name, value])
    total = sum(value for _, value in rows)
    if not rows or total <= 0:
        return []
    tgi_map = {}
    for item in tgi or []:
        if isinstance(item, dict):
            name = _label(dimension, item.get("name"))
            score = _number(item.get("value"))
            if name and score is not None:
                tgi_map[name] = round(score, 1)
    merged = {}
    for name, value in rows:
        merged[name] = merged.get(name, 0) + value
    result = [
        {
            "name": name,
            "share": round(value / total, 4),
            **({"tgi": tgi_map[name]} if name in tgi_map else {}),
        }
        for name, value in merged.items()
    ]
    result.sort(key=lambda row: (-row["share"], row["name"]))
    return result[:limit]


def _json_list(value):
    if isinstance(value, list):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except ValueError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _inner(raw):
    """data source wraps vendor payloads; billboard nests {code, data} inside data."""
    data = raw.get("data") if isinstance(raw, dict) else None
    if isinstance(data, dict) and "code" in data and "data" in data:
        if data.get("code") not in (0, "0", None):
            raise SourceGap("vendor_rejected")
        return data.get("data")
    return data


def parse_growth(raw, uid):
    data = _inner(raw) or {}
    rows = data.get("userlist_resp") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        raise SourceGap("empty")
    row = rows[0]
    fields = {
        "new_fans": "new_fans_count",
        "new_likes": "new_like_count",
        "new_comments": "new_comment_count",
        "new_shares": "new_share_conut",
        "new_works": "new_item_count",
        "fans_total": "fans_count",
        "likes_total": "like_count",
        "works_total": "item_count",
    }
    result = {"days": 7}
    for name, field in fields.items():
        value = _number(row.get(field))
        if value is not None:
            result[name] = int(value)
    if len(result) <= 1:
        raise SourceGap("empty")
    return result


def parse_index_fans(raw):
    data = _inner(raw) or {}
    if not isinstance(data, dict):
        raise SourceGap("empty")
    result = {}
    for field, dimension in INDEX_FIELDS.items():
        rows = normalize_distribution(
            dimension, _json_list(data.get(field)), _json_list(data.get(field + "_Tgi"))
        )
        if rows:
            result[dimension] = rows
    for field in ("ActiveTime", "ActiveHour", "ActiveDay", "Active"):
        rows = normalize_distribution("active", _json_list(data.get(field)), limit=24)
        if rows:
            result["active_time"] = rows
            break
    if not result:
        raise SourceGap("empty")
    return result


def parse_billboard_portrait(raw, dimension, option=None):
    data = _inner(raw) or {}
    if not isinstance(data, dict):
        raise SourceGap("empty")
    # The vendor echoes the option; a different one would mislabel the dimension.
    if option is not None and "option" in data and str(data.get("option")) != str(option):
        raise SourceGap("option_mismatch")
    portrait = (data.get("portrait") or {}).get("portrait_data")
    tgi = (data.get("portrait_tgi") or {}).get("portrait_data")
    rows = normalize_distribution(dimension, portrait, tgi)
    if not rows:
        raise SourceGap("empty")
    return rows


def parse_interest_authors(raw):
    rows = _inner(raw)
    if not isinstance(rows, list):
        raise SourceGap("empty")
    result = []
    for row in rows[:20]:
        if not isinstance(row, dict) or not row.get("nick_name"):
            continue
        result.append(
            {
                "nickname": str(row["nick_name"])[:40],
                "fans": int(_number(row.get("fans_cnt")) or 0) or None,
                "category": str(row.get("second_tag_name") or "")[:20] or None,
            }
        )
    if not result:
        raise SourceGap("empty")
    return result


def parse_interest_topics(raw):
    rows = _inner(raw)
    if not isinstance(rows, list):
        raise SourceGap("empty")
    result = []
    for row in rows[:20]:
        info = (row or {}).get("challenge_base_info") or {}
        name = str(info.get("challenge_name") or "").strip()
        if name:
            result.append({"name": name[:40], "plays": int(_number(info.get("play_cnt")) or 0)})
    if not result:
        raise SourceGap("empty")
    return result


_PRIVATE_TOKEN = re.compile(r"\d{6,}|@|[A-Za-z]+\d{5,}|1[3-9]\d{9}")


def parse_search_words(raw):
    rows = _inner(raw)
    if not isinstance(rows, list):
        raise SourceGap("empty")
    result = []
    for row in rows:
        word = str((row or {}).get("word") or "").strip()
        # Account numbers, phone numbers or e-mails are not interests; never show them.
        if word and not _PRIVATE_TOKEN.search(word):
            result.append({"word": word[:40], "hot": _number(row.get("hot_score"))})
    if not result:
        raise SourceGap("empty")
    result.sort(key=lambda row: -(row["hot"] or 0))
    return result[:30]


def parse_word_cloud(raw):
    rows = _inner(raw)
    if not isinstance(rows, list):
        raise SourceGap("empty")
    result = []
    for row in rows:
        word = str((row or {}).get("word_seg") or "").strip()
        weight = _number((row or {}).get("value"))
        if word and weight:
            result.append({"word": word[:20], "weight": weight})
    if not result:
        raise SourceGap("empty")
    result.sort(key=lambda row: -row["weight"])
    return result[:30]


def parse_xingtu_id(raw, uid):
    data = _inner(raw) or {}
    if not isinstance(data, dict):
        raise SourceGap("empty")
    if str(data.get("core_user_id") or "") != str(uid) or not data.get("id"):
        raise SourceGap("not_matched")
    return {"kol_id": str(data["id"]), "tag": data.get("tag") or None}


def parse_xingtu_fans(raw):
    data = _inner(raw) or {}
    result = {}
    for item in (data.get("distributions") if isinstance(data, dict) else None) or []:
        dimension = XINGTU_TYPES.get(item.get("type"))
        if not dimension:
            continue
        rows = normalize_distribution(dimension, item.get("distribution_list"))
        if rows:
            result[dimension] = rows
    if not result:
        raise SourceGap("empty")
    return result


async def _call(providers, owner, operation, query, parse, *args):
    try:
        raw = await providers.public(owner, operation, query)
        return {"status": "ok", "data": parse(raw, *args)}
    except SourceGap as gap:
        return {"status": "gap", "reason": str(gap)}
    except asyncio.CancelledError:
        raise
    except Exception as error:  # every source is optional; record the named gap
        code = str(error) or type(error).__name__
        if type(error).__name__ == "WorkspaceResetError":
            raise
        return {"status": "gap", "reason": code[:60]}


async def collect_snapshot(providers, owner, account):
    """Run all account-level sources concurrently. Returns a JSON-safe document."""
    uid, sec = str(account.get("uid") or ""), account.get("sec_uid")
    jobs = {
        "growth": _call(
            providers,
            owner,
            "dy_pt_growth",
            {"user_list": uid, "days": "7"},
            parse_growth,
            uid,
        ),
        "index_fans": _call(
            providers, owner, "dy_pt_index_fans", {"user_id": uid}, parse_index_fans
        ),
        "interest_authors": _call(
            providers, owner, "dy_pt_fans_authors", {"sec_uid": sec}, parse_interest_authors
        ),
        "interest_topics": _call(
            providers, owner, "dy_pt_fans_topics", {"sec_uid": sec}, parse_interest_topics
        ),
        "search_words": _call(
            providers, owner, "dy_pt_fans_search", {"sec_uid": sec}, parse_search_words
        ),
        "xingtu_id": _call(providers, owner, "dy_pt_xingtu_id", {"uid": uid}, parse_xingtu_id, uid),
    }
    for dimension, option in BILLBOARD_OPTIONS.items():
        jobs["billboard_" + dimension] = _call(
            providers,
            owner,
            "dy_pt_fans_portrait",
            {"sec_uid": sec, "option": option},
            parse_billboard_portrait,
            dimension,
            option,
        )
    names = list(jobs)
    results = dict(zip(names, await asyncio.gather(*jobs.values()), strict=True))
    xingtu = results.get("xingtu_id") or {}
    if xingtu.get("status") == "ok":
        results["xingtu_fans"] = await _call(
            providers,
            owner,
            "dy_pt_xingtu_fans",
            {
                "o_author_id": xingtu["data"]["kol_id"],
                "platform_source": 1,
                "platform_channel": 1,
            },
            parse_xingtu_fans,
        )
    return {
        "version": 1,
        "account_id": account.get("id"),
        "fetched_at": datetime.now(UTC).isoformat(),
        "sources": results,
    }


async def collect_word_clouds(providers, owner, work_ids):
    jobs = [
        _call(providers, owner, "dy_pt_word_cloud", {"aweme_id": wid}, parse_word_cloud)
        for wid in work_ids
    ]
    results = await asyncio.gather(*jobs)
    return {wid: result for wid, result in zip(work_ids, results, strict=True)}


def audience_panel(snapshot):
    """Program-owned audience view; each dimension keeps one labeled source."""
    sources = (snapshot or {}).get("sources") or {}

    def ok(name):
        value = sources.get(name) or {}
        return value.get("data") if value.get("status") == "ok" else None

    index = ok("index_fans") or {}
    xingtu = ok("xingtu_fans") or {}
    distributions = {}
    for dimension in (
        "gender",
        "age",
        "province",
        "city",
        "city_tier",
        "interest",
        "device_brand",
        "crowd",
        "active_time",
    ):
        billboard = ok("billboard_" + dimension) if dimension in BILLBOARD_OPTIONS else None
        layers = [
            (source, rows)
            for source, rows in (
                ("index", index.get(dimension)),
                ("billboard", billboard),
                ("xingtu", xingtu.get(dimension)),
            )
            if rows
        ]
        if layers:
            (source, rows), others = layers[0], layers[1:]
            distributions[dimension] = {
                "source": source,
                "source_label": SOURCE_LABELS[source],
                "rows": rows,
                # Other platforms' view of the same dimension, kept for cross-validation.
                "others": [
                    {"source": s, "source_label": SOURCE_LABELS[s], "rows": r} for s, r in others
                ],
            }
    return {
        "distributions": distributions,
        "interest_topics": ok("interest_topics") or [],
        "search_words": ok("search_words") or [],
        "interest_authors": ok("interest_authors") or [],
        "growth": ok("growth"),
        "gaps": {
            name: value.get("reason")
            for name, value in sources.items()
            if value.get("status") != "ok"
        },
        "notice": "平台汇总的粉丝统计，不是逐个粉丝，也不等于直播间观众。",
    }
