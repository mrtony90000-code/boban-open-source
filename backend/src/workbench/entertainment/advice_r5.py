"""组：建议质量整改。

Program rules shared by the runtime and the replay (pure functions):

- A1 + D2 小心心: only in a PK (破零 / 拉票), while the streamer collects votes, or in a cold room;
  never to a 大哥 / 大姐 / 常送礼 viewer; at most one card per 10 minutes; not right after a big
  gift (thank first).
- A2 灯牌: not to a viewer already in the fan club; its own rate limit; a join invites the room.
- A3 + D1 称呼: the 「大哥」 tag reads 「大姐」 for a woman and 「大客户」 when the platform gave no
  gender; the streamer's own gender goes into the card material and a line where she calls
  herself by the wrong gender (男主播「姐帮你留着」) is rejected.
- A5 直播间关键词: room title + the portrait's content / talent tags, so 「和平」 is 和平精英.
- D7 建议风格: the streamer's own short style note, highest priority in the card material.

Internally the tag stays 「大哥」 (scheduling and ordering read it); only what is shown and what
the model reads uses the gendered label.
"""

from __future__ import annotations

import re
from datetime import datetime

# ---------------------------------------------------------------- A3 + D1 称呼

BOSS_TAG = "大哥"
BOSS_LABELS = {"male": "大哥", "female": "大姐", None: "大客户"}
BOSS_TAGS = frozenset(BOSS_LABELS.values())  # what the page may receive as the 大哥 tag


def boss_label(gender):
    return BOSS_LABELS.get(gender if gender in ("male", "female") else None)


def display_tags(row):
    """The profile row's tags as shown / told to the model: 大哥 → 大哥 / 大姐 / 大客户."""
    row = row or {}
    return [boss_label(row.get("gender")) if t == BOSS_TAG else t for t in row.get("tags") or ()]


GENDER_WORD = {"male": "男", "female": "女"}


def host_gender(profile, live=None):
    """The streamer's gender: the portrait's decision (her own word wins there), else a clear
    first-person statement in the room title or nickname; None when unknown."""
    from .persona import gender as rules

    value = rules.current(profile)
    if value:
        return value
    room = (live or {}).get("room") or {}
    return rules.text_gender([room.get("title"), room.get("owner_nickname")])


HOST_SELF_RULE = {
    "male": "主播是男的：自称只用「我」「哥」「哥哥我」这类，绝不自称姐、姐姐、老娘、本姑娘。",
    "female": "主播是女的：自称只用「我」「姐」「姐姐我」这类，绝不自称哥、哥哥、老子、本大爷。",
    None: "主播性别不确定：自称只用「我」，不自称哥、姐、老子、老娘。",
}
_CLAUSE = (
    r"(?:^|(?<=[，,。！!？?～~\s：:、「」“”『』…—]))(?:放心|行吧|好嘞|好的|哈哈|嘿嘿|得嘞|那)?"
)
# Only unambiguous self-reference counts: 「哥是本地人吗」「姐也来了啊」
# 「姐，给你唱一首」 address a viewer and must pass. Self: 「姐姐我」「老娘」「本姑娘」,
# 姐 / 哥 at a
# clause start doing something *to you* (「姐帮你留着」「放心姐帮你留着」), 姐 / 哥 as the one
# you tell (「你给姐说说」), or 「听姐的」.
_TO_YOU = (
    r"(?:我)?(?=给你|帮你|替你|带你|陪你|罩你|宠你|护着你|保护你|教你|请你|跟你说|跟你讲|为你|"
    r"唱给你|这就给你|马上给你)"
)
_TELL_ME = r"(?:给|跟)(?:{word})(?![姐们妹哥])(?=说说|讲讲|说一下|讲一下|交代|汇报|老实说)"
FEMALE_SELF = re.compile(
    r"姐姐我|你姐我|老娘|本姑娘|听姐的|"
    + _CLAUSE
    + r"(?:姐姐?|你姐)"
    + _TO_YOU
    + "|"
    + _TELL_ME.format(word="姐")
)
MALE_SELF = re.compile(
    r"哥哥我|你哥我|老子|本大爷|听哥的|"
    + _CLAUSE
    + r"(?:哥哥?|你哥)"
    + _TO_YOU
    + "|"
    + _TELL_ME.format(word="哥")
)


def wrong_self_gender(say, gender):
    """She calls herself by the other gender (unknown gender: by any gendered word)."""
    text = str(say or "")
    if gender != "female" and FEMALE_SELF.search(text):
        return True
    return gender != "male" and bool(MALE_SELF.search(text))


ADDRESS_RULE = (
    "称呼观众看identity.性别和money.大哥里的性别：女的叫姐（X姐、姐姐），男的叫哥；"
    "性别不知道就不叫哥也不叫姐，直接叫昵称或「家人」，人称用「TA」。"
    "标签「大姐」是送礼多的女观众，「大客户」是送礼多、性别不知道的观众。"
)

# ---------------------------------------------------------------- A5 直播间关键词

KEYWORD_FIELDS = ("supplementary", "content_interest", "fan_interest", "core_style")
NO_TITLE = {"", "标题未提供"}


def room_keywords(profile, live=None, limit=10):
    """[直播间标题, 画像内容标签…]: what this room is about (games, talents), for reading
    homophones in the transcript (「和平」 = 和平精英)."""
    from .persona.store import flat_tags

    out = []
    title = str(((live or {}).get("room") or {}).get("title") or "").strip()
    if title not in NO_TITLE:
        out.append("直播间标题：" + title[:40])
    try:
        tags = flat_tags(profile or {})
    except Exception:  # noqa: BLE001 - an odd old portrait just gives no tags
        tags = {}
    seen = set()
    for field in KEYWORD_FIELDS:
        for tag in tags.get(field) or ():
            tag = str(tag).strip()
            if tag and tag not in seen and len(seen) < limit:
                seen.add(tag)
    if seen:
        out.append("画像标签：" + "、".join(seen))
    return out


KEYWORD_RULE = (
    "room_keywords是直播间标题和主播画像里的内容标签（游戏、才艺、内容方向）：语音转写和弹幕常有"
    "同音错字、简称，先按这些关键词理解（比如游戏主播嘴里的「和平」多半是和平精英、「吃鸡」是游戏），"
    "不要按字面理解成别的意思。"
)

# ---------------------------------------------------------------- D7 建议风格

STYLE_KIND = "advice-style"
STYLE_MAX = 60


def clean_style(text):
    """One short line the streamer typed; control characters and extra spaces removed."""
    value = re.sub(r"[\x00-\x1f\x7f]", " ", str(text or ""))
    return re.sub(r"\s+", " ", value).strip()[:STYLE_MAX]


STYLE_RULE = (
    "streamer_style是主播自己写的「希望建议怎么说」，是最高优先级的风格要求："
    "在不违反平台规则和硬约束的前提下，每条候选都按它的方向写（比如「多节目效果、多互怼、少煽情」）。"
)

# ---------------------------------------------------------------- A1 + D2 小心心, A2 灯牌

HEART = re.compile(r"小心心")
# Only asks count here. 「小鱼姐这颗小心心」「谢谢小雪送的小心心」
# 「小雨送来小心心」「你们在刷小心心」「别刷小心心了」 thank, describe or refuse (小心心 is also a
# gift, catalog ids 463 / 15012); 「来个小心心」「小心心冲一波」「一人一个小心心」 ask for it.
_NOT_NOW = r"(?<![送飘扔在刚就又都还别])(?<!一直)(?<!连着)(?<!不用)(?<!正在)"
HEART_ASK = re.compile(
    _NOT_NOW + r"(?:来|刷|点|跟|扔|丢|撒|飘|冲|送|砸|给我|安排|点亮|点下)"
    r"(?:个|一个|一波|几个|点|一下|上|起|一颗|几颗|一送|一刷)?(?:零门槛的?)?小心心(?![了的])|"
    r"(?:一人|每人)一个小心心|[两三几]个小心心(?:也行|就够|就行)|"
    r"小心心(?:冲(?![到进])|走起|刷起来|刷一波|刷一刷|整一波|砸起来|送一送|别停|可以点|"
    r"安排(?!得)|跟上|跟一个|跟一波|来一波|来一个|点起来|点一点|飘一波|凑|列队|排队|接一下|"
    r"给我|搞起来|整起来|撒起来|扔起来|也算|就行|就够|走一波|走一个|多多益善)"
)
HEART_SECONDS = 600.0  # D2: at most one 小心心 card per 10 minutes
# 灯牌 / 加团 mentions; an ask is one to the room (「新来的家人点个灯牌」) or an unmistakable one
# (「再亮个灯牌」「灯牌点起来」). 「谢谢小雪亮灯牌」「欢迎小雪进团」「刚来就亮灯牌」
# 「小鱼亮灯牌入团」「欢迎小雪进团，灯牌亮起来」
# thank or describe; 「冲进团战」「参加团建」 are other words.
LAMP = re.compile(
    r"(?:亮|点亮?|卡|挂|戴|上|开|整)(?:个|一下|一个|一次|起|上)?(?:粉丝)?灯牌(?![的了])|"
    r"灯牌(?:亮起来|点起来|点一下|亮一下|亮一亮|走起|安排|挂起来|卡起来|卡上|亮上|点上|搞起来|"
    r"整起来)|把灯牌点亮|还不(?:亮|点)灯牌|"
    r"(?<![参增追])加(?:个|一下)?(?:粉丝)?团(?![队建购战了的])|加入(?:粉丝)?团(?![了的])|"
    r"入(?:个)?团(?![了的战])|进(?:个)?团(?![战队建购了的])|(?:还没|没)(?:入|进|加)(?:个)?团"
)
LAMP_STRONG = re.compile(
    r"(?:亮|点亮?|卡|挂|戴|上|开)(?:个|一下|一个|一次)(?:粉丝)?灯牌|"
    r"(?:再|快|赶紧|也|还不)(?:亮|点|卡|挂|加|入|进)(?![^，,。！!？?\s]{0,3}了)|"
    r"灯牌点起来(?![真好了])|灯牌(?:点一下|亮一下|亮一亮|走起|安排|挂起来|卡起来|卡上)|"
    r"把灯牌点亮|亮灯牌支持|加(?:个|一下)(?:粉丝)?团|加团吗|入个团|入团吧|进团吧|进团来|"
    r"点亮灯牌(?![了的])|加(?:入)?粉丝团(?![了的])"
)
# An ask to the room (「还没入团的家人一起来」「家人们，点个灯牌」), not to the member named.
ROOM_WIDE = re.compile(
    r"还没|没亮|没入|没加|新朋友|新来的|新进来|家人们|大家|全场|宝宝们|姐妹们|兄弟们|朋友们"
)
_CLAUSE_END = re.compile(r"[，,。！!？?～~；;\s「」“”]")
LAMP_SECONDS = 300.0  # A2: at most one 灯牌 / 加团 ask per 5 minutes
BIG_GIFT_SECONDS = 90.0  # a big gift this recent: thank first, no 小心心
VOTE_TALK = re.compile(r"拉票|集票|上票|投票|票数|冲票|帮我投|差.{0,4}票")
COLD_TRIGGERS = {"冷场", "陪伴带播"}
VIP_TAGS = {BOSS_TAG, "常送礼"}


def clause_of(text, match, *, lead=False):
    """The clause (between punctuation or spaces) a match sits in; with `lead`, a short clause
    just before it is included (「家人们，点个灯牌」)."""
    ends = [m.end() for m in _CLAUSE_END.finditer(text, 0, match.start())]
    start = ends[-1] if ends else 0
    if lead and len(ends) >= 1:
        before = ends[-2] if len(ends) >= 2 else 0
        if start - before <= 9:
            start = before
    end = _CLAUSE_END.search(text, match.end())
    return text[start : end.start() if end else len(text)]


def lamp_asks(say):
    """The 灯牌 / 加团 asks in `say`: to the room or unmistakable; not thanks or reports."""
    text = str(say or "")
    return [
        m
        for m in LAMP.finditer(text)
        if ROOM_WIDE.search(clause_of(text, m, lead=True)) or LAMP_STRONG.search(clause_of(text, m))
    ]


# 「小雨一直在给我刷小心心」「她正在刷小心心」: a report of what viewers do, not an ask.
HEART_REPORT = re.compile(r"一直|正在|在给|连着|刚刚?|已经")


def heart_asks(say):
    """The 小心心 asks in `say` (not thanks for, or a report of, the 小心心 gift)."""
    text = str(say or "")
    out = []
    for m in HEART_ASK.finditer(text):
        before = _CLAUSE_END.split(text[: m.start()])[-1]  # this clause, up to the ask
        if not HEART_REPORT.search(before):
            out.append(m)
    return out


def _age(card, now):
    try:
        at = datetime.fromisoformat(str(card.get("created_at")))
    except (TypeError, ValueError):
        return None
    return (now - at).total_seconds() if at.tzinfo else None


def _recent_with(history, now, test, seconds):
    for card in reversed(list(history or ())):
        age = _age(card, now)
        if age is None or age > seconds:
            continue
        if age >= 0 and test(str(card.get("say") or "")):
            return True
    return False


def heart_moment(*, trigger_type=None, pk=None, scene=None, host_text=""):
    """Why 小心心 fits now (PK / 集票 / 冷场), or None."""
    if (pk or {}).get("phase") in {"battle", "double"}:
        return "PK"
    if trigger_type in COLD_TRIGGERS or (scene or {}).get("mood") == "冷":
        return "冷场"
    if VOTE_TALK.search(str(host_text or "")):
        return "集票"
    return None


def big_gift_recent(events, now, seconds=BIG_GIFT_SECONDS):
    from .advice_money import TIER_RANK, gift_groups

    # groups are in arrival order, not by last_at: a long combo may end after a later one
    for group in gift_groups(events):
        at = group.get("last_at")
        if at is None or not 0 <= (now - at).total_seconds() <= seconds:
            continue
        if TIER_RANK.get(group.get("tier"), 0) >= TIER_RANK["big"]:
            return True
    return False


def named_vips(say, profiles):
    """Rows of 大哥 / 常送礼 viewers the line names (by nickname, ≥2 chars)."""
    text = str(say or "")
    return [
        r
        for r in (profiles or {}).values()
        if VIP_TAGS & set(r.get("tags") or ())
        and len(r.get("name") or "") >= 2
        and r["name"] in text
    ]


def _members_named(say, profiles):
    text = str(say or "")
    return [
        r
        for r in (profiles or {}).values()
        if (r.get("fanclub", 0) >= 1 or r.get("joined"))
        and len(r.get("name") or "") >= 2
        and r["name"] in text
    ]


def support_rules(*, moment, heart_recent, big_gift, lamp_recent):
    """What the card writer is told about 小心心 / 灯牌 right now (the checks enforce it)."""
    if big_gift:
        heart = "刚收到大礼物：先隆重感谢送礼的人，这会儿不提小心心"
    elif heart_recent:
        heart = "十分钟内已经提过小心心，这会儿不提"
    elif moment:
        heart = f"此刻是{moment}，可以喊一次零门槛的小心心，但不对大哥大姐、常送礼的人提"
    else:
        heart = "此刻不是PK、集票或冷场，不提小心心"
    lamp = (
        "五分钟内已经要过灯牌/加团，这会儿不提"
        if lamp_recent
        else (
            "可以邀请还没入团的新朋友亮灯牌；"
            "已经在粉丝团的人（identity里有粉丝团等级）不再叫TA亮灯牌、加团"
        )
    )
    return {"小心心": heart, "灯牌": lamp}


def context(*, events, now, history=(), trigger=None, pk=None, scene=None, host_text=""):
    """Per-card facts the rules below need (computed once per card round)."""
    trigger = trigger or {}
    moment = heart_moment(trigger_type=trigger.get("type"), pk=pk, scene=scene, host_text=host_text)
    heart_recent = _recent_with(history, now, lambda s: bool(heart_asks(s)), HEART_SECONDS)
    lamp_recent = _recent_with(history, now, lambda s: bool(lamp_asks(s)), LAMP_SECONDS)
    big = big_gift_recent(events, now)
    return {
        "moment": moment,
        "heart_recent": heart_recent,
        "lamp_recent": lamp_recent,
        "big_gift": big,
        "rules": support_rules(
            moment=moment, heart_recent=heart_recent, big_gift=big, lamp_recent=lamp_recent
        ),
    }


def check(candidate, *, ctx, profiles=None, target_row=None, host_gender=None):
    """Rejection code for rules, or None."""
    say = str(candidate.get("say") or "")
    if wrong_self_gender(say, host_gender):
        return "self_gender"
    vip_target = bool(VIP_TAGS & set((target_row or {}).get("tags") or ()))
    if heart_asks(say):
        if vip_target or named_vips(say, profiles):
            return "heart_to_vip"
        if ctx.get("big_gift"):
            return "heart_after_big_gift"
        if not ctx.get("moment"):
            return "heart_off_moment"
        if ctx.get("heart_recent"):
            return "heart_too_often"
    asks = lamp_asks(say)
    if asks:
        member = (target_row or {}).get("fanclub", 0) >= 1 or (target_row or {}).get("joined")
        for match in asks:
            clause = clause_of(say, match, lead=True)
            if ROOM_WIDE.search(clause):
                continue  # 「欢迎小雪进团！还没入团的家人一起来」 invites the room
            if member or _members_named(clause, profiles):
                return "lamp_member"
        if ctx.get("lamp_recent"):
            return "lamp_too_often"
    return None


REJECT_TEXT = {
    "self_gender": ("主播自称的性别不对（男主播不自称姐，女主播不自称哥，不确定就只说「我」）"),
    "heart_to_vip": "对大哥大姐、常送礼的人不提小心心：谢TA、夸TA、带TA进话题就好",
    "heart_after_big_gift": "刚收到大礼物，先隆重感谢送礼的人，不接着喊全场小心心",
    "heart_off_moment": "小心心只在PK破零/拉票、主播集票、冷场时用，此刻不提",
    "heart_too_often": "十分钟内已经提过小心心了，换个说法",
    "lamp_member": "TA已经在粉丝团了，不用再叫TA亮灯牌、加团",
    "lamp_too_often": "五分钟内已经要过灯牌/加团，换个说法",
}

# ---------------------------------------------------------------- A4 管理员（老粉）

VETERAN_FANCLUB = 10
VETERAN_GRADE = 15


def veteran(item):
    """D3: a platform room admin who is an old fan (粉丝团 ≥10 or 财富 ≥15) is a viewer."""
    from .live_wire import pay_grade_of

    club = item.get("fanclub_level")
    grade = pay_grade_of(item)
    return (type(club) is int and club >= VETERAN_FANCLUB) or (
        grade is not None and grade >= VETERAN_GRADE
    )
