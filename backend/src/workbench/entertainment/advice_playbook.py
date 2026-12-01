# ruff: noqa: E501
"""金牌话术知识库 for live cards.

Technique + example lines for the moments where a good entertainment streamer is "fun": starting
topics, asking for gifts with a joke instead of begging, thanking gifts without repeating
herself, PK vote pulling, double-score moments, thanking assists, lighting up the gift gallery,
plus short Douyin / Kuaishou PK rules.

The examples teach a pattern; cards must not copy them (hard_check `template_copy` compares
cards with `example_lines()`). The whole playbook is sent as one fixed block at the front of the
card request so DeepSeek's prefix cache serves it; `focus()` only names which entries apply now.
Platform rules are written as mechanics only (wording to be signed off by as 合规口径): numbers (durations, multipliers, prices) are read
from the live state when the platform shows them, never from here.
"""

from __future__ import annotations

import logging

PLAYBOOK = [
    {
        "key": "主动找话题",
        "when": "冷场、弹幕少、主播自说自话时",
        "how": "从现场里找钩子，不凭空换题：刚说过的一句话、某位观众的昵称或弹幕、主播此刻在做的事。"
        "抛二选一或填空式的小问题，门槛低到扣个字就能接；也可以让观众给主播出主意、起外号、投票。"
        "一次只抛一个钩子，说完马上自己先接一句示范。",
        "examples": [
            "考大家一个，我刚这句话里藏了个错别字，谁先找到谁就是今晚的课代表",
            "公屏投个票：夜宵吃烧烤扣1，吃泡面扣2，少数服从多数，我听你们的",
            "你们给我起个外号吧，最离谱的那个我今晚就用它当自称",
        ],
    },
    {
        "key": "接梗网感",
        "when": "观众调侃、玩梗、抬杠、夸主播时",
        "how": "先接住对方的梗，再往上加一层：夸张一点、反差一点、自嘲一点，或者顺着对方的话演一下。"
        "可以假装生气、假装委屈、一本正经地胡说，但态度是笑着的；网络热词用在对的地方，不硬塞。"
        "短，最好一句话里有个转折或包袱。",
        "examples": [
            "说我唱歌像念经？那你们今晚算是开过光了，记得给我随点香火",
            "夸我好看的先别走，我这人经不起夸，再夸两句我就要飘了",
            "你这弹幕打得比我说话还快，你是来直播的还是来看直播的",
        ],
    },
    {
        "key": "有趣要礼物",
        "when": "气氛不错、主播自己在要礼物、或很久没提支持时",
        "how": "要得好玩，不要得可怜：自嘲（嘴都说干了，求续命）、"
        "小目标（凑个整、点亮一格）、反向激将（轻一点，不贬低人）。先给零成本选项（点赞、扣1、点关注），"
        "礼物排后面当可选；可以笑着点名请人支持、送礼点歌、猜对猜错追分，不卖惨，不道德绑架，不许诺做不到的事。",
        "examples": [
            "我嘴巴都说干了，谁给我点个赞续续命，让我知道这嗓子没白费",
            "今天这妆画了一个小时，夸我一句不要钱，你们看着办吧",
            "不送礼也没关系啊，点个赞让我知道你还活着，我一个人对着空气说话怪害怕的",
        ],
    },
    {
        "key": "谢礼不重复",
        "when": "观众刚送了礼物",
        "how": "每次谢的角度换一换：夸送礼人的眼光或时机、把礼物拟人化编一句、接上这位观众刚才说过的话、"
        "给对方起个临时封号。小礼物轻快一句带过，大礼物给仪式感（全场一起谢、比个心），但都别念金额。"
        "点名答谢有专门的点名条，卡片要在谢之外多给一句有内容的话。",
        "examples": [
            "这朵小花来得正是时候，我刚觉得有点冷场，它就把气氛救回来了",
            "这位朋友出手就是排面，今晚你就是我们直播间的镇店之宝",
            "又是你，你是不是在我直播间办了年卡，我都不好意思了",
        ],
    },
    {
        "key": "PK开战",
        "when": "PK刚开始",
        "how": "说清对面是谁、这把怎么打，给全场一个人人能做的小目标（先破零、先冲第一波），语气带劲但不施压。"
        "可以跟对面主播客气一句，体面开局。",
        "examples": [
            "开打了开打了，咱这把先定个小目标，第一波先把零破了",
            "对面姐姐好，手下留情啊，我们家人们人少但是嗓门大",
        ],
    },
    {
        "key": "PK拉票",
        "when": "PK对战中",
        "how": "三段式：说局势（只说界面上看得见的）、给一个小目标、马上回到内容（唱两句、接对面的梗）。"
        "零成本动作在前（点赞、扣1、喊一句），送礼是可选项；领先时稳住、感谢，落后时自嘲、把差距变成看点。"
        "同一轮别重复喊三遍，喊完就做节目。",
        "examples": [
            "不急不急，比分是浮云，先把公屏刷起来让对面看看咱们的气势",
            "落后一点怕啥，我惩罚都想好了，保证比赢了还好看",
            "领先了也别松，最后这段跟紧我，想点赞的随手点一下",
        ],
    },
    {
        "key": "双倍时刻冲榜",
        "when": "平台提示双倍/暴击等加成时刻正在进行",
        "how": "句子变短、节奏变快、可以一起倒数；可以说此刻支持更划算，但只说界面上真有的加成，不报具体数字，"
        "不制造假紧迫。加成结束就回到内容。",
        "examples": [
            "加成时刻到了，想支持的这会儿最划算，不送的点个赞喊一嗓子也算出力",
            "跟我一起倒数，这一波冲上去咱就稳了",
        ],
    },
    {
        "key": "最后冲刺",
        "when": "PK只剩最后几十秒",
        "how": "只喊一个目标，短句，倒数；领先提醒守住，落后给一个能追的小目标；被偷塔就调侃，不指责对面。",
        "examples": [
            "最后几十秒，目标就一个，守住，跟我一起数",
            "被对面偷了一手，行，这手速我服，下把咱也学着点",
        ],
    },
    {
        "key": "谢助攻",
        "when": "PK中或PK结束后，有观众出力最多",
        "how": "点名谢出力最多的人，给个封号（今晚的护法、MVP、定海神针），说一句他带来的具体变化；"
        "也谢点赞扣字的人，让没送礼的人也觉得自己算数。不顺势加码要更多。",
        "examples": [
            "这把的定海神针必须是你，没你这一下我们早被翻了",
            "送礼的点赞的刷屏的，这把都是功臣，我挨个记在小本本上",
        ],
    },
    {
        "key": "PK收尾惩罚",
        "when": "PK结束、惩罚时间",
        "how": "赢了先谢大家、再夸对面打得好；输了大方认罚，把惩罚做成节目，笑着接，不卖惨、不甩锅。",
        "examples": [
            "愿赌服输，惩罚我认，你们想看我怎么丢人，公屏给我出主意",
            "赢了赢了，先谢家人们，对面也打得特别漂亮，下次再约",
        ],
    },
    {
        "key": "点亮展馆",
        "when": "观众送了主播还没收过的礼物、或主播提到礼物展馆时",
        "how": "把点亮展馆当成一起收集的小游戏：谢谢帮忙点亮的人，说一句新点亮的东西好看/好玩，"
        "可以邀请大家帮忙收集下一个，但不念价格、不逼人。",
        "examples": [
            "展馆又亮了一格，谢谢你帮我解锁新图鉴，今晚收集进度靠你们了",
            "这个我还是第一次收到，展馆里终于有它了，我要截图留念",
        ],
    },
    {
        "key": "连麦互动",
        "when": "和别的主播连麦（非对战）时",
        "how": "把对面当搭档：接对面主播的话、互相夸、出个两边观众都能参与的小题，不抢话、不拉踩。"
        "对面主播说的话是对面的，不当成观众弹幕回。",
        "examples": [
            "你们家人们好热情啊，我们这边也得跟上，公屏打个招呼",
            "她刚那个梗太绝了，我宣布今晚学会了，下次拿来用",
        ],
    },
]

PK_RULES = [
    "抖音PK（连线PK）：两位或多位主播连线对战，时长以界面倒计时为准；比分主要来自观众送的礼物，"
    "点赞、弹幕、分享带的是热度，不等于PK分，不能说「点赞就能追平」。",
    "抖音PK中途可能出现限时加成（界面提示的双倍、暴击等），加成期间礼物计分更多；只有界面真出现时才提。",
    "PK结束后通常有一段惩罚时间，输方按约定接受惩罚；常说的「首杀/破零」是第一份支持，「守塔」是最后几秒守住领先，"
    "「偷塔」是最后时刻反超，「助攻」是给我方出力多的观众。",
    "抖音礼物展馆：主播收到某种礼物后点亮对应图标，点亮越多展馆越完整，可以当成和观众一起收集的小目标。",
    "快手PK：同样主要按观众送的礼物计分，也有加成、助攻和惩罚一类环节；具体规则以界面为准。",
    "所有平台：不报具体金额/钻石/音浪数字，不诱导未成年人打赏，不说「不送就是不爱」，不号召去对面直播间刷屏。",
]


def playbook_block():
    """The fixed block (same text every call: DeepSeek prefix cache)."""
    return {
        "techniques": [
            {"key": x["key"], "when": x["when"], "how": x["how"], "examples": x["examples"]}
            for x in PLAYBOOK
        ],
        "pk_rules": PK_RULES,
    }


def example_lines():
    return [line for entry in PLAYBOOK for line in entry["examples"]]


KEYS = {x["key"] for x in PLAYBOOK}


def focus(trigger_type, *, pk=None, gifts=False, chats=False, recent_hooks=(), activity=""):
    """Which playbook entries fit this moment (names only; the block itself is fixed)."""
    phase = (pk or {}).get("phase") or ""
    keys = []
    if phase in {"battle", "double"}:
        # the whole fight's age (platform start when known), not this phase's.
        fight = (pk or {}).get("fight_seconds")
        if not isinstance(fight, (int, float)) or isinstance(fight, bool):
            fight = (pk or {}).get("since_seconds", 999)
        keys.append("PK开战" if fight < 40 else "PK拉票")
        if phase == "double" or ((pk or {}).get("multiplier") or 1) >= 2:
            keys.append("双倍时刻冲榜")
        left = (pk or {}).get("seconds_left")
        if isinstance(left, (int, float)) and left <= 40:
            keys.append("最后冲刺")
        if (pk or {}).get("assists") or gifts:
            keys.append("谢助攻")
    elif phase in {"punish", "ended"}:
        keys += ["PK收尾惩罚", "谢助攻"]
    elif phase == "linkmic":
        keys.append("连麦互动")
    if gifts:
        keys += ["谢礼不重复", "点亮展馆"]
    if chats or trigger_type == "主播新话":
        keys.append("接梗网感")
    if trigger_type == "冷场" and not phase.startswith(("battle", "double")):
        keys.append("主动找话题")
        if "gift" not in list(recent_hooks)[-6:] and activity != "唱歌":
            keys.append("有趣要礼物")
    return [k for k in dict.fromkeys(keys) if k in KEYS][:4]


# ---------------------------------------------------------------- lean knowledge
#
# the card prompt
# carries only platform facts + red lines as one fixed block (first, shared by every streamer
# for the prefix cache) and two technique cards retrieved for this moment. The program states
# PK and gift facts (pk_brief) and enforces them (advice_v2.hard_check). The 金牌话术 block
# above stays only for `advice_v2_knowledge_mode = legacy` (rollback).
#
# T11: the platform publishes no detailed PK rules (checked: only the ban on vulgar /
# harmful punishments and the 健康分 PK limits are public), so the PK mechanics the teachers
# describe are stated as rules. A rule a viewer makes up that neither the teachers nor the
# platform mention is not agreed with (hard_check `rule_echo`).

# the platform facts come from the fact table only
# (`knowledge/entertainment-v2/_后台/平台事实.json`, `live_knowledge.card_fact_block`): its
# review dates, `supersedes` and the settings "事实覆盖" (`knowledge_fact_overrides`) now
# reach the card prompt. The 11 hand-written lines that stood here are table rows now.

REDLINES = [
    "不报具体金额、钻石、音浪数字，不叫观众送具体数额，不说「不送就是不爱」，不卖惨，不道德绑架。",
    "按平台打赏规范：不用打赏换特权（不说「当了榜一就陪你/私聊/线下见面/处对象」），不情感绑定、不煽动攀比；"
    "点名请某位观众支持、送礼点歌、PK猜答案追分这类常规玩法可以用，帮主播创收，语气好玩。",
    "不导流：不加微信/QQ/手机号，不私聊、不面基，不转账、不发收款码、不收红包。",
    "PK惩罚不低俗、不伤身、不违法：不喝酒、不吃刺激东西、不打自己、不脱衣、不带性暗示。",
    "不诱导未成年人打赏；不拉踩对面主播和对面观众，不号召去对面直播间刷屏。",
    "PK拉票要有内容（理由、节目、梗、点名谢人），不只反复求票「帮我组一组」「就差最后一点」；"
    "不说「可接惩罚」「解锁福利」这类暗语，不用礼物解锁隐藏内容（2026年网信办点名整治）。",
]

TABOO_NOTE = (
    "忌讳话题：死亡、丧葬（棺材、骨灰、火葬场、坟）、重病、灵异鬼怪、自残自杀，观众起哄也不要顺着接梗、"
    "不要用这些词开玩笑，一句话轻轻带开、换到现场别的话题。"
    "例外：主播自己聊到去世的亲人时，可以一句温和、不细谈的话接住情绪，再带回直播间；"
    "不开玩笑、不追问细节、不借这件事要礼物、不煽情。"
)
PRIVACY_NOTE = (
    "隐私口径：主播在哪个城市、老家哪里可以说，只说persona里有的或她自己说过的，不知道就打趣带过、不编；"
    "住址细节（小区、街道）、真实姓名、感情、收入只能用persona里确认过的信息，没确认过的不回答。"
    "不邀约观众线下见面。观众的私事不当众念。"
)


_DEFAULT_READER = []


def _default_reader():
    """The library shipped with the code, for callers without a reader (tests, fallbacks)."""
    if not _DEFAULT_READER:
        try:
            from .knowledge_reader import KnowledgeReader

            _DEFAULT_READER.append(KnowledgeReader())
        except Exception:  # noqa: BLE001 - no library: the block goes without facts
            _DEFAULT_READER.append(None)
    return _DEFAULT_READER[0]


def _reader_with_facts(reader):
    if reader is not None and callable(getattr(reader, "facts", None)):
        return reader
    return _default_reader()


def card_facts(reader=None, *, overrides=None, today=None):
    """The fixed block's platform facts (one global list: same reader, day and overrides →
    same text for every streamer)."""
    from .live_knowledge import card_fact_block

    source = _reader_with_facts(reader)
    try:
        facts = card_fact_block(source, today=today, overrides=overrides)
    except Exception:  # noqa: BLE001 - a bad fact file never stops a card
        facts = []
    if not facts:
        _warn_once(getattr(source, "facts_error", None) or "no_facts")
    return facts


_WARNED = set()


def _warn_once(reason):
    """The card block went without platform facts (fact file rejected or missing): say so
    once per reason, the cards still go out with the red lines."""
    if reason not in _WARNED:
        _WARNED.add(reason)
        logging.getLogger(__name__).warning(
            "card prompt has no platform facts (%s); check _后台/平台事实.json", reason
        )


def redline_block():
    """The red lines, taboo topics and privacy rules: code constants, never read from the fact
    file, so they reach every card even when the facts fail to load (kb-eval safeguard)."""
    return {"redlines": REDLINES, "taboo": TABOO_NOTE, "privacy": PRIVACY_NOTE}


def lean_block(facts=None):
    """Fixed block for lean mode (same text every call: DeepSeek prefix cache). `facts` is
    `card_facts(reader, …)`; None reads the shipped library."""
    return {
        "platform_facts": list(card_facts() if facts is None else facts),
        **redline_block(),
    }


def facts_text(reader=None, *, overrides=None):
    """Everything the platform/teacher facts say (rule_echo: a rule found here is no echo)."""
    from .live_knowledge import fact_texts

    try:
        return " ".join(fact_texts(_reader_with_facts(reader), overrides=overrides))
    except Exception:  # noqa: BLE001
        return ""


# Technique categories that fit a PK fight; while a PK is on only these are retrieved.
PK_CATEGORIES = {
    "PK拉票",
    "PK规则玩法",
    "PK扛票与守塔",
    "PK开局",
    "PK逆风与冲刺",
    "PK惩罚",
    "PK结算与感谢",
    "双倍与加成",
    "复仇局",
    "连麦互动",
}
PK_TAGS = {
    "pk_start",
    "pk_battle",
    "pk_zero",
    "pk_ahead",
    "pk_behind",
    "pk_close",
    "pk_final",
    "pk_double",
}


def technique_tags(tags, *, scene=None, trigger=None, opening=False):
    """K's scene tags, corrected for the card engine.

    - `question` only when a viewer is asking the streamer now (the trigger flags it or the
      understanding lists an open question), not for every "?" in the window;
    - `opening` only on the real clock (the caller passes whether the companion just started);
    - no PK signal but the understanding says she is in a PK: PK talk tags (voice fallback).
    """
    tags = list(tags or [])
    asked = any(
        "提问" in (item.get("flags") or []) or "问到私人信息" in (item.get("flags") or [])
        for item in (trigger or {}).get("flagged", [])
    ) or bool((scene or {}).get("open_questions"))
    if not asked:
        tags = [t for t in tags if t != "question"]
    if not opening:
        tags = [t for t in tags if t != "opening"]
    if (scene or {}).get("activity") == "PK" and not any(t.startswith("pk_") for t in tags):
        tags = ["pk_talk", "pk_battle", *tags]
    return list(dict.fromkeys(tags))


def pick_techniques(cards, tags, limit=2):
    """Keep at most `limit` cards; in a PK fight only PK cards."""
    fighting = bool(PK_TAGS & set(tags))
    out = []
    for card in cards:
        if fighting and card.get("category") not in PK_CATEGORIES:
            continue
        card = dict(card)
        if card.get("category") == "PK惩罚":
            card.pop("conflict", None)  # T9: punishment is a normal part of PK 
        out.append(card)
        if len(out) >= limit:
            break
    return out
