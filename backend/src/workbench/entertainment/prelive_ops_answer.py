# ruff: noqa: E501  (Chinese patterns)
"""Prelive ops: does the streamer's answer actually answer the question? (no I/O)

an off-topic answer ("什么东西" / "那咋办呢" / "外面下雨了") must not be
written into a slot. The model judges relevance (``answer_relevant``); this module is the
program's own backstop, so a slot is only filled from words that can belong to it:

- a confused counter-question ("什么东西", "啥意思", "那咋办呢") answers nothing;
- slots with a closed kind of answer (times, length, PK stakes, mood, yes/no activities, goal,
  talents) need a word of that kind in the streamer's own answer;
- "还没定 / 不确定 / 到时再说" is an answer (the item is talked about, just not decided yet);
- free-text slots (names, topics, taboos) only need a real statement, not a question.

It also counts how often each item was asked, so one item is followed up at most once.
"""

from __future__ import annotations

import re

from .prelive_ops import CHAT_ITEM, NEGATIVE, PERFORM_WORD, SLOTS, chinese_digits, parse_minutes

# "Not decided yet" still answers the question (#9: 「还没定」算已回答).
UNDECIDED = re.compile(
    r"还没定|没定|未定|待定|不确定|说不准|不一定|看情况|看状态|到时(?:候)?(?:再)?(?:说|看)"
    r"|(?:以后|回头|晚点|之后)再说|再说吧|晚点(?:再)?(?:告诉|说|定)|没想好|还不知道|不知道呢|随缘|都行"
    r"|随便|跳过|商量(?:好|一下)?(?:再|了再)?(?:说|定)|等.{0,4}回(?:我|复|消息)|等通知|还在商量|还在谈|还没商量|没商量"
)
# A counter-question or "I don't follow": it answers nothing, wherever it appears ("没听懂" is
# never a "no") ...
CONFUSED = re.compile(
    r"什么东西|啥东西|什么玩意|啥玩意|什么意思|啥意思|什么鬼|没听懂|听不懂|看不懂|你说啥|说啥呢|你是谁"
    r"|你在说什么|问这个干|再说一遍|再问一遍|没明白你|不明白你|不懂你|你猜|猜猜|关你啥事"
    r"|你说呢|不知道说啥|不知道说什么|不知道你在说"
    # "不懂 / 不懂你说的" asks back; "不懂怎么涨粉" is a worry
    r"|^我?(?:还是)?(?:没懂|不懂|不明白|没明白)(?:你|啥|什么|这|[啊呀吗呢？?。!！～~]|$)"
    r"|^(?:啊|额|呃|哈+|呵呵|？+|\?+)[？?！!。～~]*$|^(?:嗯|哦|啊)[？?]+$"
)
# ... while these only make a counter-question of a short or question-shaped answer ("那咋办呢"),
# not of a real statement ("最近掉粉不知道怎么办", "想聊聊为什么冬天大家不爱出门").
CONFUSED_SHORT = re.compile(r"咋办|怎么办|咋整|咋弄|干嘛|干啥|为啥|为什么|然后呢|所以呢|不告诉你")
# "不告诉你 / 不想说" declines a personal question: that is the answer (the option says so).
DECLINE = re.compile(r"不告诉你|不想说|不方便说|算了吧|保密")
DECLINE_SLOTS = frozenset({"worries", "taboos", "key_users"})
# Small talk about something else (weather, food, errands): it may sit next to a real answer
# ("外面下雨了，心情还行"), but alone it answers no question, however the model files it.
SMALL_TALK = re.compile(
    r"天气|下雨|下雪|刮风|温度|降温|升温|\d+\s*度|冷[啊死了呀]|好冷|太冷|有点冷|好热|太热|热死|热[啊了呀]|晒|吃饭|吃了|饿|火锅|外卖"
    r"|快递|堵车|地铁|上班路上|洗澡|追剧|看电影"
)
# Words that make small talk a taboo after all ("别聊天气").
TABOO_CUE = re.compile(r"别聊|不聊|不想聊|别提|不要提|避开|不要聊")
# "人多吗 / 粉丝是什么" asks back (not "好着呢")
ASKS_BACK = re.compile(
    r"^[^，,。！!]{0,12}[吗么?？]+[。！!～~]*$|^.{0,2}(?:什么|啥)[。？?！!～~]*$"
    r"|(?:是|干|叫|为)(?:什么|啥)[。？?！!～~]*$"
)
QUESTION_ONLY = re.compile(r"^[^，,。！!]{0,12}[吗呢嘛么?？]+[。！!～~]*$")
# A short plain yes: "嗯 / 对的 / 好呀 / 有 / 要打" — never "好冷啊", "嗯？", "可以吗".
AFFIRM_START = re.compile(
    r"^(?:对|对的|对呀|对啊|是的|是啊|是|嗯+|好|好的|好呀|好吧|行|可以|没错|ok|OK|有(?:的|呀|啊)?|要|要打|会|会来)"
    r"[。！!～~]*$"
)
# "对 / 嗯 / 跟上次一样 / 老时间": confirms what the assistant proposed for the asked item.
AFFIRM = re.compile(
    r"^(?:对|对的|对呀|对啊|是|是的|是啊|嗯|嗯嗯|好|好的|行|可以|没错|没问题|ok|OK|还是)"
    r"|(?:跟|和|照|同)(?:上次|上一场|昨天|平时|以前|之前|往常)|一样|照旧|照常|老样子|老规矩|老时间"
    r"|还是那|平时那",
)

# "跟昨天一样 / 老时间": the same as last time is an answer for any item with a usual value.
SAME_AS_BEFORE = re.compile(
    r"(?:跟|和|照|同)(?:上次|上一场|昨天|平时|以前|之前|往常)|一样|照旧|照常|老样子|老规矩|老时间"
)

TIME_WORD = (
    r"\d{1,2}\s*[点:：时]|\d{1,2}[.．]\d{2}|[零一二两三四五六七八九十]{1,3}\s*点|开场|开播|一开始|刚开"
    r"|中段|中间|中途|前半|后半|上半场|下半场|第[一二两三四五\d]个?(?:小时|钟头)|快下播|下播前|收尾|结尾"
    r"|最后|马上|现在就|现在开|立刻|待会|一会|稍后|晚点|半小时|小时后|分钟后|整点|凌晨|半夜|零点|午夜"
    r"|随时|有空|人多的时候|人多了|(?:吃完饭|睡前|下班)(?:就|再|了就)?(?:播|开)|晚饭后|饭后|老时间|照常|等会|等一会|一会儿"
    r"|^现在[。！!～~]*$"
)
# No bare 好: "好冷啊" is the weather, "挺好 / 心情好 / 美滋滋" is a mood.
MOOD_WORD = (
    r"(?:很|挺|蛮|超|特别|还|贼|巨|都)好|好(?:着|得很|极了)|^好[的呀啊！!～~。]*$|不错|还行|还可以|可以|一般"
    r"|凑合|棒|爽|嗨|开心|高兴|兴奋|激动|期待|精神|有劲|状态|心情|美滋滋|舒服|轻松|元气|开森|带劲"
    r"|累|困|乏|烦|差|糟|丧|emo|难受|不舒服|低落|焦虑|紧张|压力|郁闷|生气|伤心|难过|疲|ok|OK|满血"
    r"|感冒|发烧|没睡|睡醒|嗓子|头疼|头痛"
)
BODY_WORD = MOOD_WORD + r"|喉咙|身体|咳|鼻|胃|腰|生理期|姨妈"
# Doing something as a forfeit ("输了唱歌") goes through 输/赢/罚: a bare 吃/唱 is not a stake.
STAKE_WORD = (
    r"惩罚|罚|福利|福袋|红包|奖|赢|输|礼物|彩头|赌|真心话|大冒险|俯卧撑|深蹲|蛙跳|^(?:没|不|无|都没)|没有(?:惩罚|福利)|不搞|不要"
    r"|喝.{0,3}(?:醋|酒|饮料|一杯)(?![^，,。]*(?:先|去))|吃.{0,2}(?:柠檬|芥末|辣|苦瓜)|学.{0,2}叫|涂|画脸"
    # a short forfeit on its own ("唱首歌", "就跳个舞", "做二十个俯卧撑"), not "吃个饭" / "喝口水"
    r"|^(?:就|那就)?(?:(?:唱|跳|表演)(?![了完过])|学.{0,2}叫|做.{0,4}(?:俯卧撑|深蹲|蛙跳|鬼脸))"
    r"(?![^，,。]*(?:先|去|了|呢|作业|学习))[^，,。我饿]{0,5}[。！!～~]*$"
    r"|^有[的啊呀呢～~。！!]*$|^都有"
)
ACTIVITY_WORD = (
    r"PK|pk|Pk|对战|对决|开打|打[一两三几]场|打PK|约了|约好|碰一碰|连(?:个|一下)?麦|连线|嘉宾|朋友|主播"
    r"|^(?:有(?!点|些|一点)|没|不|无|都)"
)
GIVEAWAY_WORD = r"福袋|福利|抽奖|红包|礼物|发|送|^(?:有(?!点|些|一点)|没|不|无)"
GOAL_WORD = (
    r"唠|聊|放松|陪|粉|关注|打赏|礼物|收入|赚|钱|音浪|榜|人气|热度|热门|在线|观众|冲|涨|数据|开心|流量"
    r"|稳|练|试|新人|曝光|互动|破|第一|上分|升级|小时榜|万"
)
TALENT_WORD = (
    r"游戏|王者|吃鸡|和平精英|原神|蛋仔|麻将|打牌|带货|打[王游]|故事|读|画|做饭|吃播|健身|化妆|穿搭|户外|旅行|分享|教|手工"
    r"|弹|拉|吹|节目|才艺|内容|新|《"
)
EVIDENCE = {
    "start_time": re.compile(TIME_WORD),
    "end_time": re.compile(TIME_WORD + r"|播完|通宵"),
    "pk_time": re.compile(TIME_WORD),
    "guest_time": re.compile(TIME_WORD),
    "giveaway_time": re.compile(TIME_WORD),
    "duration_minutes": re.compile(
        r"小时|钟头|分钟|个钟|到.{0,4}点|播到|通宵|整晚|一晚上|播完|多久|不限|看人气|看状态|^\d+(?:\.\d+)?$"
    ),
    "mood": re.compile(MOOD_WORD, re.I),
    "body": re.compile(BODY_WORD, re.I),
    "pk_stakes": re.compile(STAKE_WORD),
    "pk": re.compile(ACTIVITY_WORD),
    "guests": re.compile(ACTIVITY_WORD),
    "giveaway": re.compile(GIVEAWAY_WORD),
    "goal": re.compile(GOAL_WORD),
}
# Names and topics are free text, so small talk is the one thing they are checked for:
# "外面下雨了" is neither a taboo nor a 大哥 to welcome; "减肥 / 我爸妈的事" is a taboo.
NAME_OR_TOPIC = frozenset(
    {"taboos", "key_users", "pk_opponent", "guest_who", "pk_backers", "activity_confirm"}
)


# Slots whose answers have a recognisable kind (a time, a length, a mood...): a matching answer
# can be taken for the asked slot even when the model recorded nothing this turn.
TYPED_SLOTS = frozenset({*EVIDENCE, "talents"})
# Slots whose value is the model's own short category ("有PK", "冲打赏", "还行"), not the
# streamer's words: a value of the right kind is enough, no word overlap with the answer needed.
CATEGORY_SLOTS = frozenset(
    {"pk", "guests", "giveaway", "goal", "mood", "body", "talents", "activity_confirm"}
)


def _bare(text):
    return re.sub(r"[\s，,。.！!？?～~、…：:；;“”\"'（）()]", "", str(text or ""))


def confirms(text):
    """A short plain yes ("嗯 / 对的 / 好呀")."""
    return bool(AFFIRM_START.match(str(text or "").strip()))


def confused(text):
    text = str(text or "").strip()
    if CONFUSED.search(text):
        return True
    short = len(_bare(text)) <= 8 or bool(re.search(r"[？?呢吗嘛]\s*[。！!～~]*$", text))
    return short and bool(CONFUSED_SHORT.search(text))


def undecided(text):
    return bool(UNDECIDED.search(str(text or "")))


def _has_kind(slot, text):
    pattern = EVIDENCE.get(slot)
    if slot == "talents":
        return bool(
            PERFORM_WORD.search(text) or CHAT_ITEM.search(text) or re.search(TALENT_WORD, text)
        )
    found = bool(pattern and pattern.search(text))
    if slot == "duration_minutes":
        found = found or parse_minutes(text) is not None
    return found


# Items where anything said can be the answer, small talk included ("最近降温感冒了").
FREE_TALK = frozenset({"worries", "topics", "highlights", "new_content"})


def relevant(slot, text):
    """Can these words of the streamer's be (part of) an answer for this slot?"""
    text = str(text or "").strip()
    if not text or slot not in SLOTS:
        return False
    if CONFUSED.search(text):
        # "没听懂 / 不懂你说的" is never a "no"; "什么东西？十点吧" still gives a time
        rest = re.sub(r"^[\s，,。？?！!～~]*[没不无有都]*", "", CONFUSED.sub("", text))
        return bool(rest) and slot in TYPED_SLOTS and _has_kind(slot, rest)
    if slot in DECLINE_SLOTS and DECLINE.search(text):
        return True
    has_kind = _has_kind(slot, text) or (slot in TYPED_SLOTS and bool(SAME_AS_BEFORE.search(text)))
    if confused(text) and not _has_kind(slot, re.sub(r"^[没不无有都]+", "", text)):
        return False  # "不懂你说的" is not a "no"; "不懂怎么涨粉" is a worry
    core = re.sub(r"^[没不无有都]+", "", text)
    if undecided(text):
        return True  # "还没想好唱什么" answers: not decided yet
    first = re.split(r"[，,。！!；;]", text)[0]
    if (
        NEGATIVE.match(first)
        and len(_bare(first)) <= 4
        and not SMALL_TALK.search(first)
        and slot in TYPED_SLOTS | NAME_OR_TOPIC
    ):
        return True  # "不打，太冷了": a plain "no", then small talk
    if (
        SMALL_TALK.search(text)
        and not _has_kind(slot, core)
        and slot not in FREE_TALK
        and not TABOO_CUE.search(text)
    ):
        return False  # "没吃饭呢饿死了" is small talk, not a "no"
    if NEGATIVE.search(text):
        return True
    if (
        slot in TYPED_SLOTS
        and ASKS_BACK.match(text)
        and not re.search(r"\d|[一二两三四五六七八九十]\s*点", text)
    ):
        return False  # "人多吗" / "粉丝是什么" asks back, it does not answer
    if slot in TYPED_SLOTS:
        return has_kind
    if slot in NAME_OR_TOPIC and SMALL_TALK.search(text) and not TABOO_CUE.search(text):
        return False
    return not QUESTION_ONLY.match(text)  # free text: names, topics, taboos, worries


STOP_CHARS = set("的了吗呢啊吧呀哦嗯是有在和跟就都也还个一这那我你他她们")


def _tokens(text):
    """Comparable pieces: '10点' stays one piece (so it never matches '10度'), CJK chars singly."""
    text = chinese_digits(str(text or "")).replace("：", ":")
    pieces = re.findall(r"\d+(?:[点:时分]\d*)?|[A-Za-z]+|[\u4e00-\u9fff]", text)
    return {p.lower() for p in pieces if p not in STOP_CHARS}


def overlaps(value, text):
    return bool(_tokens(value) & _tokens(text))


def supported(slot, value, answer):
    """The model's value for a slot is backed by these words of the streamer's."""
    answer = str(answer or "").strip()
    if not answer:
        return False
    if slot in DECLINE_SLOTS and DECLINE.search(answer):
        return True  # "不告诉你" declines the personal question: that is the answer
    if AFFIRM_START.match(answer) and relevant(slot, value):
        return True  # "嗯 / 对的" to a yes/no question confirms the model's reading
    if confused(answer):
        return False
    if relevant(slot, answer):
        return True
    if not relevant(slot, value):
        return False  # "外面下雨了" is never a PK stake, whatever the model says
    if ASKS_BACK.match(answer) and not undecided(answer):
        return False  # "可以问点别的吗" asks back, whatever the model filed
    if SMALL_TALK.search(answer):
        return False  # small talk alone backs no value: "外面下雨了" is not mood=还行
    return slot in CATEGORY_SLOTS or overlaps(value, answer) or bool(AFFIRM.search(answer))


def grounded(slot, value, answer, asked, said=()):
    """Keep a model slot update only when the streamer's words can back it.

    The program never overrules a reading the streamer's words support; it only drops values
    nothing they said supports. The slot just asked is checked against the latest answer (a
    "对 / 跟上次一样" confirms what the assistant proposed). A slot filled in passing ("10点和小雨
    PK" also gives the time and the opponent) needs the latest answer or an earlier one to say
    it: a category word for 有PK / 冲打赏, the value's own words ("10点", "小雨") otherwise.
    """
    if slot == asked:
        return supported(slot, value, answer)
    if not relevant(slot, value):
        return False
    for text in [answer, *said]:
        if not text or confused(text):
            continue
        if relevant(slot, text) if slot in CATEGORY_SLOTS else overlaps(value, text):
            return True
    return False


def ask_counts(messages):
    """How many times each item has been asked so far (assistant turns' asking_slot)."""
    counts = {}
    for message in messages or []:
        slot = message.get("asking_slot") if message.get("role") == "assistant" else None
        if slot in SLOTS:
            counts[slot] = counts.get(slot, 0) + 1
    return counts


MAX_ASKS = 2  # the question, plus at most one follow-up (同一问题最多追问一次)


def given_up(messages, slots):
    """Items asked twice that are still empty: not asked again, the plan marks them 没聊到."""
    return {
        slot
        for slot, count in ask_counts(messages).items()
        if count >= MAX_ASKS and not slots.get(slot)
    }


QUESTION_SENTENCE = re.compile(r"[^。！!？?～~\n]*[？?]")
# A question sentence that really asks for something; "累了吧？" is empathy, not a question.
ASKING = re.compile(r"几|多久|多长|什么|啥|哪|谁|吗|有没有|是不是|要不要|呢[？?]$")


# What each follow-up question is about: one question that names two of them asks two things.
CUES = {
    "pk_opponent": r"对手|跟谁|和谁|是谁",
    "pk_time": r"几点|什么时候|啥时候|时间",
    "pk_stakes": r"惩罚|福利|彩头",
    "pk_backers": r"大哥|助阵",
    "guest_who": r"是谁|哪位|谁来",
    "guest_time": r"几点|什么时候|啥时候|时间",
    "start_time": r"几点开播|什么时候开播|几点播",
    "duration_minutes": r"播多久|多长时间|几个小时|几点下播",
    "key_users": r"接待|大哥|核心粉",
    "taboos": r"不想聊|避开|别聊|禁聊",
    "mood": r"心情|状态怎么样|状态如何",
    "body": r"身体|嗓子",
    "goal": r"冲什么|目标|想达成|最想冲",
    "giveaway": r"福袋|发福利",
}
GROUPS = (
    ("pk_opponent", "pk_time", "pk_stakes", "pk_backers"),
    ("guest_who", "guest_time"),
    ("start_time", "duration_minutes"),
    ("key_users", "taboos"),
    ("mood", "body"),
    ("goal", "giveaway"),
)


def _asks(reply):
    """The reply's real question sentences, each with where it starts."""
    text = str(reply or "")
    return [
        (m.start(), m.group(0))
        for m in QUESTION_SENTENCE.finditer(text)
        if ASKING.search(m.group(0)) and len(_bare(m.group(0))) > 2
    ]


def several_questions(reply, asking=None):
    """A reply that asks two things at once: "对手是谁？几点开打？", "对手是谁，几点开打？", or
    "对手是谁？有大哥来吗"."""
    asks = _asks(reply)
    if len(asks) >= 2:
        return True
    if not asks or asking is None:
        return False
    rest = str(reply)[asks[0][0] :]  # the question and anything after it
    group = next((g for g in GROUPS if asking in g), ())
    others = [s for s in group if s != asking and re.search(CUES[s], rest)]
    if asking in {"pk_opponent", "guest_who"}:
        # "对手是谁" also matches 是谁: only a different kind of cue counts
        others = [s for s in others if s not in {"pk_opponent", "guest_who"}]
    return bool(others)


def lead_in(reply):
    """The empathy part before the reply's first real question ("累了吧？抱抱～", "有PK呀！")."""
    text = str(reply or "")
    asks = _asks(text)
    head = text[: asks[0][0]] if asks else text
    # drop a trailing clause that was the start of the question itself
    parts = re.split(r"(?<=[。！!～~？?])", head)
    kept = "".join(p for p in parts if re.search(r"[。！!～~？?]$", p))
    return kept.strip()
