"""Revenue moments for the live card engine (创收线).

Facts the card writer needs: complete gift combos, known fans entering, recent supporters,
and small score changes in a PK.

Everything here is a program fact computed from the events (pure; runtime and replay share it).
The writer gets plain words and tiers, never diamond amounts (red line: no amounts on air).
"""

from __future__ import annotations

import contextvars
import functools
import re
from datetime import UTC, datetime

VIP_FANCLUB_LEVEL = 5  # fan-club level on an enter frame from which a viewer is an old fan
RECENT_SECONDS = 90.0  # what counts as "just now" for the revenue facts
VIP_SECONDS = 75.0  # an old fan walking in is news for this long
TOP_LIMIT = 3
NO_GIFT_SECONDS = 600.0  # a lively room with no gift this long: a light ask fits
MASKED_IDS = {"111111", "0", "", "None", "null"}
TIER_RANK = {"small": 0, "mid": 1, "big": 2, "top": 3}
TIER_TEXT = {"small": "小礼物", "mid": "中等礼物", "big": "大礼物", "top": "超大礼物"}
MASKED_NAME = re.compile(r"[*＊]")  # 「戊***」, and 「庆*」 from a masked platform id


def _time(value):
    try:
        out = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return out if out.tzinfo else None


def _age(event, now):
    at = _time(event.get("received_at"))
    return (now - at).total_seconds() if at else None


def _author(event):
    aid = event.get("author_id")
    aid = str(aid) if aid is not None else ""
    return "" if aid in MASKED_IDS else aid


def names_by_author(events):
    """author id → the latest nickname any frame of that viewer carried (light gift frames
    carry only the uid; the viewer's enter/chat/follow frames carry the name)."""
    out = {}
    for event in events:
        aid, name = _author(event), str(event.get("nickname") or "").strip()
        if aid and name and name != "观众":
            out[aid] = name[:30]
    return out


def gift_worth_unknown(event):
    """A gift frame that says nothing about who or what (「收到礼物事件（…未核验）」): one
    alone is noise, a burst of them is a wave of gifts worth a thank-you."""
    return (
        event.get("kind") == "gift"
        and not str(event.get("nickname") or "").strip()
        and _unknown_gift(event.get("gift_name"))
    )


GENERIC_NAME = re.compile(r"^(?:用户|观众|匿名)?\d*$|^用户\w{0,12}$")


def readable(name):
    """A name the streamer can read aloud (no platform mask 「戊***」, no 「用户123」)."""
    name = str(name or "").strip()
    return bool(name) and not MASKED_NAME.search(name) and not GENERIC_NAME.match(name)


def _unknown_gift(name):
    from .live_gifts import LEGACY_NAME

    name = str(name or "")
    return not name or name == LEGACY_NAME or name.startswith("礼物#") or name == "未识别礼物"


def gift_groups(events, names=None, platform="douyin"):
    """Gift frames folded into gift lines by the gift ledger's own reducer (live_gifts.build:
    light/full twins counted once, running counts and restarts, the 10 s combo gap), in
    arrival order.

    [{author, name, gift, count, value, tier, frames, first_at, last_at, ids}]. `value` is
    diamonds (program use only, never shown); `gift` is None when the frame did not say which.
    """
    from .live_gifts import build

    frames = [e for e in events if e.get("kind") == "gift"]
    if not frames:
        return []
    names = names if names is not None else names_by_author(events)
    senders = {_author(e) for e in frames}
    names = {a: n for a, n in names.items() if a in senders}  # only what the lines can use
    seqs = [e["seq"] for e in frames if type(e.get("seq")) is int]
    if len(seqs) != len(frames) or len(set(seqs)) != len(seqs):
        frames = [  # synthetic or merged events: number them in arrival order, from 1
            {**e, "seq": i}
            for i, e in enumerate(
                sorted(frames, key=lambda e: (e.get("received_at") or "", e.get("seq") or 0)),
                start=1,
            )
        ]
    key = (
        platform,
        tuple(tuple(e.get(k) for k in FRAME_KEY_FIELDS) for e in frames),
        tuple(sorted(names.items())),
    )
    hit = _GROUP_CACHE.get(key)
    if hit is not None:
        return [dict(g, ids=list(g["ids"])) for g in hit]
    ledger = build(frames, platform=platform, names=names)
    out = []
    for line in ledger.get("lines") or []:
        nickname = line.get("nickname")
        out.append(
            dict(
                author=str(line.get("author_id") or ""),
                name=str(nickname)[:30] if nickname else None,
                gift=None if _unknown_gift(line.get("gift_name")) else line.get("gift_name"),
                count=int(line.get("count") or 1),
                value=line.get("total_diamonds"),
                tier=line.get("tier"),
                frames=int(line.get("frames") or 1),
                first_at=_time(line.get("first_at")),
                last_at=_time(line.get("last_at")),
                ids=list(line.get("event_ids") or []),
            )
        )
    out.sort(key=lambda g: g["last_at"] or datetime.min.replace(tzinfo=UTC))
    _GROUP_CACHE[key] = out
    while len(_GROUP_CACHE) > 8:  # the scheduler asks several times per 0.5 s tick
        _GROUP_CACHE.pop(next(iter(_GROUP_CACHE)))
    return [dict(g, ids=list(g["ids"])) for g in out]


_GROUP_CACHE = {}
FRAME_KEY_FIELDS = (  # every frame field live_gifts.build reads
    "id",
    "seq",
    "received_at",
    "author_id",
    "nickname",
    "gift_id",
    "gift_name",
    "gift_name_source",
    "gift_count",
    "repeat_count",
    "group_count",
    "repeat_end",
    "gift_diamonds",
    "gift_diamonds_source",
    "gift_combo",
    "group_id",
    "method",
    "connection_epoch",
)


def first_gifts(groups):
    """author id → when that viewer first sent a gift this window."""
    out = {}
    for group in groups:
        if group["author"] and group["first_at"] and group["author"] not in out:
            out[group["author"]] = group["first_at"]
    return out


def gift_phrase(group):
    who = group["name"] if readable(group["name"]) else "一位家人"
    what = group["gift"] or "礼物"
    count = f"×{group['count']}" if group["gift"] and group["count"] > 1 else ""
    size = f"（{TIER_TEXT[group['tier']]}）" if group.get("tier") else ""
    return f"{who} 送了{what}{count}{size}"


def top_supporters(groups, limit=TOP_LIMIT):
    """This session's biggest supporters by gift value (named viewers only), tiers in words."""
    totals = {}
    for group in groups:
        if not group["author"] or group["value"] is None:
            continue
        row = totals.setdefault(
            group["author"], {"name": group["name"], "value": 0, "gifts": {}, "best": "small"}
        )
        row["name"] = row["name"] or group["name"]
        row["value"] += group["value"]
        label = group["gift"] or "礼物"
        row["gifts"][label] = row["gifts"].get(label, 0) + max(group["count"], 1)
        if group["tier"] and TIER_RANK[group["tier"]] > TIER_RANK[row["best"]]:
            row["best"] = group["tier"]
    ranked = sorted(
        (r for r in totals.values() if readable(r["name"]) and r["value"] > 0),
        key=lambda r: -r["value"],
    )[:limit]
    return [
        {
            "昵称": r["name"],
            "送了": "、".join(f"{g}×{n}" if n > 1 else g for g, n in list(r["gifts"].items())[:3]),
            "最大一份": TIER_TEXT[r["best"]],
        }
        for r in ranked
    ]


def _staff(event):
    from .live_staff import ROLES, name_role

    return event.get("viewer_role") in ROLES or bool(name_role(event.get("nickname")))


def vip_arrivals(events, now, *, seconds=VIP_SECONDS, supporters=()):
    """Old fans (fan-club level ≥ VIP_FANCLUB_LEVEL) and this session's supporters walking in
    again. `supporters` maps author id → when they first sent a gift (an enter before that is
    no "回来了")."""
    backers = dict(supporters) if isinstance(supporters, dict) else {}
    seen, out = set(), []
    for event in reversed(events):
        if event.get("kind") != "enter":
            continue
        age = _age(event, now)
        if age is not None and age > seconds:
            break  # events are in arrival order: everything before is older still
        if age is None or age < 0:
            continue
        if _staff(event):
            continue  # 场控 / 迎宾 / 自己人 are the streamer's people, never a card's addressee
        aid = _author(event)
        name = str(event.get("nickname") or "").strip()
        # Masked viewers share one platform id (「111111」): the name tells them apart.
        key = f"{aid}|{name}"
        if not (aid or name) or key in seen:
            continue
        # A platform-masked name (「火***」) cannot be read aloud: "一位老粉", never the stars.
        shown = name if readable(name) else "一位老粉（平台打码了昵称，别念名字）"
        level = event.get("fanclub_level")
        level = level if type(level) is int else 0
        entered = _time(event.get("received_at"))
        if aid and aid in backers and readable(name) and entered and entered > backers[aid]:
            seen.add(key)
            out.append(
                {
                    "id": event.get("id"),
                    "at": event.get("received_at"),
                    "author": key,
                    "昵称": shown,
                    "是谁": "刚才送过礼的家人回来了",
                }
            )
        elif level >= VIP_FANCLUB_LEVEL:
            seen.add(key)
            out.append(
                {
                    "id": event.get("id"),
                    "at": event.get("received_at"),
                    "author": key,
                    "昵称": shown,
                    "是谁": f"粉丝团{level}级的老粉",
                }
            )
    return list(reversed(out))[-3:]


def money_view(
    events,
    now,
    *,
    pk=None,
    mode=None,
    trigger_type=None,
    profiles=None,
    recent_cards=None,
    memory=None,
):
    """The revenue facts for one card: {刚刚, 最近送礼前几位, 口述礼物, 送礼意向, 大哥, 机会, tags}.

    `pk` is advice_v2.pk_view(events, now); `mode` the scheduler's room mode. `tags` are the
    technique-card scene tags these facts imply (KB retrieval); the rest goes to the writer.
    `recent_cards` (the cards shown so far) lets a room that went a while without any
    revenue card get a gentle support moment.
    """
    spoken = spoken_gifts(events, now)
    if profiles is None:
        profiles = viewer_profiles(events, memory=memory, spoken=spoken)
    names = names_by_author(events)
    groups = gift_groups(events, names)
    recent_groups = [
        g
        for g in groups
        if g["last_at"] is not None and 0 <= (now - g["last_at"]).total_seconds() <= RECENT_SECONDS
    ]
    supporters = first_gifts(groups)
    unknown = [g for g in recent_groups if not g["gift"] and not g["name"]]
    recent_groups = [g for g in recent_groups if g not in unknown]
    just_now = [gift_phrase(g) for g in recent_groups[-4:]]
    if unknown:
        frames = sum(g["frames"] for g in unknown)
        just_now.append(
            ("刚来了一波礼物" if frames >= 3 else "刚有人送了礼物")
            + "（平台没给出是谁送的、送的什么，别编名字和礼物名）"
        )
    joins, follows = [], []
    for event in events:
        age = _age(event, now)
        if age is None or not 0 <= age <= RECENT_SECONDS:
            continue
        name = str(event.get("nickname") or "").strip()
        if not readable(name):
            name = "一位家人"
        if event.get("kind") == "fanclub" and event.get("fanclub_action") == "join":
            joins.append(name)
        elif event.get("kind") == "social" and event.get("action") == 1:
            follows.append(name)
    if joins:
        just_now.append("、".join(dict.fromkeys(joins[-3:])) + " 刚加入了粉丝团（亮了灯牌）")
    if follows:
        just_now.append("、".join(dict.fromkeys(follows[-3:])) + " 刚关注了你")
    vips = vip_arrivals(events, now, supporters=supporters)
    for vip in vips[-2:]:
        just_now.append(f"{vip['昵称']} 进来了（{vip['是谁']}）")
    top = top_supporters(groups)
    best = max(
        (g for g in recent_groups if g["tier"]), key=lambda g: TIER_RANK[g["tier"]], default=None
    )
    framed = " ".join(str(g["gift"] or "") for g in recent_groups)
    oral = [
        x
        for x in spoken
        if x["thanked"]
        and x["gift"] not in framed
        and _age({"received_at": x["at"]}, now) is not None
        and _age({"received_at": x["at"]}, now) <= RECENT_SECONDS
    ]
    said = [
        (
            f"主播口述：{x['sender']} 送了{x['gift']}"
            if x["sender"]
            else f"主播口述：有人送了{x['gift']}"
        )
        + f"（{TIER_TEXT.get(x['tier'], '礼物')}；平台没给这条送礼消息，未经平台确认）"
        for x in oral
    ]
    said += [
        f"{x['who']} 提到{x['gift']}（{TIER_TEXT.get(x['tier'], '礼物')}，只是说到，没送）"
        for x in spoken
        if not x["thanked"] and x["who"] != "主播"
    ][-2:]
    intents = gift_intents(events, now)
    brothers = big_brothers(profiles, events, now)
    oral_best = max(
        (x for x in oral if x["tier"]), key=lambda x: TIER_RANK[x["tier"]], default=None
    )
    chance, tags = opportunity(
        pk=pk,
        best=best,
        any_gift=bool(recent_groups) or bool(unknown),
        joins=joins,
        follows=follows,
        vips=vips,
        last_gift_age=_since_last_gift(events, groups, now),
        mode=mode,
        trigger_type=trigger_type,
        oral=oral_best,
        intents=intents,
        brothers=brothers,
        support_due=support_due(recent_cards, now, mode),
    )
    out = {}
    if just_now:
        out["刚刚"] = just_now
    if said:
        out["口述礼物"] = said[-3:]
    if intents:
        out["送礼意向"] = [
            f"{x['who']}：{x['what']}"
            + (f"（{'、'.join(x['gifts'])}）" if x["gifts"] else "")
            + f"——原话「{x['line']}」"
            for x in intents
        ]
    if brothers:
        out["大哥"] = brothers
    if top:
        out["最近送礼前几位"] = top
    if chance:
        out["机会"] = chance
        out["时机"] = moment_of(tags, pk)
    return out, tags, vips


SUPPORT_CARDS = 6  # C-4: this many cards in a row without a revenue hook …
SUPPORT_SECONDS = 240.0  # … and this long since the last one: a gentle support moment
REVENUE_HOOKS = {"gift", "fanclub", "follow"}


def support_due(recent_cards, now, mode):
    """C-4: a room where the cards went a while without any support ask gets a gentle, topic-bound support moment."""
    cards = list(recent_cards or ())
    if mode == "companion" or len(cards) < SUPPORT_CARDS:
        return False
    if any(c.get("hook") in REVENUE_HOOKS for c in cards[-SUPPORT_CARDS:]):
        return False
    last = None
    for card in reversed(cards):
        if card.get("hook") in REVENUE_HOOKS:
            last = _time(card.get("created_at"))
            break
    return last is None or (now - last).total_seconds() >= SUPPORT_SECONDS


def moment_of(tags, pk):
    """The kind of revenue moment behind 机会 (what a card must pick up): 礼物 / 加团 /
    老粉进场 / PK / 气氛 ."""
    if (pk or {}).get("phase") in {"battle", "double"}:
        return "PK"
    if "intent" in tags:
        return "送礼意向"
    if "gift" in tags:
        return "礼物"
    if "follow" in tags:
        return "加团"
    if "big_fan" in tags:
        return "老粉进场"
    if "support" in tags:
        return "支持"
    return "气氛"


def _since_last_gift(events, groups, now):
    """Seconds since the last gift; with none, how long we have been watching (None when that
    is shorter than NO_GIFT_SECONDS: "no gift for a while" needs a while of watching)."""
    if groups and groups[-1]["last_at"]:
        return (now - groups[-1]["last_at"]).total_seconds()
    first = min((t for t in (_time(e.get("received_at")) for e in events) if t), default=None)
    watched = (now - first).total_seconds() if first else 0.0
    return watched if watched >= NO_GIFT_SECONDS else None


PK_PLAYS = {
    "final": "PK最后冲刺：只剩几十秒，短句喊一个目标（守住/反超），点名谢正在出手的人",
    "double": "PK加成时刻：这会儿送的礼物算得多，短句带大家抓住这波",
    "zero": "PK我方还没破零：喊大家一起破零，第一份支持的人记一功（零门槛：小心心也算）",
    "behind_close": "PK落后一点点：告诉大家差一点就反超，喊一波一起冲，点名谢已经出手的人",
    "behind_far": "PK落后很多：不硬喊冲分，定个小目标（比如拿个首胜加成、守住体面、"
    "比助力人数），轻松带节奏",
    "ahead": "PK领先：提醒大家守住（守塔），别让对面最后偷塔，谢出力的人",
    "battle": "PK对战中：带一波拉票节奏，点名谢出手的人",
}


def opportunity(
    *,
    pk=None,
    best=None,
    any_gift=False,
    joins=(),
    follows=(),
    vips=(),
    last_gift_age=None,
    mode=None,
    trigger_type=None,
    oral=None,
    intents=(),
    brothers=(),
    support_due=False,
):
    """(the revenue moment in words for the writer, KB scene tags) — most urgent first.

    Tags outside the KB's scene list (intent, support) only name the moment (moment_of);
    live_knowledge ignores tags it does not know."""
    pk = pk or {}
    phase = pk.get("phase")
    tags = []
    if phase in {"battle", "double"}:
        ours, theirs, left = pk.get("ours"), pk.get("theirs"), pk.get("seconds_left")
        known = type(ours) is int and type(theirs) is int
        if isinstance(left, (int, float)) and 0 < left <= 40:
            key = "final"
        elif phase == "double" or (pk.get("multiplier") or 1) > 1:
            key = "double"
        elif known and ours == 0:
            key = "zero"
        elif known and ours < theirs:
            close = theirs - ours <= max(50, 0.3 * theirs)
            key = "behind_close" if close else "behind_far"
        elif known and ours > theirs:
            key = "ahead"
        else:
            key = "battle"
        if best and TIER_RANK.get(best["tier"], 0) >= TIER_RANK["mid"]:
            return PK_PLAYS[key] + f"；{gift_phrase(best)}，先点名谢TA", tags + ["gift"]
        return PK_PLAYS[key], tags
    if phase == "punish":
        return "", tags
    if best and TIER_RANK.get(best["tier"], 0) >= TIER_RANK["big"]:
        return (
            f"大礼物：{gift_phrase(best)}。点名条已经在念名字道谢，你这句要把这份礼物接住：真诚又有梗地夸TA"
            "（给TA起个今晚的封号、说这份礼物换来什么——为TA唱一段、点亮了什么），再顺势把气氛带给全场"
            "（请大家给TA刷个666/扣个字夸TA），不报数字；这会儿不喊小心心",
            ["gift", "big_fan"],
        )
    if oral and TIER_RANK.get(oral["tier"], 0) >= TIER_RANK["big"]:
        who = oral["sender"] or "送礼的家人"
        return (
            f"主播刚口头谢了{who}的{oral['gift']}（主播口述，平台没给送礼消息）：顺着她的感谢把这份心意接住——"
            "主播说了是谁才点名夸TA，给TA一个今晚的封号、说这份礼物换来了什么，再把气氛带给全场；"
            "不报数字，不叫公屏「回礼」",
            ["gift", "big_fan"],
        )
    if any_gift:
        named = f"：{gift_phrase(best)}" if best else ""
        return (
            f"刚有人送礼物{named}。点名条已经在道谢，你这句做接力：把这份心意变成全场的小目标或小节目"
            "（点亮展馆、为TA唱一段、给TA一个专属称呼），轻松不施压",
            ["gift"],
        )
    if intents:
        last = intents[-1]
        host = [x for x in intents if x["who"] == "主播"]
        viewer = [x for x in intents if x["who"] != "主播"]
        parts = []
        if host:
            parts.append(
                "主播在挑/在要礼物：帮她要得漂亮、好玩（说清这份礼物对她意味着什么、给个现在送的理由），不替她推掉、不说「不用送」"
            )
        if any(x["what"] in {"嫌贵", "没钱"} for x in viewer):
            parts.append(
                "有观众嫌贵或手头紧：给TA一个台阶（心意到了、陪着聊就很好、先记账等你方便），"
                "但不劝观众别花、不说「我这不收钱」，不否定主播在要"
            )
        if any(x["what"] in {"问送什么", "想送"} for x in viewer):
            parts.append(
                "有观众在问送什么/想送：大方接住，按主播在挑的说，或给两三个由小到大的选择让TA挑，不报数字"
            )
        if parts:
            return "送礼意向（" + last["who"] + "）：" + "；".join(parts), ["gift", "intent"]
    if joins:
        return (
            "有人刚加入粉丝团：点名欢迎TA进团，给团里的家人一个归属感（团号、自家人）；"
            "要邀请就对全场说（「还没入团的家人一起来」），不再叫刚入团的这位亮灯牌",
            ["follow"],
        )
    if vips and mode != "lively":
        vip = vips[-1]
        masked = vip["昵称"].startswith("一位老粉")
        who = "一位昵称打码的老粉" if masked else vip["昵称"]
        greet = "欢迎这位老粉（别念打码的昵称）" if masked else "点名欢迎"
        return (
            f"{who}（{vip['是谁']}）刚进来：{greet}、接一句和TA有关的话，"
            "让TA觉得被记得；不直接开口要礼物",
            ["big_fan"],
        )
    if follows and len(follows) >= 2:
        return "几位新朋友刚关注：欢迎他们，顺势邀请点个灯牌加粉丝团，零门槛", ["follow"]
    if support_due and mode != "companion":
        return (
            "这一阵的建议都没带支持：顺着正在聊的内容和情绪，自然带一个支持动作（新朋友点个关注、"
            "还没入团的亮个灯牌、为这段话题点一首歌），和话题绑在一起，真诚不施压；情感、聊天场也一样要有",
            ["no_gift", "support"],
        )
    if mode == "lively" and last_gift_age is not None and last_gift_age >= NO_GIFT_SECONDS:
        return (
            "公屏气氛不错但一阵没人送礼：可以好玩地要个支持（点歌、定个一起完成的小目标、新朋友点关注），"
            "和刚聊的话题绑在一起，不卖惨不施压",
            ["no_gift"],
        )
    return "", tags


# ---------------------------------------------------------------- support cards
# ④A: gift names spoken in the transcript or typed in comments, and gift intent (a viewer
# asking what to send, finding it too dear, out of money; the streamer picking / asking).
# A guest connection gets no gift frames at all (根因调查: the 跑车 / 飞机 never reached
# the model), so what the streamer says aloud is often the only trace of a gift.

# Colloquial names → catalog names (the catalog has 私人飞机, not 飞机).
GIFT_ALIASES = {
    "飞机": "私人飞机",
    "小飞机": "私人飞机",
    "城堡": "梦幻城堡",
    "马车": "浪漫马车",
    "游轮": "豪华邮轮",
    "邮轮": "豪华邮轮",
    "火箭": "钻石火箭",
    "抖音一号": "抖音1号",
    "抖一": "抖音1号",
    "抖1": "抖音1号",
    "嘉年华": "嘉年华",
    "跑车": "跑车",
    "直升机": "直升机",
    "钻戒": "真爱钻戒",
}
# Catalog names that are everyday words: never read as a gift without the alias table.
COMMON_GIFT_WORDS = {
    "抖音",
    "比心",
    "心疼",
    "服了",
    "下饭",
    "叫好",
    "好戏",
    "红包",
    "假笑",
    "补票",
    "开球",
    "投篮",
    "足球",
    "篮球",
    "西瓜",
    "番茄",
    "寿司",
    "生煎",
    "变脸",
    "木马",
    "戏票",
    "苟住",
    "动听",
    "舞鞋",
    "乐谱",
    "戏楼",
    "鹤彩",
    "顶榴",
    "牛啤",
    "踢走",
    "狠菜",
    "恨意",
    "林树",
    "LL",
    "GG",
    "玫瑰",
    "鲜花",
    "小心心",
    "粉丝团灯牌",
    "人气票",
    "加油鸭",
    "棒棒糖",
}
# Kuaishou panel gifts (≥ MENTION_MIN_DIAMONDS 快币) whose names are everyday
# phrases a viewer types or a streamer says without meaning the gift (「主播我真的喜欢你」).
KUAISHOU_COMMON_GIFT_WORDS = {
    "超神",
    "笑一个",
    "喜欢你",
    "亲亲你",
    "要爱了",
    "捏捏脸",
    "摸摸头",
    "捧脸杀",
    "显眼包",
    "上上签",
    "YYDS",
    "一路有你",
    "一生陪伴",
    "双向奔赴",
    "终于等到你",
    "全军出击",
    "千军万马",
    "誓死守护",
    "决胜时刻",
    "泼天富贵",
    "三生三世",
    "专属浪漫",
    "甜蜜如你",
    "为爱干杯",
    "做我的新娘",
    "娶你进门",
    "陪你看日出",
    "请你看电影",
    "转角遇到爱",
    "真心话大挑战",
    "胜利握手",
}
COMMON_BY_PLATFORM = {"kuaishou": KUAISHOU_COMMON_GIFT_WORDS}
MENTION_MIN_DIAMONDS = 99  # 亲吻 and up: smaller ones are everyday asks, not a gift event
GIFT_CONTEXT = re.compile(
    r"(?:送|刷|谢谢?|感谢|多谢|来(?:个|一个|一波)?|整(?:个|一个)|给我|要|想要|收到|收了|点亮|上(?:个|一个)|"
    r"一个|个|的|或者?是?|还是|和|跟)\s*$"
)
GIFT_AFTER = re.compile(
    r"^\s*(?:送|刷|来|走|整|也行|就行|吗|呢|呀|啊|吧|太贵|好贵|贵|×|x|\*|怎么样|好不好|行不行|可以吗)"
)
THANKED = re.compile(
    r"(?:谢谢|感谢|多谢|谢)\s*(?:我们?|咱们?|我的|咱家)?\s*([^\s，,。！!？?的]{1,12}?)\s*的\s*$"
)
MENTION_SECONDS = 120.0


@functools.cache
def _gift_names(platform="douyin"):
    """name → unit diamonds for every catalog gift worth a mention (≥ MENTION_MIN_DIAMONDS),
    plus the aliases; longest first so 「私人飞机」 wins over 「飞机」."""
    from . import gift_catalog

    rows = {}
    for row in (gift_catalog.catalog(platform).get("gifts") or {}).values():
        if isinstance(row, list) and row and isinstance(row[0], str) and type(row[1]) is int:
            rows.setdefault(row[0], row[1])
    common = COMMON_GIFT_WORDS | COMMON_BY_PLATFORM.get(platform, set())
    names = {
        name: value
        for name, value in rows.items()
        if value >= MENTION_MIN_DIAMONDS and name not in common and len(name) >= 2
    }
    for alias, target in GIFT_ALIASES.items():
        if type(rows.get(target)) is int:
            names[alias] = rows[target]
    return dict(sorted(names.items(), key=lambda x: -len(x[0])))


@functools.cache
def _gift_pattern(platform="douyin"):
    """One alternation over every name, longest first (the scheduler reads every comment and
    transcript piece of the last two minutes on each 0.5 s tick)."""
    names = _gift_names(platform)
    return re.compile("|".join(re.escape(n) for n in names)) if names else None


@functools.lru_cache(maxsize=4096)
def gift_mentions(text, platform="douyin"):
    """((gift name as said, unit diamonds, start, end), …) in `text`: a gift name with gift
    context around it (「感谢小鱼的飞机」「来个一眼心动」「嘉年华送不了」), longest name first,
    no overlaps."""
    text = str(text or "")
    pattern = _gift_pattern(platform)
    if pattern is None or not text:
        return ()
    names = _gift_names(platform)
    out = []
    for match in pattern.finditer(text):
        at, end = match.span()
        before, after = text[max(0, at - 8) : at], text[end : end + 6]
        if GIFT_CONTEXT.search(before) or GIFT_AFTER.search(after):
            out.append((match.group(), names[match.group()], at, end))
    return tuple(out)


def _host_said(event):
    """Transcript text that is (probably) the streamer's own: P's host / untagged pieces;
    the PK opponent's voice is left out, a mixed piece keeps its host sentences."""
    from .advice_v2 import host_words, speaker_of

    if speaker_of(event) == "opponent":
        return ""
    return (
        host_words(event)
        if speaker_of(event) in {"mixed", "unknown"}
        else str(event.get("text") or "")
    )


# the live session's platform, set by the advice runtime for each session's
# round (and inherited by the tasks it starts), so a Kuaishou session whose interaction
# stream is not connected still never prices a spoken gift from the Douyin catalog.
SESSION_PLATFORM = contextvars.ContextVar("advice_session_platform", default=None)


def events_platform(events, platform=None):
    """The session's platform for gift-name lookups: ``platform`` when given, else Kuaishou
    when any event came from the Kuaishou interaction stream, else Douyin. A Kuaishou session
    never prices a spoken gift name from the Douyin catalog."""
    if platform:
        return platform
    for event in events or ():
        if event.get("source") == "kuaishou_wss" or event.get("gift_platform") == "kuaishou":
            return "kuaishou"
    session = SESSION_PLATFORM.get()
    return session if session in {"douyin", "kuaishou"} else "douyin"


def spoken_gifts(events, now, *, seconds=MENTION_SECONDS, platform=None):
    """④A: gifts the streamer thanked aloud or that came up in comments in the last `seconds`.

    [{"id", "at", "who": "主播"|nickname, "gift", "tier", "sender", "thanked": bool}] — what
    the frames did not carry. `sender` only when the streamer said whose it was (「谢谢H的跑车」).
    Never platform facts: the writer says 主播口述 / 未经平台确认."""
    from . import gift_catalog

    events = list(events or ())
    platform = events_platform(events, platform)
    out, seen = [], set()
    for event in events:
        age = _age(event, now)
        if age is None or not 0 <= age <= seconds:
            continue
        kind = event.get("kind")
        if kind == "asr_final":
            text, who = _host_said(event), "主播"
        elif kind == "chat" and not _staff(event):
            text, who = str(event.get("text") or ""), str(event.get("nickname") or "观众")[:30]
        else:
            continue
        for name, unit, start, _end in gift_mentions(text, platform):
            thanked = THANKED.search(text[max(0, start - 20) : start])
            sender = None
            if who == "主播" and thanked:
                sender = re.sub(r"^(?:我们?|咱们?|我的)", "", thanked.group(1)).strip()
                # 「谢谢小雪送的跑车」「小鱼哥哥刷的飞机」「小雪给我的跑车」: the verb is no name
                sender = re.sub(r"(?:送|刷|打赏|给我|给咱|给)$", "", sender).strip() or None
            key = (who, name, sender)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "id": event.get("id"),
                    "at": event.get("received_at"),
                    "who": who,
                    "gift": name,
                    "tier": gift_catalog.tier(unit),
                    "sender": sender,
                    "thanked": bool(who == "主播" and thanked),
                }
            )
    return out


# 送礼意向: who wants to send what, who finds it dear, who is out of money, what she asks for.
ASK_WHAT = re.compile(
    r"要(?:什么|啥)礼物|想要(?:什么|啥)|送你(?:点)?(?:什么|啥)|刷(?:点)?(?:什么|啥)|送(?:点)?什么|"
    r"要啥|喜欢(?:什么|啥)礼物|给你刷|给你送|我送你|我给你刷|等我.{0,6}(?:刷|送)|(?:解了|发工资|有钱).{0,6}(?:刷|送)"
)
TOO_DEAR = re.compile(r"太贵|好贵|贵了|这么贵|送不起|刷不起|送不了|刷不了|舍不得|买不起")
NO_MONEY = re.compile(
    r"没钱|没余额|余额不足|穷|吃土|卡被?停|充不了|充不进|冲不了|月底|发工资|窝囊费|工资没发|没人民币|没卡"
)
HOST_ASKS = re.compile(
    r"(?:给我|帮我)(?:刷|送|来|整|点)|谁(?:来|给我|送|刷)|(?:我想要|想看|许愿|许个愿|选一个|挑一个|就要)|"
    r"来(?:个|一个|一波)|安排(?:一个|个)|点亮|冲一波"
)
INTENT_SECONDS = 150.0


def gift_intents(events, now, *, seconds=INTENT_SECONDS, platform=None):
    """④A 送礼意向 in the last `seconds`: [{"who", "what", "line"}], newest last.

    what: 问送什么 / 想送 / 嫌贵 / 没钱 / 主播在挑 / 主播在要. Program-read from the words only;
    the writer decides what it means (a viewer out of money may still want to send later)."""
    events = list(events or ())
    platform = events_platform(events, platform)
    out = []
    for event in events:
        age = _age(event, now)
        if age is None or not 0 <= age <= seconds:
            continue
        kind = event.get("kind")
        if kind == "chat" and not _staff(event):
            text = str(event.get("text") or "")
            name = str(event.get("nickname") or "观众").strip()[:30]
            who = name if readable(name) else "一位观众（昵称打码，别念名字）"
            gifts = [m[0] for m in gift_mentions(text, platform)]
            if TOO_DEAR.search(text):
                what = "嫌贵"
            elif NO_MONEY.search(text):
                what = "没钱"
            elif ASK_WHAT.search(text):
                what = "问送什么" if re.search(r"什么|啥", text) else "想送"
            else:
                continue
        elif kind == "asr_final":
            text = _host_said(event)
            gifts = [m[0] for m in gift_mentions(text, platform)]
            who = "主播"
            if not gifts and not HOST_ASKS.search(text):
                continue
            # Routine asks (点亮灯牌、冲一波、小心心) are no gift intent; naming a gift or asking
            # for a gift / to be sent one is.
            if not gifts and not re.search(r"礼物|刷|送|选一个|挑一个|许愿|许个愿", text):
                continue
            what = "主播在挑" if re.search(r"选|挑|许愿|想要|想看|就要", text) else "主播在要"
        else:
            continue
        line = re.sub(r"\s+", " ", text).strip()[:60]
        out.append({"who": who, "what": what, "gifts": gifts[:3], "line": line})
    return out[-4:]


# ⑪ 大哥 / 常送礼 (标「大哥」「常送礼」, no percentages). Order: 消费等级 (pay_grade,
# only when the session's data is real — a guest connection gets the placeholder 1 for
# everyone), 粉丝团等级, gifts this session, gifts in earlier sessions (hashed memory).
# 财富等级 ≥30 算「大哥」，≥15 算「常送礼」; 调门槛只改设置
# (viewer_big_pay_grade / viewer_regular_pay_grade), not code. These are the defaults.
BIG_PAY_GRADE = 30
REGULAR_PAY_GRADE = 15
_grade_settings = {}


def configure_pay_grades(settings):
    """Bind the settings the 大哥 / 常送礼 wealth-level thresholds are read from (the advice
    controller does this at start; read on every call, so an in-place settings change applies)."""
    global _grade_settings
    _grade_settings = settings if isinstance(settings, dict) else {}


def _grade_setting(key, default):
    value = _grade_settings.get(key, default)
    return value if type(value) is int and 1 <= value <= 200 else default


def pay_grade_limits():
    """{"big": 大哥 门槛, "regular": 常送礼 门槛}; an invalid value falls back to its default and
    「常送礼」 never needs more than 「大哥」."""
    big = _grade_setting("viewer_big_pay_grade", BIG_PAY_GRADE)
    regular = min(_grade_setting("viewer_regular_pay_grade", REGULAR_PAY_GRADE), big)
    return {"big": big, "regular": regular}


BIG_SESSION_DIAMONDS = 1000  # one session's gifts from this viewer (a 私人飞机 is 3000)
BIG_PAST_SESSIONS = 2  # earlier sessions with a big gift (≥ BIG_SESSION_DIAMONDS)
REGULAR_GIFT_LINES = 3
REGULAR_PAST_SESSIONS = 2
CORE_FANCLUB = 10


def grades_real(events):
    """消费等级 is real data only when read from the verified field (the old
    decoder read a badge image type — 1 for everyone)."""
    from .live_wire import pay_grade_of

    return any(pay_grade_of(e) is not None for e in events)


# Reserved key in the audience ``memory`` dict: the ledger's latest board (the runtime's event
# window holds no stats events). Author ids are digit strings, so it never collides.
BOARD_KEY = "_top_viewers"
# author id → notes from earlier sessions [{"内容", "来自": "那场"}]. Kept apart
# from the gift summary: a viewer with notes is not a past gift-giver, nor a 老粉 on that alone.
NOTES_KEY = "_viewer_notes"


def contribution_board(events, memory=None):
    """The newest 在线贡献前三 the platform sent: viewer key → rank (1–3).

    RoomUserSeq ranks the viewers *still in the room* by this session's contribution (the
    avatars at the top right); no score, so it is a hint, never a 大哥 tag on its own. Hidden
    神秘人 and masked placeholders are skipped (no id to match them to a viewer)."""
    from .live_wire import MASKED_IDS

    boards = [e.get("top_viewers") for e in reversed(events)]
    boards.append((memory or {}).get(BOARD_KEY))
    for board in boards:
        if not isinstance(board, list):
            continue
        out = {}
        for row in board[:3]:
            if not isinstance(row, dict) or row.get("hidden") or type(row.get("rank")) is not int:
                continue
            aid = str(row.get("author_id") or "")
            if aid and aid not in MASKED_IDS:
                out.setdefault("id:" + aid, row["rank"])
        return out
    return {}


def _viewer_id(event):
    aid = _author(event)
    name = str(event.get("nickname") or "").strip()
    if aid:
        return "id:" + aid
    return "nick:" + name if name and readable(name) else ""


def viewer_profiles(events, *, memory=None, spoken=None):
    """viewer key → {"name", "tags", "basis", "rank", "grade", "fanclub", "admin",
    "session_value", "gift_lines", "past"} for every viewer seen in `events`.

    `memory` maps author id → earlier sessions' gift summary from the audience memory
    ({"sessions": n with gifts, "big_sessions": n with a big gift, "streak": consecutive
    recent sessions with gifts, "gifts": [names]}); `spoken` is spoken_gifts() (a gift the
    streamer thanked aloud counts for the named sender, marked 主播口述). The tags are what the
    page shows (「大哥」「常送礼」「管理员」); basis says why, in words, for the writer."""
    from .live_staff import ROLES
    from .live_wire import pay_grade_of

    real = grades_real(events)
    limits = pay_grade_limits()
    board = contribution_board(events, memory)
    names = names_by_author(events)
    out = {}
    platform = events_platform(events)
    # One platform id behind many different names is a mask the id list does not know (an
    # export hashes 「111111」, a new placeholder may appear): those viewers stay unknown.
    seen_names = {}
    for event in events:
        aid, name = _author(event), str(event.get("nickname") or "").strip()
        if aid and name:
            seen_names.setdefault(aid, set()).add(name)
    shared = {aid for aid, nicks in seen_names.items() if len(nicks) >= 3}

    def row(key, name):
        return out.setdefault(
            key,
            {
                "name": name,
                "grade": None,
                "fanclub": 0,
                "admin": False,
                "session_value": 0,
                "gift_lines": 0,
                "gifts": [],
                "spoken": [],
                "past": None,
                "notes": [],
                "joined": False,
            },
        )

    for event in events:
        key = _viewer_id(event)
        if not key or _author(event) in shared:
            continue
        name = str(event.get("nickname") or "").strip() or names.get(_author(event)) or ""
        item = row(key, name[:30])
        if name and not item["name"]:
            item["name"] = name[:30]
        grade = pay_grade_of(event) if real else None
        if grade is not None:
            item["grade"] = max(item["grade"] or 0, grade)
        if event.get("gender") in ("male", "female") and not item.get("gender"):
            item["gender"] = event["gender"]
        if type(event.get("fanclub_level")) is int:
            item["fanclub"] = max(item["fanclub"], event["fanclub_level"])
        if event.get("kind") == "fanclub" and event.get("fanclub_action") == "join":
            item["joined"] = True
        if (
            event.get("viewer_role") == "admin"
            or event.get("platform_admin")  # an old-fan admin, answered as a viewer
            or (event.get("viewer_role") in ROLES and event.get("viewer_role") != "insider")
        ):
            item["admin"] = True
    for group in gift_groups(events, names):
        if not group["author"] or group["author"] in shared:
            continue
        item = row("id:" + group["author"], group["name"] or names.get(group["author"]) or "")
        item["gift_lines"] += 1
        if type(group["value"]) is int:
            item["session_value"] += group["value"]
        if group["gift"]:
            item["gifts"].append(group["gift"])
    by_name = {v["name"]: k for k, v in out.items() if v["name"]}
    for item in spoken or ():
        sender = item.get("sender")
        if not sender:
            continue
        key = by_name.get(sender) or next(
            (k for n, k in by_name.items() if len(sender) >= 2 and (sender in n or n in sender)),
            None,
        )
        if key is None:
            continue
        framed = " ".join(out[key]["gifts"])
        if item["gift"] in framed or GIFT_ALIASES.get(item["gift"], "\0") in framed:
            continue  # a frame already counted this gift: her thanks adds no value
        out[key]["spoken"].append(item["gift"])
        # The session's own catalog: a Kuaishou 「跑车」 is 666 快币, not Douyin's 1200.
        unit = _gift_names(platform).get(item["gift"])
        if type(unit) is int:
            out[key]["session_value"] += unit
    for key, item in out.items():
        aid = key[3:] if key.startswith("id:") else None
        past = (memory or {}).get(aid) if aid else None
        item["past"] = past if isinstance(past, dict) else None
        notes_map = (memory or {}).get(NOTES_KEY)
        notes = notes_map.get(aid) if aid and isinstance(notes_map, dict) else None
        item["notes"] = (
            [n for n in notes if isinstance(n, dict) and n.get("内容")][:3]
            if isinstance(notes, list)
            else []
        )
        tags, basis = [], []
        grade = item["grade"]
        past = item["past"] or {}
        big_past = int(past.get("big_sessions") or 0)
        past_gift = int(past.get("sessions") or 0)
        big = (
            (grade is not None and grade >= limits["big"])
            or item["session_value"] >= BIG_SESSION_DIAMONDS
            or big_past >= BIG_PAST_SESSIONS
        )
        # the wealth level is real now (platform-wide lifetime spending).
        # kept it as a signal: ≥ big → 大哥, ≥ regular → 常送礼 (both settings), besides the
        # gift evidence here (this session or earlier ones).
        regular = not big and (
            (grade is not None and grade >= limits["regular"])
            or item["gift_lines"] >= REGULAR_GIFT_LINES
            or past_gift >= REGULAR_PAST_SESSIONS
        )
        if big:
            tags.append("大哥")
        elif regular:
            tags.append("常送礼")
        if item["admin"]:
            tags.append("管理员")
        item["board_rank"] = board.get(key)
        if item["board_rank"]:
            basis.append(f"在线贡献前三（第{item['board_rank']}）")
        if grade is not None and grade > 1:
            basis.append(f"财富等级{grade}级（全平台累计）")
        if item["fanclub"] >= 1:
            basis.append(f"粉丝团{item['fanclub']}级")
        gifts = list(dict.fromkeys(item["gifts"] + item["spoken"]))
        if gifts:
            label = "本场送过" + "、".join(gifts[:3])
            if item["spoken"] and not item["gifts"]:
                label += "（主播口述，未经平台确认）"
            basis.append(label)
        elif item["gift_lines"]:
            basis.append("本场送过礼物")
        if past_gift:
            streak = int(past.get("streak") or 0)
            text = f"之前{past_gift}场送过礼物"
            if big_past:
                text += f"（{big_past}场送过大礼物）"
            if streak >= 2:
                text += f"，最近连续{streak}场都送了"
            basis.append(text)
        item["tags"] = tags
        item["basis"] = "，".join(basis)
        item["rank"] = (
            2 if big else 1 if regular else 0,
            grade or 0,
            item["fanclub"],
            item["session_value"],
            past_gift,
            -(item["board_rank"] or 4),
        )
    return out


def profile_of(profiles, event):
    """The viewer_profiles row for an event's sender, or None."""
    key = _viewer_id(event)
    return (profiles or {}).get(key) if key else None


def big_brothers(profiles, events, now, *, seconds=RECENT_SECONDS):
    """大哥 / 常送礼 viewers active in the last `seconds` (said something, sent, came in)."""
    active = {}
    for event in events:
        age = _age(event, now)
        if age is None or not 0 <= age <= seconds:
            continue
        key = _viewer_id(event)
        item = (profiles or {}).get(key) if key else None
        if item and {"大哥", "常送礼"} & set(item["tags"]) and readable(item["name"]):
            active[key] = item
    from .advice_r5 import GENDER_WORD, display_tags

    ranked = sorted(active.values(), key=lambda r: r["rank"], reverse=True)
    # the label and the gender tell the writer 哥 / 姐 / neither.
    return [
        {
            "昵称": r["name"],
            "标签": "、".join(display_tags(r)),
            "性别": GENDER_WORD.get(r.get("gender"), "不知道"),
            "依据": r["basis"] or "程序统计",
        }
        for r in ranked[:3]
    ]
