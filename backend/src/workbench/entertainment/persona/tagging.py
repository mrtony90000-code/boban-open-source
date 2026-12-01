"""Cross-validated tag scoring (通用规则 2–4).

The model only proposes (field, tag, evidence_ids). The program decides which evidence is
real, which source class each piece belongs to, and the 0–100 score. A tag is valid only
when at least two different source classes support it and the score reaches PASS_SCORE.
"""

import re

from . import taglib

PASS_SCORE = 60
# Trait labels (性格、语速、回复风格…) are holistic judgments over few items; library labels
# (人设风格、兴趣、人群) keep the stricter bar. Both still need two source classes.
TRAIT_PASS_SCORE = 50
MIN_CLASSES = 2
# Behaviour labels judge how the streamer replies: without enough of their own replies they are
# guesses, and program statistics / the bio say nothing about reply behaviour.
BEHAVIOR_FIELDS = {"reply_style", "negative_handling", "joke_scale", "proactive"}
MIN_BEHAVIOR_REPLIES = 10

# Per-class reliability p; combined score = 100 * (1 - Π(1 - p_class)).
CLASSES = {
    "works": ("作品文案", 0.5),
    "speech": ("口播", 0.55),
    "replies": ("本人回复", 0.45),
    "bio": ("主页简介", 0.45),
    "works_meta": ("作品分类", 0.5),
    "platform": ("抖音公开数据·内容分类", 0.6),
    "comments": ("评论区", 0.4),
    "live": ("直播", 0.55),
    "index": ("抖音公开数据", 0.6),
    "billboard": ("抖音公开数据", 0.6),
    "xingtu": ("抖音公开数据", 0.6),
    "fan_topics": ("粉丝关注话题", 0.45),
    "fan_authors": ("粉丝关注账号", 0.4),
    "fan_search": ("粉丝搜索词", 0.3),
    "creator": ("创作者中心", 0.6),
}
CONTENT_CLASSES = {
    "works",
    "speech",
    "replies",
    "bio",
    "works_meta",
    "platform",
    "comments",
    "live",
}
FAN_CLASSES = {
    "index",
    "billboard",
    "xingtu",
    "fan_topics",
    "fan_authors",
    "fan_search",
    "comments",
    "live",
    "creator",
}
FAN_SIDE_FIELDS = {"fan_interest", "crowd", "fan_needs"}
LIBRARY_FIELDS = {"core_style", "supplementary", "content_interest", "fan_interest", "crowd"}
# Platform interest categories → what fans come for (功能4 粉丝兴趣诉求).
NEEDS_MAP = {
    "颜值": "颜值",
    "时尚": "颜值",
    "美妆": "颜值",
    "音乐": "才艺",
    "舞蹈": "才艺",
    "才艺": "才艺",
    "知识": "学东西",
    "教育": "学东西",
    "科技": "学东西",
    "随拍": "唠嗑",
    "情感": "唠嗑",
    "生活": "唠嗑",
}
HIT_FACTOR = {1: 0.6, 2: 0.85}

FACT_CLASSES = {
    "m:tags": "works_meta",
    "m:hashtags": "works_meta",
    "m:mixes": "works_meta",
    "m:forms": "works_meta",
    "m:best_type": "works_meta",
    "m:standouts": "works_meta",
    "m:fans_topics": "fan_topics",
    "m:fans_authors": "fan_authors",
    "m:fans_search": "fan_search",
    "m:comment_words": "comments",
    "m:hot_comments": "comments",
    "m:comment_regions": "comments",
    "m:repeat_commenters": "comments",
    "m:author_replies": "replies",
    "m:xingtu-categories": "platform",
    "m:xingtu-city": "platform",
}


def allowed_classes(field):
    return FAN_CLASSES if field in FAN_SIDE_FIELDS else CONTENT_CLASSES


def classify(ref, materials, facts, panel=None):
    """Source class for one evidence id, or None when the id is unknown."""
    if ref in materials:
        m = materials[ref]
        if m.get("kind") == "live":
            return "live"
        if m.get("kind") == "work":
            transcript = str(m.get("transcript") or "")
            return "speech" if len("".join(transcript.split())) >= 30 else "works"
        return "replies" if m.get("by_author") else "comments"
    if ref in ("account:bio", "account:signature", "account:nickname"):
        return "bio"
    if ref not in facts:
        return None
    if ref in FACT_CLASSES:
        return FACT_CLASSES[ref]
    if ref.startswith(("m:lexicon-", "m:reply-")):
        return "replies" if ref.startswith("m:reply-") else "works"
    if ref.startswith(("m:mix", "m:mix-work-")):
        return "works_meta"
    if ref.startswith("m:audience_"):
        dimension = ref[len("m:audience_") :]
        source = (((panel or {}).get("distributions") or {}).get(dimension) or {}).get("source")
        return source if source in CLASSES else "index"
    if ref.startswith("m:creator"):
        return "creator"
    if ref.startswith("m:live"):
        return "live"
    return None


def class_strength(n, strength=1.0):
    return min(1.0, HIT_FACTOR.get(n, 1.0) * strength)


def score(by_class):
    """by_class: {class: [(ref, strength, aggregate), ...]} → 0..100.

    Discrete items (a work, a comment) earn more with more hits; an aggregate platform
    statistic already summarizes many people, so its strength is used as is.
    """
    miss = 1.0
    for cls, hits in by_class.items():
        if not hits:
            continue
        weight = CLASSES[cls][1]
        strength = max(h[1] for h in hits)
        if any(h[2] for h in hits):
            p = weight * strength
        else:
            p = weight * class_strength(len({h[0] for h in hits}), strength)
        miss *= 1 - p
    return round(100 * (1 - miss))


def _empty():
    return {}


def build(proposals, program, materials, facts, panel=None):
    """Merge model proposals with program candidates and score them.

    proposals: [{field, tag, evidence_ids}] from the model.
    program: [{field, tag, evidence: [{id, cls, strength}]}] built from platform data.
    Returns ({field: [tag rows]}, rejected rows).
    """
    pool = {}
    rejected = []

    def bucket(field, tag):
        return pool.setdefault((field, tag), {"field": field, "tag": tag, "by_class": {}})

    for raw in proposals or []:
        field, tag = raw.get("field"), str(raw.get("tag") or "").strip()
        if not taglib.valid(field, tag):
            rejected.append({"field": field, "tag": tag, "reason": "not_in_library"})
            continue
        row = bucket(field, tag)
        for ref in raw.get("evidence_ids") or []:
            cls = classify(ref, materials, facts, panel)
            if cls is None or cls not in allowed_classes(field):
                continue
            row["by_class"].setdefault(cls, []).append((ref, 1.0, False))
    for raw in program or []:
        field, tag = raw["field"], raw["tag"]
        if not taglib.valid(field, tag):
            continue
        row = bucket(field, tag)
        for ev in raw["evidence"]:
            if ev["cls"] in allowed_classes(field):
                row["by_class"].setdefault(ev["cls"], []).append(
                    (ev["id"], float(ev.get("strength", 1.0)), bool(ev.get("aggregate", True)))
                )
    fields = {}
    ages = top_age_tags(panel)
    replies = sum(1 for m in (materials or {}).values() if m.get("by_author"))
    for (field, tag), row in pool.items():
        by_class = {k: v for k, v in row["by_class"].items() if v}
        if field in BEHAVIOR_FIELDS:
            by_class = {
                k: [h for h in hits if not str(h[0]).startswith("m:")]
                for k, hits in by_class.items()
                if k != "bio"
            }
            by_class = {k: v for k, v in by_class.items() if v}
        value = score(by_class)
        item = {
            "tag": tag,
            "score": value,
            "sources": sorted(by_class, key=lambda c: -CLASSES[c][1]),
            # Several Douyin data classes share one public label (D2); show it once.
            "source_labels": list(
                dict.fromkeys(CLASSES[c][0] for c in sorted(by_class, key=lambda c: -CLASSES[c][1]))
            ),
            "evidence_ids": list(dict.fromkeys(h[0] for hits in by_class.values() for h in hits))[
                :12
            ],
        }
        if field in BEHAVIOR_FIELDS and replies < MIN_BEHAVIOR_REPLIES:
            rejected.append({**item, "field": field, "reason": "too_few_replies"})
        elif field == "crowd" and ages and AGE_LIKE.search(tag) and tag not in ages:
            # Age/generation labels must match the largest age band(s) of the fan data.
            rejected.append({**item, "field": field, "reason": "not_top_age_band"})
        elif len(by_class) < MIN_CLASSES or (
            field == "fan_interest" and len(families(by_class)) < MIN_CLASSES
        ):
            rejected.append({**item, "field": field, "reason": "single_source"})
        elif value < (PASS_SCORE if field in LIBRARY_FIELDS else TRAIT_PASS_SCORE):
            rejected.append({**item, "field": field, "reason": "low_score"})
        else:
            fields.setdefault(field, []).append(item)
    # The fan age distribution is a direct platform statistic: its largest band(s) are the age
    # labels (program-owned, like reply length), so labels and reply wording never disagree.
    crowd = fields.setdefault("crowd", [])
    present = {r["tag"] for r in crowd}
    bands = top_age_bands(panel)
    for tag in sorted(ages):
        if tag not in present and taglib.valid("crowd", tag):
            crowd.append(
                {
                    "tag": tag,
                    "score": None,
                    "program": True,
                    "sources": ["index"],
                    "source_labels": [f"粉丝年龄分布（平台统计 {bands.get(tag, '')} 段）"],
                    "evidence_ids": ["m:audience_age"],
                }
            )
            rejected[:] = [
                r for r in rejected if not (r.get("field") == "crowd" and r["tag"] == tag)
            ]
    if not crowd:
        fields.pop("crowd")
    for field, rows in fields.items():
        rows.sort(key=lambda r: (r["score"] is None, -(r["score"] or 0), r["tag"]))
        fields[field] = rows[: taglib.FIELD_LIMITS.get(field, 1)]
    return fields, rejected


# Platform audience feeds describe the same fans from the same upstream statistics: for fan
# interest they count as one family, so a label also needs a non-platform source (粉丝话题、
# 关注账号、搜索词、评论、直播) — otherwise generic platform categories pass as "cross-validated".
PLATFORM_AUDIENCE = {"index", "billboard", "xingtu", "creator"}
AGE_LIKE = re.compile(r"\d+\s*后|岁|50\+")


def families(by_class):
    return {"platform_audience" if c in PLATFORM_AUDIENCE else c for c in by_class}


def top_age_bands(panel):
    """Library age label → the platform's own band name, for the top band(s)."""
    out = {}
    for row in _top_age_rows(panel):
        for tag in taglib.age_tags(row.get("name")):
            out[tag] = str(row.get("name"))
    return out


def _top_age_rows(panel):
    rows = (((panel or {}).get("distributions") or {}).get("age") or {}).get("rows") or []
    rows = sorted(
        (r for r in rows if isinstance(r.get("share"), (int, float))), key=lambda r: -r["share"]
    )
    if not rows:
        return []
    return [rows[0]] + [
        r for r in rows[1:2] if r["share"] >= 0.25 or rows[0]["share"] - r["share"] <= 0.05
    ]


def top_age_tags(panel):
    """Library age labels for the largest age band, plus a second band with ≥25% or a tie."""
    return set(top_age_bands(panel))


def split_sides(fields):
    """Content-side and fan-circle-side tags never share a container (通用规则 4)."""
    content = {k: v for k, v in fields.items() if k in taglib.CONTENT_FIELDS}
    fans = {k: v for k, v in fields.items() if k in taglib.FAN_FIELDS}
    traits = {
        k: v
        for k, v in fields.items()
        if k not in taglib.CONTENT_FIELDS and k not in taglib.FAN_FIELDS
    }
    return content, fans, traits


def _signature(rows):
    return [(str(r.get("name")), round(float(r.get("share") or 0), 3)) for r in rows[:6]]


def independent_others(entry):
    """Other platforms' rows, minus copies of the primary (same upstream data ≠ two sources)."""
    primary = _signature(entry.get("rows") or [])
    seen, out = [primary], []
    for other in entry.get("others") or []:
        signature = _signature(other.get("rows") or [])
        if signature and signature not in seen:
            seen.append(signature)
            out.append(other)
    return out


def bio_candidates(proposals, bio):
    """A label the streamer states in their own profile counts as one source (主页简介)."""
    bio = str(bio or "")
    out = []
    for raw in proposals or []:
        tag = str(raw.get("tag") or "")
        if raw.get("field") in CONTENT_SIDE_BIO and len(tag) >= 2 and tag in bio:
            out.append(
                {
                    "field": raw["field"],
                    "tag": tag,
                    "evidence": [
                        {"id": "account:bio", "cls": "bio", "strength": 1.0, "aggregate": False}
                    ],
                }
            )
    return out


CONTENT_SIDE_BIO = {"content_interest", "supplementary"}


def platform_candidates(panel, snapshot=None, works=None):
    """Program candidates from platform statistics: fan interest, age/gender crowd, video tags."""
    out = []
    sources = ((snapshot or {}).get("sources")) or {}
    for dimension, entry in ((panel or {}).get("distributions") or {}).items():
        layers = [(entry.get("source"), entry.get("rows") or [])] + [
            (o.get("source"), o.get("rows") or []) for o in independent_others(entry)
        ]
        for source, rows in layers:
            cls = source if source in CLASSES else "index"
            ref = (
                f"m:audience_{dimension}"
                if source == entry.get("source")
                else (f"m:audience_{dimension}:{source}")
            )
            for row in rows:
                share = row.get("share") or 0
                tgi = row.get("tgi") or 0
                if dimension == "interest":
                    # Fan circle = what these fans over-index on, not every broad category.
                    # TGI ≥ 120 when the platform reports it; otherwise a large share.
                    if not ((tgi and tgi >= 120 and share >= 0.03) or (not tgi and share >= 0.1)):
                        continue
                    strength = 1.0 if share >= 0.1 or tgi >= 150 else 0.8
                    for tag in taglib.platform_tags(row.get("name")):
                        out.append(_cand("fan_interest", tag, ref, cls, strength))
                    need = next(
                        (v for k, v in NEEDS_MAP.items() if k in str(row.get("name"))), None
                    )
                    if need:
                        out.append(_cand("fan_needs", need, ref, cls, 0.8))
                elif dimension == "age" and share >= 0.2:
                    for tag in taglib.age_tags(row.get("name")):
                        out.append(_cand("crowd", tag, ref, cls, 1.0 if share >= 0.3 else 0.8))
                elif dimension == "gender" and share >= 0.55:
                    tag = taglib.GENDER_MAP.get(str(row.get("name")))
                    if tag:
                        out.append(_cand("crowd", tag, ref, cls, 1.0 if share >= 0.65 else 0.8))
    base = sources.get("xingtu_base") or {}
    if base.get("status") == "ok":
        for name in base["data"].get("content_categories") or []:
            for tag in taglib.platform_tags(name):
                out.append(_cand("content_interest", tag, "m:xingtu-categories", "platform", 1.0))
    for work in works or []:
        for name in work.get("video_tags") or []:
            for tag in taglib.platform_tags(name):
                out.append(
                    {
                        "field": "content_interest",
                        "tag": tag,
                        "evidence": [
                            {
                                "id": work["id"],
                                "cls": "works_meta",
                                "strength": 1.0,
                                "aggregate": False,
                            }
                        ],
                    }
                )
    return out


def _cand(field, tag, ref, cls, strength):
    return {"field": field, "tag": tag, "evidence": [{"id": ref, "cls": cls, "strength": strength}]}
