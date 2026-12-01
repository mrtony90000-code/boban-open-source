"""Optional cookie-free sources. Preserve source identity and unknown denominators."""

import asyncio
import re
from datetime import UTC, date, datetime, timedelta

from ..portrait.sources import SourceGap, _call, _inner
from ..portrait.sources import collect_snapshot as base_snapshot


def nonempty(raw):
    data = _inner(raw)
    if not isinstance(data, (dict, list)) or not data:
        raise SourceGap("empty")
    return data


def profile(raw, uid):
    data = nonempty(raw)
    user = data.get("user", data) if isinstance(data, dict) else {}
    if str(user.get("uid", "")) != str(uid):
        raise SourceGap("identity_mismatch")
    result = {
        k: user[k]
        for k in ("uid", "nickname", "signature", "ip_location", "follower_count", "aweme_count")
        if user.get(k) is not None
    }
    from .presence import profile_extras

    result.update(profile_extras(user))
    # the homepage's own gender field (1 男 / 2 女); hidden or 0 stays unknown.
    from .gender import platform_gender

    if platform_gender(user.get("gender")):
        result["gender"] = platform_gender(user.get("gender"))
    # Birthday hiding flags are not converted to guessed ages. Only explicit public age.
    if (
        type(user.get("age")) is int
        and 0 < user["age"] < 130
        and user.get("birthday_hide_level") == 0
    ):
        result["public_age"] = user["age"]
    return result


def xingtu_base(raw, kol, uid):
    data = nonempty(raw)
    if (
        not isinstance(data, dict)
        or str(data.get("id")) != str(kol)
        or str(data.get("core_user_id")) != str(uid)
    ):
        raise SourceGap("identity_mismatch")
    if (data.get("base_resp") or {}).get("status_code", 0) != 0:
        raise SourceGap("vendor_rejected")
    categories = []
    for parent, children in (data.get("tags_relation") or {}).items():
        if isinstance(parent, str):
            categories.append(parent)
        if isinstance(children, list):
            categories += [c for c in children if isinstance(c, str)]
    return {
        "kol_id": str(kol),
        "uid": str(uid),
        "nickname": str(data.get("nick_name") or "")[:100],
        "city": str(data.get("city") or "")[:100],
        "content_categories": list(dict.fromkeys(categories))[:12],
    }


def xingtu_daily(raw, kol, start, end):
    data = nonempty(raw)
    if not isinstance(data, dict) or (data.get("base_resp") or {}).get("status_code", 0) != 0:
        raise SourceGap("vendor_rejected")
    params = raw.get("params") or {}
    if (
        isinstance(params, dict)
        and params.get("kolId") is not None
        and str(params["kolId"]) != str(kol)
    ):
        raise SourceGap("identity_mismatch")
    dates = {}
    for item in data.get("daily") or []:
        try:
            day = date.fromisoformat(item["date"])
            value = int(item["fans_cnt"])
        except (TypeError, KeyError, ValueError):
            continue
        if not start <= day <= end or value < 0:
            raise SourceGap("date_or_value_invalid")
        if str(day) in dates and dates[str(day)] != value:
            raise SourceGap("duplicate_date_conflict")
        dates[str(day)] = value
    if not dates:
        raise SourceGap("empty")
    return {
        "kol_id": str(kol),
        "identity_basis": "matched_uid_to_kol_request",
        "start_date": str(start),
        "end_date": str(end),
        "daily": [{"date": d, "fans": dates[d]} for d in sorted(dates)],
        "missing_days": (end - start).days + 1 - len(dates),
    }


def mix_detail(raw, mid, uid):
    data = nonempty(raw)
    mix = data.get("mix_info") or {}
    if str(mix.get("mix_id")) != str(mid) or str((mix.get("author") or {}).get("uid")) != str(uid):
        raise SourceGap("identity_mismatch")
    return {
        "mix_id": str(mid),
        "name": str(mix.get("mix_name") or "")[:200],
        "description": str(mix.get("desc") or "")[:600],
    }


def mix_works(raw, mid, uid):
    data = nonempty(raw)
    items = []
    for work in data.get("aweme_list") or []:
        if str((work.get("author") or {}).get("uid")) != str(uid):
            continue
        if str((work.get("mix_info") or {}).get("mix_id")) != str(mid):
            continue
        items.append(
            {"work_id": str(work.get("aweme_id")), "text": str(work.get("desc") or "")[:600]}
        )
    if not items:
        raise SourceGap("empty_or_unmatched")
    return items[:20]


def video_stats(raw, ids):
    data = nonempty(raw)
    rows = data.get("statistics_list") or []
    result = []
    for row in rows:
        wid = str(row.get("aweme_id"))
        if wid not in ids:
            raise SourceGap("work_id_mismatch")
        record = {"aweme_id": wid}
        for field in ("play_count", "digg_count", "comment_count", "share_count"):
            value = row.get(field)
            if type(value) is int and value >= 0:
                record[field] = value
        result.append(record)
    if not result:
        raise SourceGap("empty")
    return result


async def fallback(providers, owner, primary, backup, query, parser, *args, backup_query=None):
    result = await _call(providers, owner, primary, query, parser, *args)
    result["source"] = primary
    if result["status"] != "ok" and backup:
        prior = result
        result = await _call(providers, owner, backup, backup_query or query, parser, *args)
        result.update(source=backup, primary_gap=prior.get("reason"))
    return result


async def collect_snapshot(providers, owner, account):
    snapshot, public = await asyncio.gather(
        base_snapshot(providers, owner, account),
        fallback(
            providers,
            owner,
            "dy_pt_profile",
            "dy_pt_profile_backup",
            {"sec_user_id": account.get("sec_uid")},
            profile,
            account.get("uid"),
        ),
    )
    snapshot["sources"]["public_profile"] = public
    x = snapshot["sources"].get("xingtu_id", {})
    if x.get("status") == "ok":
        kol = x["data"]["kol_id"]
        end = datetime.now(UTC).date()
        start = end - timedelta(days=6)
        basic, daily = await asyncio.gather(
            fallback(
                providers,
                owner,
                "dy_pt_xingtu_base",
                "dy_pt_xingtu_base_backup",
                {"o_author_id": kol, "platform_source": 1, "platform_channel": 1},
                xingtu_base,
                kol,
                account.get("uid"),
                backup_query={"kolId": kol, "platformChannel": "_1"},
            ),
            _call(
                providers,
                owner,
                "dy_pt_xingtu_daily",
                {"kolId": kol, "startDate": str(start), "endDate": str(end)},
                xingtu_daily,
                kol,
                start,
                end,
            ),
        )
        snapshot["sources"].update(xingtu_base=basic, xingtu_daily=daily)
    return snapshot


async def enrich_works(providers, owner, works, account):
    result = {}
    ids = [str(w["work_id"]) for w in works[:4] if w.get("work_id")]
    for offset in range(0, len(ids), 2):
        batch = ids[offset : offset + 2]
        result["stats:" + ",".join(batch)] = await fallback(
            providers,
            owner,
            "dy_pt_stats",
            "dy_pt_stats_backup",
            {"aweme_ids": ",".join(batch)},
            video_stats,
            batch,
        )
    mixes = list(dict.fromkeys(str(w["mix_id"]) for w in works if w.get("mix_id")))[:2]
    for mid in mixes:
        result["mix:" + mid] = await _call(
            providers, owner, "dy_pt_mix", {"mix_id": mid}, mix_detail, mid, account.get("uid")
        )
        result["mix_works:" + mid] = await _call(
            providers,
            owner,
            "dy_pt_mix_works",
            {"mix_id": mid, "cursor": 0, "count": 20},
            mix_works,
            mid,
            account.get("uid"),
        )
    return result


def source_facts(snapshot, work_sources):
    facts = []

    def add(fid, module, slot, label, text):
        facts.append(
            {
                "id": "m:" + fid,
                "module": module,
                "slot": slot,
                "dimension": 20 if module == 6 else 1,
                "label": label,
                "text": text,
            }
        )

    sources = (snapshot or {}).get("sources", {})
    basic = sources.get("xingtu_base", {})
    if basic.get("status") == "ok":
        data = basic["data"]
        if data.get("city"):
            add(
                "xingtu-city",
                1,
                "dialect_region",
                "抖音公开数据·城市",
                "抖音公开数据显示的城市：" + data["city"] + "；不代表住址或籍贯。",
            )
        if data.get("content_categories"):
            add(
                "xingtu-categories",
                3,
                None,
                "抖音公开数据·内容分类",
                "抖音公开数据的内容分类：" + "、".join(data["content_categories"]),
            )
    daily = sources.get("xingtu_daily", {})
    if daily.get("status") == "ok":
        data = daily["data"]
        rows = data["daily"]
        text = "；".join(f"{row['date']}：{row['fans']}粉丝" for row in rows)
        text += f"；请求窗口缺{data['missing_days']}日，缺日未知，不补零。"
        add("xingtu-daily", 6, "growth_trend", "抖音公开数据·逐日观测", text)
    for key, source in (work_sources or {}).items():
        if source.get("status") != "ok":
            continue
        if key.startswith("mix:"):
            data = source["data"]
            add(key, 3, None, "公开合集", f"合集《{data['name']}》：{data['description']}")
        elif key.startswith("mix_works:"):
            for row in source["data"][:10]:
                add("mix-work-" + row["work_id"], 3, None, "合集已读作品", row["text"])
        elif key.startswith("stats:"):
            for row in source["data"]:
                wid = row["aweme_id"]
                play = row.get("play_count")
                if type(play) is not int or play <= 0:
                    continue
                metrics = {
                    label: row[field]
                    for field, label in (
                        ("digg_count", "点赞"),
                        ("comment_count", "评论"),
                        ("share_count", "分享"),
                    )
                    if field in row
                }
                text = f"平台播放量{play}（投流口径未知）；" + "，".join(
                    f"{k}{v}" for k, v in metrics.items()
                )
                if len(metrics) == 3:
                    text += f"；样本互动率{sum(metrics.values()) / play:.2%}（赞评分享/平台播放）"
                else:
                    text += "；互动字段缺失，完整互动率未知"
                add("stats-" + wid, 6, "interaction_baseline", "作品平台统计", text)
    return facts


IP_PREFIX = re.compile(r"^\s*IP\s*属地\s*[：:]\s*", re.I)


def clean_ip(value):
    """The platform sends "IP属地：福建"; the page adds its own label."""
    return IP_PREFIX.sub("", str(value or "")).strip()


def effective_account(account, snapshot):
    result = dict(account)
    if result.get("ip_location"):
        result["ip_location"] = clean_ip(result["ip_location"])
    source = ((snapshot or {}).get("sources") or {}).get("public_profile", {})
    if source.get("status") == "ok":
        public = source["data"]
        for src, dest in (
            ("nickname", "nickname"),
            ("signature", "bio"),
            ("ip_location", "ip_location"),
            ("follower_count", "followers"),
            ("aweme_count", "declared_works"),
            ("public_age", "public_age"),
            ("gender", "platform_gender"),
        ):
            if src in public:
                result[dest] = clean_ip(public[src]) if dest == "ip_location" else public[src]
    return result
