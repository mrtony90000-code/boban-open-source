"""What the assistant knows about the selected streamer, packed for one model call.

Order matters twice: the most important material comes first (persona, then the latest live
and review, then plans and goals), and the block is serialised deterministically so the
same account yields the same bytes turn after turn — the provider caches that prefix.
Everything is read from saved records; nothing here calls a model or an outside service.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)
SHANGHAI = timezone(timedelta(hours=8))
PERSONA_CHARS = 5000
PERSONA_MIN_CHARS = 1200
RECENT_LIVES = 3
KNOWLEDGE_TOPICS = 3
KNOWLEDGE_CHARS = 1400
KNOWLEDGE_TOTAL = 3600

# Words a streamer uses → knowledge-library keywords/titles they point at. The library's own
# manifest keywords are matched too; this only bridges everyday words to its vocabulary.
SYNONYMS = {
    "粉丝团": ("粉丝团", "灯牌", "老粉"),
    "灯牌": ("粉丝团", "灯牌"),
    "老粉": ("老粉", "粉丝团"),
    "拉票": ("PK", "拉票"),
    "pk": ("PK",),
    "连麦": ("连麦",),
    "开场": ("开场", "留人"),
    "留人": ("留人", "开场"),
    "冷场": ("冷场", "救场"),
    "没人": ("冷场", "留人", "人少"),
    "人少": ("人少", "冷场", "留人"),
    "涨粉": ("涨粉", "关注"),
    "关注": ("关注", "涨粉"),
    "礼物": ("礼物", "打赏", "答谢"),
    "打赏": ("打赏", "礼物"),
    "大哥": ("大哥", "打赏", "榜一"),
    "榜一": ("榜一", "大哥"),
    "复盘": ("复盘",),
    "做得不好": ("复盘", "改进"),
    "哪里不好": ("复盘", "改进"),
    "上一场": ("复盘",),
    "那场": ("复盘",),
    "数据": ("数据",),
    "限流": ("限流", "数据"),
    "人设": ("人设", "定位"),
    "定位": ("定位", "人设"),
    "唱歌": ("唱歌", "才艺"),
    "才艺": ("才艺",),
    "福袋": ("福袋", "福利"),
    "违规": ("违规", "违禁"),
    "封号": ("违规", "违禁"),
    "累": ("状态", "心态"),
    "心态": ("心态", "状态"),
    "紧张": ("心态", "紧张"),
    "节奏": ("节奏",),
    "话术": ("话术",),
    "下播": ("下播", "收尾"),
}
WORD = re.compile(r"[A-Za-z]+|[一-鿿]")


def _short(value, limit):
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _local(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(SHANGHAI)


def _when(value, today):
    local = _local(value)
    if local is None:
        return None
    days = (today - local.date()).days
    label = {0: "今天", 1: "昨天", 2: "前天"}.get(days, f"{days}天前" if days > 0 else "")
    return f"{local:%m-%d %H:%M}（{label}）" if label else f"{local:%m-%d %H:%M}"


# ------------------------------------------------------------------- knowledge


def retrieve(reader, text, *, limit=KNOWLEDGE_TOPICS):
    """[{id,title,text}] most relevant to `text`; [] without a library or a match.

    When the library exposes a dedicated search (the knowledge-distillation work may add
    one), that is used; otherwise topics are scored on the manifest keywords and title.
    """
    if reader is None or not str(text or "").strip():
        return []
    search = getattr(reader, "search", None)
    picked = []
    if callable(search):
        try:
            for item in search(text, limit=limit) or []:
                topic_id = item.get("id") if isinstance(item, dict) else None
                if topic_id:
                    picked.append(topic_id)
        except Exception:
            log.warning("knowledge search failed; falling back to keyword match", exc_info=True)
            picked = []
    if not picked:
        picked = _keyword_match(reader, text, limit)
    result, total = [], 0
    for topic_id in picked[:limit]:
        try:
            topic = reader.topic(topic_id)
        except Exception:
            continue
        body = re.sub(r"\n{3,}", "\n\n", str(topic.get("text") or "")).strip()
        body = body[:KNOWLEDGE_CHARS]
        if total + len(body) > KNOWLEDGE_TOTAL:
            body = body[: max(0, KNOWLEDGE_TOTAL - total)]
        if not body:
            break
        total += len(body)
        result.append({"id": topic_id, "title": topic.get("title", ""), "text": body})
    return result


def _rows(reader):
    rows = getattr(reader, "_topics", None)
    if isinstance(rows, dict) and rows:
        return list(rows.values())
    try:
        return list(reader.index().get("topics") or [])
    except Exception:
        return []


def _keyword_match(reader, text, limit):
    lowered = str(text).lower()
    wanted = set()
    for word, expands in SYNONYMS.items():
        if word in lowered:
            wanted.update(e.lower() for e in expands)
    scored = []
    for order, row in enumerate(_rows(reader)):
        words = [str(w).lower() for w in row.get("keywords") or [] if str(w).strip()]
        title = str(row.get("title", "")).lower()
        score = 0
        for word in words:
            if len(word) >= 2 and word in lowered:
                score += 3
            if word in wanted:
                score += 2
        for word in wanted:
            if word in title:
                score += 2
        # A few shared characters with the title is a weak signal, only to break ties.
        title_chars = set(WORD.findall(title))
        score += 0.2 * len(title_chars & set(WORD.findall(lowered)))
        if score >= 2:
            scored.append((-score, order, row.get("id")))
    return [topic_id for _, _, topic_id in sorted(scored)[:limit] if topic_id]


# ---------------------------------------------------------------------- persona


def persona_block(persona, account=None):
    """(text, status) — status is confirmed / draft / missing. ``account`` decides the fan
    sample (D9) the same way as the page."""
    from .persona.projections import draft_snapshot, for_prelive

    if not persona:
        return "", "missing"
    if persona.get("persona_revision"):
        try:
            return for_prelive(persona, account)[:PERSONA_CHARS], "confirmed"
        except Exception:
            log.warning("persona card failed", exc_info=True)
            return "", "missing"
    try:
        draft = draft_snapshot(persona)
        if draft:
            return for_prelive(draft, account)[:PERSONA_CHARS], "draft"
    except Exception:
        log.warning("draft persona card failed", exc_info=True)
    return "", "missing"


def persona_goals(persona):
    goals = []
    for entry in (persona or {}).get("entries") or []:
        if entry.get("slot") == "goal" and entry.get("status") in {"confirmed", "draft"}:
            value = _short(entry.get("value"), 60)
            if value and value not in goals:
                goals.append(value + ("" if entry.get("status") == "confirmed" else "（草稿）"))
    return goals[:4]


# ------------------------------------------------------------------------- lives


def _sessions(db, owner, key):
    rows = db.execute(
        "SELECT payload FROM live_sessions WHERE owner=? AND account_id=?", (owner, key)
    ).fetchall()
    values = []
    for (payload,) in rows:
        try:
            value = json.loads(payload)
        except ValueError:
            continue
        if value.get("started_at"):
            values.append(value)
    values.sort(key=lambda v: v.get("started_at") or "", reverse=True)
    return values


def _latest_review(db, owner, sid):
    try:
        rows = db.execute(
            "SELECT payload FROM live_reviews WHERE owner=? AND session_id=? ORDER BY version DESC",
            (owner, sid),
        ).fetchall()
    except Exception:
        return None
    for (payload,) in rows:
        try:
            value = json.loads(payload)
        except ValueError:
            continue
        if value.get("status") in {"succeeded", "partial"} and isinstance(
            value.get("result"), dict
        ):
            return value
    return None


def _duration(value):
    start, stop = _local(value.get("started_at")), _local(value.get("stopped_at"))
    if not start or not stop:
        return None
    minutes = int((stop - start).total_seconds() // 60)
    return f"{minutes // 60}小时{minutes % 60}分" if minutes >= 60 else f"{minutes}分钟"


def _kpis(digest):
    out = []
    for item in (digest or {}).get("kpis") or []:
        label, value = item.get("label"), item.get("value")
        if label and value not in (None, ""):
            note = item.get("note")
            out.append(f"{label} {value}" + (f"（{note}）" if note else ""))
    return out[:8]


def _gifts(digest):
    section = (digest or {}).get("gifts")
    if not section:
        return None
    top = []
    for row in section.get("top") or []:
        if section.get("priced") and row.get("diamonds"):  # 0 (free gifts only): say the count
            top.append(f"{row['nickname']} 约{row['diamonds']:g}{section.get('unit') or '钻'}")
        else:
            top.append(f"{row['nickname']} {row.get('count')}个")
    return {
        "送礼最多": top[:5],
        "礼物种类": [f"{k['name']}×{k['count']}" for k in section.get("kinds") or []][:5],
        "未识别送礼人的礼物数": section.get("unattributed") or 0,
    }


def live_digest(db, owner, key, *, digest_loader=None, today=None, limit=RECENT_LIVES):
    """Up to `limit` (three) most recent lives, newest first, with their review points."""
    today = today or datetime.now(SHANGHAI).date()
    result = []
    for value in _sessions(db, owner, key)[:limit]:
        active = value.get("status") in {
            "starting",
            "connecting",
            "running",
            "reconnecting",
            "stopping",
        }
        review = _latest_review(db, owner, value["id"])
        digest = None
        if review:
            digest = ((review.get("snapshot") or {}).get("digest")) or None
            if digest:
                # same own-room gift numbers as the review page.
                from .review_digest import refresh_saved

                digest = refresh_saved(digest, db, owner, value)
        if digest is None and digest_loader and not active:
            try:
                digest = digest_loader(owner, value)
            except Exception:
                log.warning("assistant live digest failed", exc_info=True)
        item = {
            "开播": _when(value.get("started_at"), today),
            "状态": "正在直播" if active else "已结束",
        }
        if _duration(value):
            item["时长"] = _duration(value)
        kpis = _kpis(digest)
        if kpis:
            item["数据"] = kpis
        gifts = _gifts(digest)
        if gifts:
            item["送礼账本（按礼物标价估算，非收入）"] = gifts
        if review:
            outcome = review["result"]
            v3 = outcome.get("v3") or {}
            item["复盘一句话"] = _short(outcome.get("summary") or v3.get("headline"), 160)
            item["复盘·下一场怎么做"] = [
                _short(f"{i.get('title', '')}：{i.get('text', '')}", 200)
                for i in outcome.get("improvements") or []
            ][:3]
            moments = [
                _short(f"{m.get('title', '')} {m.get('takeaway', '')}", 120)
                for m in v3.get("moments") or []
                if m.get("takeaway") or m.get("title")
            ][:4]
            if moments:
                item["复盘·关键时刻"] = moments
            if v3.get("advice_note"):
                item["复盘·陪跑建议使用"] = _short(v3["advice_note"], 160)
        elif not active:
            item["复盘"] = "这场还没有生成复盘"
        result.append(item)
    return result


def account_stats(store, owner, key):
    try:
        from .persona import live_stats

        summary = live_stats.summary(store.get(owner, "live-stats", key))
    except Exception:
        return None
    if not summary:
        return None
    out = {"统计场次": len(summary.get("sessions") or [])}
    if summary.get("live_fans") is not None:
        out["直播间常客数"] = summary["live_fans"]
    if summary.get("fanclub_members"):
        out["见过的粉丝团成员"] = summary["fanclub_members"]
    if summary.get("returning_ratio") is not None:
        out["回访观众占比"] = summary["returning_ratio"]
    if summary.get("active_time"):
        out["弹幕最活跃时段"] = [t["name"] for t in summary["active_time"]]
    return out


# ------------------------------------------------------------------------- plans


def plan_digest(db, owner, key, read_doc, *, session_kind):
    from .prelive_ops import running_live_started_at, usable_session_plan

    out = {}
    plan_doc = read_doc(db, owner, "plan", key) or {}
    # while a 陪跑 runs, 今晚方案 is the one for the day it started on
    confirmed = usable_session_plan(plan_doc, running_live_started_at(db, owner, key))
    if confirmed:
        plan = confirmed.get("plan") or {}
        out["已确认的今晚方案"] = _plan_summary(plan, confirmed.get("slots") or {})
        notes = (confirmed.get("constraints") or {}).get("notes") or []
        if notes:
            out["已确认方案的硬约束"] = notes[:6]
    focuses = [f.get("text") for f in plan_doc.get("review_focuses") or [] if f.get("text")]
    if focuses:
        out["复盘带到下一场的重点"] = [_short(t, 120) for t in focuses[:6]]
    latest = None
    for (payload,) in db.execute(
        "SELECT payload FROM documents WHERE owner=? AND kind=? ORDER BY rowid DESC",
        (owner, session_kind),
    ):
        value = json.loads(payload)
        if value.get("account_id") == key:
            latest = value
            break
    if latest and latest.get("status") in {"chatting", "plan_ready"}:
        slots = {k: v for k, v in (latest.get("slots") or {}).items() if v}
        draft = {"状态": "正在聊" if latest["status"] == "chatting" else "方案已出、未确认"}
        if slots:
            draft["已聊到的信息"] = slots
        if latest.get("plan"):
            draft["方案"] = _plan_summary(latest["plan"], latest.get("slots") or {})
        out["播前准备进行中"] = draft
    return out


def _plan_summary(plan, slots):
    rhythm = [
        f"{r.get('start_min')}–{r.get('end_min')}分 {r.get('title', '')}"
        for r in plan.get("rhythm") or []
    ][:8]
    reminders = plan.get("reminders") or {}
    value = {
        "一句话": _short(plan.get("summary"), 120),
        "目标": plan.get("goal"),
        "开播": slots.get("start_time"),
        "时长": slots.get("duration_minutes"),
        "节奏": rhythm,
    }
    for slot, label in (
        ("pk_opponent", "PK对手"),
        ("pk_time", "PK时间"),
        ("pk_stakes", "PK惩罚/福利"),
        ("pk_backers", "助阵"),
        ("guest_who", "连麦/嘉宾"),
        ("guest_time", "嘉宾时间"),
        ("giveaway_time", "福袋时间"),
    ):
        if slots.get(slot):
            value[label] = _short(slots[slot], 60)
    users = [u.get("nickname") for u in reminders.get("key_users") or [] if u.get("nickname")]
    if users:
        value["重点接待"] = users[:6]
    if reminders.get("taboos"):
        value["别碰的话题"] = reminders["taboos"][:6]
    return {k: v for k, v in value.items() if v}


# -------------------------------------------------------------------------- whole


def build(store, owner, key, *, read_doc, session_kind, digest_loader=None, today=None):
    """(context dict, meta) for the selected account; ({}, meta) with no account."""
    meta = {"account_id": None, "persona_status": "missing", "lives": 0}
    if not key:
        return {}, meta
    with store.connection() as db:
        account = read_doc(db, owner, "account", key)
        if not account:
            return {}, meta
        persona = read_doc(db, owner, "persona", key)
        # D9: the account's current follower count decides the sample, as on the page.
        card, status = persona_block(persona, account)
        lives = live_digest(db, owner, key, digest_loader=digest_loader, today=today)
        plans = plan_digest(db, owner, key, read_doc, session_kind=session_kind)
    meta.update(account_id=key, persona_status=status, lives=len(lives))
    context = {
        "主播": {
            "昵称": account.get("nickname"),
            "平台": {"douyin": "抖音", "kuaishou": "快手"}.get(account.get("platform"), "未知"),
            "账号": account.get("handle"),
        },
        "画像状态": {
            "confirmed": "已确认",
            "draft": "还在整理（AI 推测的部分，主播说不对就改）",
            "missing": "还没有画像",
        }[status],
        "主播画像": card or "（还没有可用的画像）",
    }
    from .persona.audience_gate import MIN_FANS_FOR_AUDIENCE, small_sample

    if small_sample(persona, account):
        # D9: say so up front, so the model does not read rules into two fans.
        context["主播"]["粉丝"] = (
            f"粉丝还少（不到 {MIN_FANS_FOR_AUDIENCE} 个），暂时看不出规律，不要据粉丝分布给建议"
        )
    goals = persona_goals(persona)
    if goals:
        context["运营目标"] = goals
    context["最近直播（新→旧）"] = lives or "还没有直播记录（没开过实时陪跑）"
    stats = account_stats(store, owner, key)
    if stats:
        context["账号直播统计"] = stats
    context.update(plans)
    return context, meta


def fit(context, budget):
    """Shrink a context dict to `budget` characters by trimming the least important parts."""
    from .assistant import canonical

    if len(canonical(context)) <= budget:
        return context
    context = dict(context)
    for name in ("账号直播统计", "复盘带到下一场的重点", "播前准备进行中"):
        if len(canonical(context)) <= budget:
            return context
        context.pop(name, None)
    lives = context.get("最近直播（新→旧）")
    while isinstance(lives, list) and len(lives) > 1 and len(canonical(context)) > budget:
        lives = lives[:-1]
        context["最近直播（新→旧）"] = lives
    card = context.get("主播画像", "")
    if len(canonical(context)) > budget and isinstance(card, str):
        over = len(canonical(context)) - budget
        context["主播画像"] = card[: max(PERSONA_MIN_CHARS, len(card) - over - 50)]
    # Still over a very small budget: drop the rest from least to most important, and last
    # cut the persona below its usual floor, so the block always fits.
    for name in (
        "已确认方案的硬约束",
        "账号直播统计",
        "最近直播（新→旧）",
        "已确认的今晚方案",
        "运营目标",
    ):
        if len(canonical(context)) <= budget:
            return context
        context.pop(name, None)
    card = context.get("主播画像", "")
    if len(canonical(context)) > budget and isinstance(card, str):
        over = len(canonical(context)) - budget
        context["主播画像"] = card[: max(0, len(card) - over - 50)]
    return context
