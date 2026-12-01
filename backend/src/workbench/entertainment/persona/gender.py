"""主播性别与人设类型词。

男主播被标成「高冷御姐型」，跟助理纠正也改不掉。规则：
- 生成标签前先定主播性别：主播本人说的 > 平台公开资料 > AI 看作品（画面、口播、简介）的判断 >
  简介和昵称里的明确自称。都看不出就是「不确定」。
- 类型词按性别取：只适用于女主播的类型词（御姐、妩媚、甜妹……）不给男主播，反之亦然；
  性别不确定时两边的性别类型词都不用，只留中性的。
- 相反的类型不能同时出现（例如「活泼元气型」和「温柔妩媚型」），留更明显的那个。
- 主播本人自己选的标签照他选的来，不过滤。

Everything here is program-owned and deterministic; the model only proposes.
"""

import re

MALE, FEMALE = "male", "female"
LABEL = {MALE: "男", FEMALE: "女"}

# Library labels that only fit one gender (taglib text is verbatim; these are subsets of it).
FEMALE_ONLY = {
    "core_style": {"温柔妩媚型", "高冷御姐型"},
    # 补充人设 describes the person; 主营内容 (content_interest) describes the content and is
    # not filtered by the streamer's gender.
    "supplementary": {"御姐", "甜妹", "纯欲", "美女"},
}
MALE_ONLY = {
    "core_style": {"成熟大叔型"},
    "supplementary": {"帅哥"},
}
# Opposite types never shown together; core style and personality are judged as one set.
OPPOSITES = (
    ("高冷御姐型", "活泼元气型"),
    ("温柔妩媚型", "活泼元气型"),
    ("温柔妩媚型", "高冷御姐型"),
    ("温柔妩媚型", "搞笑整活型"),
    ("斯文沉稳型", "搞笑整活型"),
    ("干货严肃型", "搞笑整活型"),
    ("斯文沉稳型", "活泼元气型"),
    ("成熟大叔型", "活泼元气型"),
    ("高冷御姐型", "搞笑整活型"),
    ("活泼", "高冷"),
    ("活泼", "慢热"),
    ("社牛", "慢热"),
    ("社牛", "高冷"),
    ("温柔", "毒舌"),
    ("憨厚", "毒舌"),
    ("活泼元气型", "高冷"),
    ("活泼元气型", "慢热"),
    ("高冷御姐型", "活泼"),
    ("高冷御姐型", "社牛"),
    ("斯文沉稳型", "社牛"),
    ("温柔妩媚型", "毒舌"),
)
_OPPOSITE = {frozenset(pair) for pair in OPPOSITES}
TYPE_FIELDS = ("core_style", "personality")

# Model sentences about the streamer that contradict the decided gender are dropped.
# Only type words that name the streamer (not 小姐姐们 / 男生粉丝, which address viewers).
# (女神 / 老哥 are how streamers address viewers, so they are not here.)
FEMALE_WORDS = re.compile(r"御姐|女主播|甜妹|宝妈|妩媚|本姑娘|小仙女|美女主播|邻家女孩")
MALE_WORDS = re.compile(r"男主播|大叔|小伙子?|奶爸|宝爸|大男孩|爷们|本帅|帅哥主播")
# Strong first-person statements only (bio, nickname, the streamer's own replies or speech).
SELF_FEMALE = re.compile(
    r"我是(?:个|一个)?(?:女生|女孩|姑娘|女的|宝妈|女主播)|本姑娘|老娘我|宝妈一枚"
)
SELF_MALE = re.compile(
    r"我是(?:个|一个)?(?:男生|男孩|小伙|男的|奶爸|宝爸|男主播)|大男人|本帅|宝爸一枚"
)
# Slots that describe who the streamer is: a sentence there must not contradict the gender.
IDENTITY_SLOTS = {"tone", "real_identity"}


def normalize(value):
    """The model's gender word → male / female / None (anything unrecognised is unknown)."""
    text = str(value or "").strip().lower()
    if text in ("male", "man", "m", "男", "男性", "男生"):
        return MALE
    if text in ("female", "woman", "f", "女", "女性", "女生"):
        return FEMALE
    return None


def platform_gender(value):
    """Douyin user.gender: 1 male, 2 female, anything else unknown."""
    return {1: MALE, 2: FEMALE, "1": MALE, "2": FEMALE}.get(value)


def text_gender(texts):
    """A clear first-person statement in the streamer's own text; None when absent or mixed."""
    female = male = 0
    for text in texts or ():
        text = str(text or "")
        female += bool(SELF_FEMALE.search(text))
        male += bool(SELF_MALE.search(text))
    if female and not male:
        return FEMALE
    if male and not female:
        return MALE
    return None


def decide(*, override=None, platform=None, model=None, text=None, group=False):
    """(gender or None, source). The streamer's word always wins."""
    if override in (MALE, FEMALE):
        return override, "streamer"
    if not group and platform in (MALE, FEMALE):
        return platform, "platform"
    if model in (MALE, FEMALE):
        return model, "ai"
    if text in (MALE, FEMALE):
        return text, "text"
    return None, None


def describe(gender, source):
    """Persona field: {"value", "source", "label"} (label is the page's plain wording)."""
    return {
        "value": gender,
        "source": source,
        "label": LABEL.get(gender, "还不确定"),
    }


def recorded(persona):
    """Whether this portrait knows its gender question at all (written after -1, or the
    streamer said it). Older portraits keep their gendered labels until re-analysed."""
    persona = persona or {}
    return bool(persona.get("gender_override")) or isinstance(persona.get("gender"), dict)


def current(persona):
    """The gender in effect: the streamer's correction, else the analysed one."""
    persona = persona or {}
    if persona.get("gender_override") in (MALE, FEMALE):
        return persona["gender_override"]
    value = (persona.get("gender") or {}).get("value")
    return value if value in (MALE, FEMALE) else None


def fits(field, tag, gender):
    """Whether a library label may describe a streamer of this gender (None = unknown)."""
    female = tag in FEMALE_ONLY.get(field, ())
    male = tag in MALE_ONLY.get(field, ())
    if gender == MALE:
        return not female
    if gender == FEMALE:
        return not male
    return not (female or male)


def opposite(a, b):
    return frozenset((a, b)) in _OPPOSITE


def _rank(row):
    # The streamer's own pick first, then program statistics, then score.
    return (
        not row.get("streamer"),
        not row.get("program"),
        -(row.get("score") if isinstance(row.get("score"), (int, float)) else -1),
    )


def clean_fields(fields, gender, *, by_gender=True):
    """Gender-fit and opposite-free tag fields ({field: [rows]}) → (fields, dropped rows).

    Streamer-picked rows (``streamer``) are never dropped. ``by_gender=False`` only removes
    opposite types (a portrait written before the gender was recorded).
    """
    out, dropped = {}, []
    for field, rows in (fields or {}).items():
        kept = []
        for row in rows or []:
            if not by_gender or row.get("streamer") or fits(field, row.get("tag"), gender):
                kept.append(row)
            else:
                dropped.append({**row, "field": field, "reason": "gender_mismatch"})
        out[field] = kept
    pool = sorted(
        ((field, row) for field in TYPE_FIELDS for row in out.get(field) or []),
        key=lambda item: _rank(item[1]),
    )
    chosen, removed = [], set()
    for field, row in pool:
        if not row.get("streamer") and any(opposite(row["tag"], other) for other in chosen):
            removed.add((field, row["tag"]))
            dropped.append({**row, "field": field, "reason": "opposite_type"})
            continue
        chosen.append(row["tag"])
    for field in TYPE_FIELDS:
        if field in out:
            out[field] = [r for r in out[field] if (field, r.get("tag")) not in removed]
    return {k: v for k, v in out.items() if v}, dropped


def clean_sides(sides, gender, *, by_gender=True):
    """Same as clean_fields over {"content"|"fans"|"traits": {field: rows}}; core_style lives in
    content and personality in traits, so opposites are judged across sides."""
    flat = {field: rows for fields in (sides or {}).values() for field, rows in fields.items()}
    cleaned, _ = clean_fields(flat, gender, by_gender=by_gender)
    return {
        side: {field: cleaned[field] for field in fields if field in cleaned}
        for side, fields in (sides or {}).items()
    }


def contradicts(value, gender):
    """A sentence about the streamer that calls them the other gender."""
    value = str(value or "")
    if gender == MALE:
        return bool(FEMALE_WORDS.search(value))
    if gender == FEMALE:
        return bool(MALE_WORDS.search(value))
    return False
