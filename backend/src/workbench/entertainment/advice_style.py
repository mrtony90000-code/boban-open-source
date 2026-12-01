"""建议卡按主播风格写、可以照着念。

Pure functions shared by the runtime and the replay:

- `style_of`: which voice the cards should take (可爱 / 甜美 / 御姐 / 搞笑 / 接地气 / 情感 /
  大叔), judged from her own 建议风格 note, the portrait's style tags and one-line persona,
  and what she says live (the scene's host_style.tone and the particles in her own words).
  Not sure → None, and the cards stay in a neutral but natural spoken tone.
- `her_particles`: the 语气词 / 口头禅 she herself keeps using this session
  (「好不好嘛」「求求你啦」「嘛」), so a card ends the way she ends her sentences.
- `voice_block`: the `voice` part of the card material — the style, how that style talks, her
  particles, and 2–4 reference lines of that style for this moment from the knowledge
  base's 风格话术参考库 (只作风格参考：the lines are added to the copy check).
- `move_of`: 接招 — which known moment the latest words are (a viewer says he is
  leaving / going to sleep, 好安静, asks whether his gifts reach a vote count, calls her
  钓 / 吊着, or she is doing 展馆); the card then gets that move's lines of her style first
  and the move's 套路 in `voice.此刻接招`.

Nothing here decides what may be said: platform rules, banned words and the other checks stay
where they are; a style only changes how a line sounds.
"""

from __future__ import annotations

import re
from collections import Counter

STYLES = ("可爱", "甜美", "御姐", "搞笑", "接地气", "情感", "大叔")
NEUTRAL = "中性"

# Cue words in free text (her style note, the one-line persona, the live tone summary).
CUES = {
    "可爱": re.compile(r"可爱|元气|软萌|萌妹|萌系|撒娇|嗲|少女|奶凶|俏皮|卖萌"),
    "甜美": re.compile(r"甜美|甜妹|甜甜|温柔|软糯|邻家|会哄|哄观众|哄人|贴心|嘴甜|妩媚"),
    "御姐": re.compile(r"御姐|高冷|气场|飒|女王|大女主|干练|姐系|霸气"),
    "搞笑": re.compile(
        r"搞笑|嘴碎|怼|毒舌|整活|段子|沙雕|逗比|幽默|自嘲|脱口秀|贫嘴|耍贫|玩梗|吐槽|拆台"
    ),
    "接地气": re.compile(r"接地气|东北|唠嗑|豪爽|大大咧咧|乡土|耿直|爽快|直爽|老铁|方言|大碴子"),
    "情感": re.compile(r"走心|情感|治愈|电台|深夜情感|知心|暖心|共情"),
    "大叔": re.compile(r"大叔|老哥|成熟男|沉稳|老大哥"),
}
# The portrait's closed tag library (persona/taglib.py) → style, with weights.
CORE_STYLE = {
    "温柔妩媚型": "甜美",
    "搞笑整活型": "搞笑",
    "接地气乡土型": "接地气",
    "高冷御姐型": "御姐",
    "活泼元气型": "可爱",
    "成熟大叔型": "大叔",
    "斯文沉稳型": "情感",  # 知性 / 文艺 / 成熟稳重: slow, considered, warm
}
ENUM_TAGS = {
    ("emotion", "撒娇"): ("可爱", 2),
    ("voice_texture", "软萌"): ("可爱", 2),
    ("voice_texture", "元气"): ("可爱", 1),
    ("voice_texture", "温柔"): ("甜美", 2),
    ("voice_texture", "爽快"): ("接地气", 1),
    ("sentence_type", "撒娇句"): ("可爱", 2),
    ("personality", "温柔"): ("甜美", 1),
    ("personality", "活泼"): ("可爱", 1),
    ("personality", "毒舌"): ("搞笑", 2),
    ("personality", "社牛"): ("搞笑", 1),
    ("personality", "耿直"): ("接地气", 1),
    ("personality", "憨厚"): ("接地气", 1),
    ("personality", "高冷"): ("御姐", 2),
    ("reply_style", "互怼型"): ("搞笑", 2),
    ("reply_style", "唠嗑型"): ("接地气", 1),
    ("dialect", "说方言"): ("接地气", 1),
    ("content_interest", "甜妹"): ("甜美", 1),
    ("content_interest", "御姐"): ("御姐", 1),
    ("content_interest", "搞笑段子"): ("搞笑", 1),
    ("content_interest", "整活"): ("搞笑", 1),
    ("content_interest", "脱口秀"): ("搞笑", 1),
    ("content_interest", "深夜情感"): ("情感", 1),
}
FEMALE_ONLY = {"可爱", "甜美", "御姐"}
MALE_ONLY = {"大叔"}
# Styles whose lines call oneself 姐 / 哥: not judged when her / his gender is unknown (the
# self-reference rule then allows only 「我」).
GENDERED = {"御姐", "大叔"}
# 「不要撒娇」「别太嗲」「少煽情」: a cue word right after a negation is no evidence for it.
NEGATED = re.compile(
    r"(?:不要|不想|不用|不太|不够|别太|不能|别|不(?!错|管|一样|愧|少|过|仅|但|停|然|论|断|知)|少(?!女)|没有|没)[^，,。；;！!？?、\s]{0,3}"
)
MIN_SCORE = 2.0  # below this the style is not judged: neutral, natural spoken lines
SECOND_RATIO = 0.6

# --------------------------------------------------------------- her own particles

# Multi-character endings and pet phrases she may say ("好不好嘛""求求你啦").
PHRASES = (
    "好不好嘛",
    "好不好呀",
    "好不好",
    "要不要嘛",
    "求求你啦",
    "求求你了",
    "求求你们",
    "求求",
    "拜托拜托",
    "嘿嘿",
    "笑死",
    "绝了",
    "离谱",
    "咱就是说",
    "老铁",
    "整一个",
)
_END = r"(?=[，,。！!？?～~、\s]|$)"
PARTICLE = re.compile(r"([嘛呀啦哦呢哈吧咯哇哟噢呗])" + _END)
CUTE_PARTICLES = {"嘛", "呀", "啦", "哦", "哟", "噢"}
FUNNY = {"笑死", "绝了", "离谱", "咱就是说"}  # laughing (哈哈) is cheer, not a comic style
FOLKSY = {"老铁", "整一个"}
CUTE_PHRASES = {"好不好嘛", "好不好呀", "要不要嘛", "求求你啦", "求求你了", "求求你们"}
MIN_PHRASE = 2  # said at least twice this session
MIN_PARTICLE = 3
CUTE_RATE = 8.0  # soft endings per 1000 characters of her own words


def her_particles(own_text, limit=4):
    """[(word, count)] of her own 语气词 / 口头禅 this session, phrases before single
    particles, most used first. A longer phrase hides the shorter ones it contains."""
    text = str(own_text or "")
    found = []
    taken = set()
    counts = {p: text.count(p) for p in PHRASES}
    for phrase in sorted(PHRASES, key=lambda p: (-len(p), -counts[p])):
        n = counts[phrase]
        if n >= MIN_PHRASE and not any(phrase in t for t in taken):
            found.append((phrase, n))
            taken.add(phrase)
    found.sort(key=lambda x: -x[1])
    endings = Counter(PARTICLE.findall(text))
    singles = [(p, n) for p, n in endings.most_common() if n >= MIN_PARTICLE]
    return (found + singles)[:limit]


def _live_scores(own_text, tone):
    """Style evidence from what she says live."""
    scores = Counter()
    tone = NEGATED.sub(" ", str(tone or ""))
    for style, cue in CUES.items():
        if cue.search(tone):
            scores[style] += 2
    text = str(own_text or "")
    words = dict(her_particles(text, limit=30))
    # Her signature 撒娇 phrases count most; plain 呀/嘛 only as a rate (every Mandarin
    # speaker says 呀 now and then, and a long session reaches any raw count).
    pet = sum(n for w, n in words.items() if w in CUTE_PHRASES)
    if pet >= 4:
        scores["可爱"] += 3
    elif pet >= 2:
        scores["可爱"] += 2
    soft = sum(n for w, n in words.items() if w in CUTE_PARTICLES)
    if len(text) >= 300 and soft * 1000 / len(text) >= CUTE_RATE:
        scores["可爱"] += 1
    if sum(n for w, n in words.items() if w in FUNNY) >= 3:
        scores["搞笑"] += 1
    if sum(n for w, n in words.items() if w in FOLKSY) >= 2:
        scores["接地气"] += 1
    return scores


OWN = ("你写的建议风格", "你选的风格", "你写的说话要求", "你写的一句话人设", "你改的画像")


def _rows(picked):
    """The usable rows of `picked` (persona.style_tags.guide output); anything else is ignored."""
    if not isinstance(picked, (list, tuple)):
        return []
    return [r for r in picked if isinstance(r, dict)]


def rejected_styles(*texts):
    """Styles she says she does not want: a style word right after a negation (「不要撒娇」
    「别太嗲」「少搞笑」) in her own words."""
    out = set()
    for text in texts:
        for match in NEGATED.finditer(str(text or "")):
            out |= {style for style, cue in CUES.items() if cue.search(match.group(0))}
    return out


def style_of(
    *,
    note="",
    tags=None,
    tones=(),
    live_tone="",
    own_text="",
    gender=None,
    own_speech=(),
    picked=None,
    own_tones=(),
    own_core=(),
    own_dont=(),
):
    """{"风格", "主", "次", "依据"} or None (not sure → neutral).

    Her own choices — the 建议风格 note, picked style tags (`picked`: their library rows), what
    she wrote for the cards (`own_speech`, `own_dont`), her own one-line persona (`own_tones`)
    and core style (`own_core`) — decide; the portrait (`tags`, `tones`) and the live talk
    (`live_tone`, `own_text`) only rank among the rest. A style she rejects is never chosen.
    When all her picks are ruled out (御姐 for a man, 大叔 for a woman) the style stays
    neutral instead of an inferred one taking over ({"主": None})."""
    scores = Counter()
    why = {}
    own_tried = False

    def add(style, weight, reason):
        if weight <= 0:
            return
        scores[style] += weight
        why.setdefault(style, []).append(reason)

    # A gendered self-reference style is ruled out for the other gender; her own picks keep
    # everything else (a man may well want a 温柔 / 可爱 voice).
    own_block = {"male": {"御姐"}, "female": {"大叔"}}.get(gender, set())
    infer_block = {"male": FEMALE_ONLY, "female": MALE_ONLY}.get(gender, GENDERED)

    def own(style, reason):
        nonlocal own_tried
        own_tried = True
        if style not in own_block:
            add(style, 3, reason)

    rejected = set()
    for text in (note, *(own_speech or ())):
        # 「可爱一点，但别太嗲」: a style she asks for in the same words only has its degree
        # limited there, it is not rejected.
        asked = {
            style for style, cue in CUES.items() if cue.search(NEGATED.sub(" ", str(text or "")))
        }
        rejected |= rejected_styles(text) - asked
    for text in own_dont or ():  # her own 「不要…」 list always rejects
        rejected |= {style for style, cue in CUES.items() if cue.search(str(text or ""))}
    note = NEGATED.sub(" ", str(note or ""))
    for style, cue in CUES.items():
        if cue.search(note):
            own(style, "你写的建议风格")
    tags = tags or {}
    # style tags she picked herself (tag_overrides["host_style"]),
    # by their library row's core style, else by the tag's own words.
    rows = {str(r.get("tag")): r for r in _rows(picked)}
    for tag in tags.get("host_style") or ():
        tag = str(tag)
        core = (rows.get(tag) or {}).get("core_style")
        core = core if isinstance(core, str) else tag
        if CORE_STYLE.get(core) and CORE_STYLE[core] not in own_block:
            own(CORE_STYLE[core], f"你选的风格：{tag}")
            continue
        hits = [style for style, cue in CUES.items() if cue.search(tag)]
        for style in hits:
            own(style, f"你选的风格：{tag}")
        if CORE_STYLE.get(core) and not hits:
            own(CORE_STYLE[core], f"你选的风格：{tag}")  # ruled out: counts as tried
    for text in own_speech or ():  # 「建议卡说话：…」 she wrote
        text = NEGATED.sub(" ", str(text or ""))
        for style, cue in CUES.items():
            if cue.search(text):
                own(style, "你写的说话要求")
    for text in own_tones or ():  # the one-line persona she wrote herself
        text = NEGATED.sub(" ", str(text or ""))
        for style, cue in CUES.items():
            if cue.search(text):
                own(style, "你写的一句话人设")
    for tag in own_core or ():  # the core style she set herself on the portrait
        if tag in CORE_STYLE:
            own(CORE_STYLE[tag], f"你改的画像：{tag}")
    for tag in tags.get("core_style") or ():
        if tag in CORE_STYLE and tag not in (own_core or ()):
            add(CORE_STYLE[tag], 3, f"画像：{tag}")
    for (field, value), (style, weight) in ENUM_TAGS.items():
        if value in (tags.get(field) or ()) and style not in infer_block:
            add(style, weight, f"画像：{value}")
    for tone in tones or ():
        if tone in (own_tones or ()):
            continue
        tone = NEGATED.sub(" ", str(tone or ""))
        for style, cue in CUES.items():
            if cue.search(tone) and style not in infer_block:
                add(style, 2, "画像的一句话人设")
    for style, weight in _live_scores(own_text, live_tone).items():
        if style not in infer_block:
            add(style, weight, "直播里的说话方式")
    own_styles = {
        s for s, reasons in why.items() if any(r.startswith(OWN) for r in reasons)
    } - rejected
    for style in rejected | own_block:
        scores.pop(style, None)
    for style in infer_block - own_styles:
        scores.pop(style, None)
    if own_tried and not own_styles:
        # Her picks were all ruled out: her own voice notes lead, no inferred style.
        return {"风格": "按你选的说话要点", "主": None, "次": None, "依据": ["你选的风格"]}
    # On a tie the style made for her gender leads (「温柔大叔」 for a man is 大叔).
    fits_gender = {"male": MALE_ONLY, "female": FEMALE_ONLY}.get(gender, set())
    ranked = sorted(
        ((s, v) for s, v in scores.items() if v >= MIN_SCORE),
        key=lambda x: (x[0] not in own_styles, -x[1], x[0] not in fits_gender, STYLES.index(x[0])),
    )
    if not ranked:
        return None
    main, top = ranked[0]
    if main in own_styles:
        top = max(top, max((v for s, v in ranked if s not in own_styles), default=0))
    second = next((s for s, v in ranked[1:] if v >= max(MIN_SCORE, top * SECOND_RATIO)), None)
    label = main + (f"（带点{second}）" if second else "")
    return {"风格": label, "主": main, "次": second, "依据": list(dict.fromkeys(why[main]))[:3]}


# --------------------------------------------------------------- reference lines

SCENE_OF_TRIGGER = {
    "弹幕": ("接话",),
    "主播新话": ("接话",),
    "礼物": ("礼物",),
    "进场": ("欢迎",),
    "PK": ("PK",),
    "冷场": ("冷场",),
    "陪伴带播": ("冷场",),
}
# the 撩人 family —
# 轻撩 (撩人), 土味情话, 高情商回话, 推拉. How many of a card's REFERENCE_LINES come from it, by
# trigger: a reply / her new words get two, a cold room (冷场、陪伴带播) and a welcome one.
# Gift and PK cards get none (撩 is never tied to gifts).
FLIRT_SCENES = ("撩人", "土味情话", "高情商回话", "推拉")
FLIRT_OF_TRIGGER = {"弹幕": 2, "主播新话": 2, "冷场": 1, "陪伴带播": 1, "进场": 1}
REFERENCE_LINES = 4
SMALL_ONLINE = 15  # same line as advice_v2.FEW_ONLINE / advice.premise_supported
SUPPORT_TRIGGERS = {"弹幕", "主播新话", "冷场", "陪伴带播"}
# Built-in descriptions when the knowledge base's library is unavailable (a bad or unpinned
# file): the judged style still reads consistently, only the reference lines are missing.
BUILTIN_WHAT = {
    "可爱": "软、俏皮、爱撒娇，句尾常带「嘛」「呀」「啦」「好不好」",
    "甜美": "温柔、会哄人、夸人夸得具体，让人觉得被照顾",
    "御姐": "干脆、有气场、宠人不腻，句子短",
    "搞笑": "有包袱、会自嘲、会互怼，节奏快",
    "接地气": "像唠家常，实在、直爽，口语多",
    "情感": "慢、走心，会接住情绪",
    "大叔": "稳、松弛、有点幽默的老大哥",
}


# 补招式（运营经验）: moments with a known move. Newest words win;
# within one text the order below decides (「困了先走了」 is 要睡). A bare 「走了」「睡了」「人呢」
# counts only in a short comment; 「够不够」 only with 票 or 万; a negated one, a question or
# one about her (「你要走了吗」「主播你困了吗」) never.
_SHORT = 8
_CLAUSE = re.compile(r"[，,。.！!？?～~\s]+")
MOVE_PATTERNS = (
    ("被说吊着", re.compile(r"钓我|钓着|慢慢钓|吊着我|吊我|(你|主播).{0,4}(养鱼|鱼塘)|海王")),
    (
        "问票数",
        re.compile(
            r"万票|多少票|票够|够票|够一万|到一万|(够不够|够没够|够了[吗没么]|还差多少).{0,6}[票万]"
            r"|(刷|花|点|送).{0,8}(够不够|够没够|够了[吗没么])"
        ),
    ),
    ("展馆任务", re.compile(r"展馆.{0,8}[点差格亮冲满]|[点差格亮冲满].{0,6}展馆|展馆任务")),
    ("要睡", re.compile(r"要睡|去睡|先睡|睡觉了|睡啦|困了|好困|困死|晚安|熬不住")),
    ("要走", re.compile(r"要走|先走|我走了|撤了|先撤|溜了|先闪|下线|拜拜|回见")),
    ("好安静", re.compile(r"好安静|太安静|这么安静|没人说话|都不说话|怎么不说话|静悄悄|冷清")),
)
# Only in a short comment (「刚才那个大哥走了」「你家里人呢」「我买下了」 are no move).
SHORT_PATTERNS = {
    "要睡": re.compile(r"^(我|俺)?(先|要)?睡了"),
    "要走": re.compile(r"^(88|886)$|^(那|好)?(我|俺)?(先)?(走了|下了)+[啊哈呀吧哦啦]*$"),
    "好安静": re.compile(r"^人呢|人都去哪"),
}
# Negated or not about leaving now, removed before matching (「我不走了」「你几点睡」「吊着打」).
NOT_A_MOVE = re.compile(
    r"(不|没|别|才不|不想|不用|还不)(要|想|打算|会)?(走|睡|困|下播|撤|拜拜)|几点钟?睡|睡了[吗没么]"
    r"|(他|她|大哥|那个人|人家|谁)先?走了|吊着打|吊打"
)
# Her leaving / sleeping, not the viewer's: a clause about 你 / 主播 or a question.
ABOUT_HER = re.compile(r"(你|主播)[^要走困睡]{0,3}(要走|走|困|睡)|[吗么没呢]$")
VIEWER_LEAVING = {"要睡", "要走"}
MOVES = tuple(name for name, _ in MOVE_PATTERNS)
HER_MOVES = {"展馆任务", "好安静"}  # moves her own words may set (the rest are viewers')
MOVE_LINES = 2  # reference lines of the move, ahead of the scene's own
MOVE_TRIGGERS = {"弹幕", "主播新话", "冷场", "陪伴带播", "进场", "礼物"}  # not PK fights


def _shows(name, text):
    pattern = dict(MOVE_PATTERNS)[name]
    short = SHORT_PATTERNS.get(name)
    clauses = [c for c in _CLAUSE.split(text) if c] or [""]
    if name in VIEWER_LEAVING:  # a clause asking about her, or a question, is not his leaving
        clauses = [c for c in clauses if not ABOUT_HER.search(c)]
        if re.search(r"[？?]", text) and not re.search(r"拜拜|晚安|再见|回见", text):
            return False
    return any(
        pattern.search(c) or (short and len(c) <= _SHORT and short.search(c)) for c in clauses
    )


def move_of(texts, allowed=None):
    """The move for the newest text that shows one (`texts` oldest first), else None. With
    `allowed`, only those moves count (a text showing another one is passed over)."""
    for text in reversed([x for x in texts or () if isinstance(x, str)]):
        text = NOT_A_MOVE.sub("", text.strip())
        for name in MOVES:
            if (allowed is None or name in allowed) and _shows(name, text):
                return name
    return None


def _interleave(pool):
    """Lines of several scenes, one of each scene in turn (土味情话, 推拉, 高情商回话, 撩人, …),
    so consecutive seeds see different kinds."""
    groups = {}
    for x in pool:
        groups.setdefault(x.get("scene"), []).append(x)
    out = []
    queues = [groups[k] for k in sorted(groups, key=lambda k: FLIRT_SCENES.index(k))]
    while any(queues):
        for queue in queues:
            if queue:
                out.append(queue.pop(0))
    return out


def reference_lines(
    library,
    style,
    trigger_type,
    *,
    seed=0,
    online=None,
    angle=None,
    limit=REFERENCE_LINES,
    gender="any",
    move=None,
):
    """Up to `limit` lines of `style` (else 中性) for this trigger's scenes, rotated by `seed`
    (a per-session card counter) so consecutive cards see different ones. Lines marked
    `small` (「人不多正好」) only when the room really is small (≤ SMALL_ONLINE); a 求支持
    line only on the 引导关注 angle or every third card (not a push on every card). Besides
    the scene's own lines, FLIRT_OF_TRIGGER lines of the 撩人 family. With a `move`
    (see `move_of`), up to MOVE_LINES lines of that move come first."""
    lines = (library or {}).get("lines") or []
    scenes = SCENE_OF_TRIGGER.get(trigger_type, ("接话",))
    flirts = FLIRT_OF_TRIGGER.get(trigger_type, 0)
    small = isinstance(online, (int, float)) and not isinstance(online, bool)
    small = small and online <= SMALL_ONLINE

    def fits(x):
        if gender != "any":  # 「姐不咬人」「哥给大伙唱一首」 only for the matching streamer
            line = str(x.get("line") or "")
            if gender != "female" and x.get("style") == "御姐" and "姐" in line:
                return False
            if gender != "male" and x.get("style") == "大叔" and "哥" in line:
                return False
        return small or not x.get("small")

    def pool_of(name, wanted):
        return [x for x in lines if x.get("style") == name and x.get("scene") in wanted and fits(x)]

    if angle == "引导关注":
        scenes, flirts = ("求支持",), 0
    elif angle == "撩一句":  # the 陪伴带播 angle that is all about 撩
        scenes, flirts = (), limit - 1
    for name in (style, NEUTRAL):
        pool = pool_of(name, scenes)
        flirt = _interleave(pool_of(name, FLIRT_SCENES)) if flirts else []
        if pool or flirt:
            break
    else:
        return []
    if flirts and not flirt and name != NEUTRAL:
        # e.g. 大叔 for a streamer of unknown gender: every 大叔 撩 line says 哥 and is filtered
        flirt = _interleave(pool_of(NEUTRAL, FLIRT_SCENES))
    room = max(1, limit - 1)  # one slot is kept for the every-third 求支持 line
    flirt = flirt[(seed % len(flirt)) :] + flirt[: (seed % len(flirt))] if flirt else []
    take_flirt = min(flirts, len(flirt), room)
    own = room - take_flirt if pool else 0
    start = seed % len(pool) if pool else 0
    picked = (pool[start:] + pool[:start])[:own] + flirt[:take_flirt]
    if not pool:  # no scene line of this style: the 撩人 family fills the slots
        picked = flirt[:room]
    if angle not in ("引导关注", "撩一句") and seed % 3 == 0 and trigger_type in SUPPORT_TRIGGERS:
        extra = [
            x
            for x in lines
            if x.get("style") == (name or NEUTRAL) and x.get("scene") == "求支持" and fits(x)
        ]
        if extra:
            picked.append(extra[(seed // 3) % len(extra)])
    if move in MOVES and trigger_type in MOVE_TRIGGERS:
        moved = []
        for who in dict.fromkeys((name, NEUTRAL)):  # her style's lines first, then 中性
            rows = [x for x in lines if x.get("style") == who and x.get("scene") == move]
            rows = [x for x in rows if fits(x)]
            start = seed % len(rows) if rows else 0
            moved += rows[start:] + rows[:start]
        if moved:
            moved = moved[:MOVE_LINES]
            picked = moved + [x for x in picked if x not in moved]
    return [x["line"] for x in picked][:limit]


NEUTRAL_WHAT = "风格还没判断出来：用自然、亲切的口语，带一点语气词，不书面、不喊口号"


def voice_block(
    style,
    particles,
    library,
    trigger_type,
    *,
    seed=0,
    online=None,
    angle=None,
    picked=None,
    gender="any",
    move=None,
):
    """The card material's `voice`. `move`: the moment's known move, if any."""
    styles = (library or {}).get("styles") or {}
    main = (style or {}).get("主")
    second = (style or {}).get("次")
    out = {"风格": (style or {}).get("风格") or "还没判断出来（用中性但自然的口语）"}
    picks_noted = any(isinstance(r.get("voice"), str) and r["voice"].strip() for r in _rows(picked))
    if style and not style.get("主") and not picks_noted:
        out["风格"] = "按她自己写的风格要求（见streamer_style）"
    what = ((styles.get(main) or {}).get("what") or BUILTIN_WHAT.get(main)) if main else None
    out["怎么说"] = what or (styles.get(NEUTRAL) or {}).get("what") or NEUTRAL_WHAT
    also = ((styles.get(second) or {}).get("what") or BUILTIN_WHAT.get(second)) if second else None
    if also:
        out["也可以带点"] = also
    notes = [
        str(r["voice"])
        for r in _rows(picked)
        if isinstance(r.get("voice"), str) and r["voice"].strip()
    ]
    if notes:  # the voice notes of the style tags she picked herself
        out["她选的说话要点"] = notes[:3]
    tips = (styles.get(main or NEUTRAL) or {}).get("tips") or []
    # No 「给哥捧个场」 / 「姐罩着你」 for a streamer who may not call herself / himself that.
    if gender != "any" and gender != "male" and main == "大叔":
        tips = [t for t in tips if "哥" not in t]
    if gender != "any" and gender != "female" and main == "御姐":
        tips = [t for t in tips if "姐" not in t]
    if tips:
        out["注意"] = tips
    if particles:
        out["她常用的语气词"] = [w for w, _ in particles]
    lines = reference_lines(
        library,
        main,
        trigger_type,
        seed=seed,
        online=online,
        angle=angle,
        gender=gender,
        move=move,
    )
    how = ((library or {}).get("scenes") or {}).get(move) if move in MOVES else None
    if how and trigger_type in MOVE_TRIGGERS:
        out["此刻接招"] = f"{move}：{how}"
    if lines:
        out["参考说法"] = lines
    return out


def all_lines(library):
    """Every reference line (for the copy check: 只作参考，不照抄)."""
    return [str(x.get("line") or "") for x in (library or {}).get("lines") or ()]
