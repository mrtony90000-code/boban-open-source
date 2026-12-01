"""Roll-call strip: who to thank by name right now. Program-built, no model call."""

import re
from datetime import UTC, datetime

from .persona.projections import confirmed_entries

WINDOW_SECONDS = 90
ORDER = ("礼物", "加团", "关注", "熟面孔", "夸赞", "进场")
TIER_SLOTS = {"大": ("gift_large",), "中": ("gift_medium",), "小": ("gift_small",)}
LINE_SLOTS = {
    "礼物": ("gift_thanks",),
    "加团": ("fanclub_strategy",),
    "关注": ("follow_thanks",),
    "夸赞": ("praise_template",),
    "熟面孔": ("follower_strategy",),
    "进场": ("welcome", "stranger_strategy"),
}
# Program variants rotated after the persona lines so one strip does not repeat a single line.
VARIANTS = {
    "礼物": ("谢谢{names}的礼物！", "{names}太给力了，谢谢！", "收到{names}的心意啦，谢谢！"),
    "加团": ("欢迎{names}加入粉丝团！", "{names}进团啦，以后就是自家人！"),
    "关注": ("谢谢{names}的关注～", "欢迎{names}，关注了就常来玩！", "{names}，谢谢关注！"),
    "夸赞": ("谢谢{names}的支持～", "{names}夸得我都不好意思了～"),
    "熟面孔": ("{names}又来啦～", "{names}来了，好久不见！", "老朋友{names}到了～"),
    "进场": ("欢迎{names}来玩～", "{names}来啦，随便坐～", "欢迎{names}，进来就是朋友～"),
}
FALLBACK = {
    "礼物": "谢谢{names}的礼物！",
    "加团": "欢迎{names}加入粉丝团，以后就是自家人了！",
    "关注": "谢谢{names}的关注～",
    "夸赞": "谢谢{names}的支持～",
    "熟面孔": "{names}又来啦～",
    "进场": "欢迎{names}来玩～",
}


def clean_name(name):
    """Read-aloud name: drop bracketed notes and schedule/ad tails some viewers put in nicknames."""
    value = re.sub(r"[（(【\[{《].*?[）)】\]}》]", "", str(name))
    value = re.sub(
        r"(?:每天|天天)?(?:早上|上午|中午|下午|晚上|凌晨)?\d{1,2}[:：点][\d分半]*.*$", "", value
    )
    value = re.sub(r"(?:每天|天天).*?开播.*$", "", value).strip(" ~～-_|·")
    return value or str(name)


# Entering / returning / praising viewers are greeted, not asked to follow: follow guidance is
# quota-limited on model cards, and a strip refreshing every few seconds would beg constantly.
NO_ASK = {"进场", "熟面孔", "夸赞"}
ASK = re.compile(r"关注|粉丝团|灯牌|小心心|送个|刷个")


MARKETING = re.compile(
    r"平台|[Vv]\d|版本|订单|处理|官方|客服|代理|招商|加盟|专卖|批发|工厂|公司|商行|店铺|"
    r"http|www|\.com|微商|货源"
)
PLURAL = re.compile(r"几位|各位|你们|这么多|又进来几|一群|好几个")
GREETING = {"进场", "熟面孔", "关注"}
GREETING_MAX_CHARS = 18
MASKED = re.compile(r"[*＊]{2,}")  # 平台打码昵称（「戊***」）念不出口


def without_asks(line):
    """Cut the line at its first ask; what follows usually only makes sense with it."""
    parts = re.split(r"(?<=[，,。！!～~？?])", line)
    kept = []
    for part in parts:
        if ASK.search(part):
            break
        kept.append(part)
    return "".join(kept).strip().rstrip("，,")


def _rank(e):
    return (
        {"streamer": 0, "live_session": 1}.get(e.get("origin"), 2),
        {"quote": 0, "observed": 1, "drafted": 2}.get(e.get("form", "observed"), 1),
    )


def _key_user(names, key_users):
    """The plan's key user whose nickname matches one of these read-aloud names."""
    for user in key_users or ():
        nick = clean_name(user.get("nickname") or "").strip()
        if len(nick) < 2:
            continue
        for name in names:
            if name and len(name) >= 2 and nick in name:  # "小王" is not "小王子"
                return name, user
    return None


# Words a streamer says to everyone (「宝贝们」「家人们」): a viewer nicknamed like this is not
# taken as thanked when she says it.
COMMON_WORDS = frozenset(
    "宝贝 宝宝 宝子 家人 家人们 老铁 兄弟 姐妹 姐姐 哥哥 大哥 老板 美女 帅哥 小可爱 可爱 开心 快乐 "
    "谢谢 欢迎 主播 朋友 大家 亲爱的 晚安 早安 你好".split()
)


def spoken_name(name):
    """The part of a nickname she can say: letters and digits only (「糖糖🍬」 → 「糖糖」)."""
    return re.sub(r"[^\w]|_", "", clean_name(name or "")) if name else ""


def _said_since(name, at, spoken, lyrics=frozenset()):
    """B15: the streamer already said this name after the row came in. Lyrics, the
    linked anchor and names too short or too common to tell apart are not evidence."""
    name = spoken_name(name)
    if len(name) < 2 or name.removesuffix("们") in COMMON_WORDS:
        return False
    for line in spoken:
        if line.get("speaker") == "opponent":
            continue  # 连麦对面 saying the name is not her thanking the viewer
        if line.get("id") is not None and line.get("id") in lyrics:
            continue  # a song line that happens to contain the name
        try:
            after = datetime.fromisoformat(line["received_at"]) >= at
        except (KeyError, TypeError, ValueError):
            continue  # no time, or naive against aware: not evidence either way
        if after and name in str(line.get("text") or ""):
            return True
    return False


def build(ledger, persona, *, now=None, rotation=0, banned=(), key_users=(), spoken=(), lyrics=()):
    """``spoken``: recent transcript lines; a name the streamer said after it came in is
    dropped from the strip by itself (直播中能自动就自动), as rows also age out after
    WINDOW_SECONDS. ``lyrics``: ids of transcript lines labelled as song lyrics."""
    lyrics = frozenset(lyrics or ())
    current = now or datetime.now(UTC)
    cleared = (ledger or {}).get("rollcall_cleared_seq", 0)
    groups, seen, praised, tiers = {}, set(), set(), []
    through = cleared
    for item in reversed((ledger or {}).get("rollcall", [])):
        if item.get("seq", 0) <= cleared:
            continue
        try:
            at = datetime.fromisoformat(item["at"])
            age = (current - at).total_seconds()
        except (KeyError, TypeError, ValueError):
            continue
        if age > WINDOW_SECONDS:
            continue
        if spoken and _said_since(item.get("nickname"), at, spoken, lyrics):
            continue
        through = max(through, item.get("seq", 0))
        key = (item["reason"], item.get("author_id"))
        if key in seen:
            continue
        seen.add(key)
        name = clean_name(item["nickname"])
        if (
            re.fullmatch(r"(?:用户)?\d{5,}", name)
            or MARKETING.search(name)
            or MASKED.search(name)
            or (re.search(r"[*＊]", name) and str(item.get("author_id")) in {"111111", "0"})
        ):
            # numeric ids, shop/ad nicknames and platform-masked ones (「戊***」, F7) are
            # counted, not read aloud
            name = None
        group = groups.setdefault(item["reason"], [])
        group.append(name)
        if item.get("praise"):
            praised.add(item["reason"])
        if item["reason"] == "礼物" and item.get("tier"):
            tiers.append(item["tier"])
    if not groups:
        return None
    entries = confirmed_entries(persona)
    rows = []
    for reason in ORDER:
        names = groups.get(reason)
        if not names:
            continue
        slots = LINE_SLOTS[reason]
        tier = (
            next((t for t in ("大", "中", "小") if t in tiers), None) if reason == "礼物" else None
        )
        if tier and any(e["slot"] in TIER_SLOTS[tier] for e in entries):
            slots = TIER_SLOTS[tier]  # thanks scaled to the gift (功能4 打赏用户按档位)
        readable = [n for n in names if n]
        if reason in {"进场", "熟面孔"} and not readable:
            continue  # nameless "进场 +1" rows are noise; "新朋友们…好久不见" contradicts itself
        shown = readable[:6]
        label = "、".join(shown[:3]) if shown else ("这位朋友" if len(names) == 1 else "新朋友们")
        options = sorted((e for e in entries if e["slot"] in slots), key=_rank)
        if reason == "夸赞" and reason not in praised:
            options = []  # cheers like "加油/支持" are not compliments; keep it generic
        lines = [
            (e["id"], without_asks(str(e["value"])) if reason in NO_ASK else str(e["value"]))
            for e in options
        ]
        if banned:
            from .live_knowledge import banned_decision

            lines = [(r, t) for r, t in lines if banned_decision(t, banned)[0] == "keep"]
        from .persona.synthesis import PROMISE

        own = {
            e["id"] for e in options if e.get("origin") == "streamer" or e.get("form") == "quote"
        }
        # Drafted lines must not promise ("我这儿天天在"); the streamer's own words may.
        lines = [(r, t) for r, t in lines if r in own or not PROMISE.search(t)]
        lines = [(ref, text) for ref, text in lines if text]
        if len(readable) == 1:
            lines = [(r, t) for r, t in lines if not PLURAL.search(t)]  # one person: no "几位"
        if reason in GREETING:
            # Greetings rotate every few seconds: long, situational persona lines ("看着咱中国健儿
            # 在赛场上跑…") fit one moment only, so only short ones join the rotation.
            lines = [
                (r, t) for r, t in lines if r is None or r in own or len(t) <= GREETING_MAX_CHARS
            ]
        if reason == "夸赞" and reason not in praised:
            lines = [(None, FALLBACK[reason].format(names=label))]  # cheers: one generic thanks
        else:
            lines += [(None, v.format(names=label)) for v in VARIANTS.get(reason, ())]
        # rotation advances each time the streamer clears a strip: persona lines first, then
        # the program variants, so consecutive strips do not repeat one line.
        lines = lines or [(None, FALLBACK[reason].format(names=label))]
        ref, line = lines[rotation % len(lines)]
        rows.append(
            {
                "reason": reason,
                "names": shown,
                "more": max(0, len(names) - len(shown)),
                "say": line or FALLBACK[reason].format(names=label),
                "persona_ref": ref,
                **({"tier": tier} if tier else {}),
            }
        )
    if key_users:
        # 本场方案的重点用户: their row comes first and uses the plan's greeting line.
        for row in rows:
            match = _key_user(row["names"], key_users)
            if not match:
                continue
            name, user = match
            line = str(user.get("how") or "").strip()
            if banned and line:
                from .live_knowledge import banned_decision

                if banned_decision(line, banned)[0] != "keep":
                    line = ""
            row["key_user"] = name
            if user.get("ref"):
                row["plan_ref"] = user["ref"]
            if line and row["reason"] != "礼物" and len(row["names"]) == 1:
                row["say"] = line if name in line else f"{name}，{line}"
                row["persona_ref"] = None
        rows.sort(key=lambda r: 0 if r.get("key_user") else 1)
    return {"rows": rows, "through_seq": through}
