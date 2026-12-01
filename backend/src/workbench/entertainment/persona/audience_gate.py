"""决策第 7 项（D9）：粉丝太少时不下人群结论。

两个粉丝的「年龄、地域分布」不是规律：粉丝数少于 ``MIN_FANS_FOR_AUDIENCE`` 时，平台粉丝分布
不进画像（不生成人群结论），已经存下的旧画像在读出时也一样处理；助理、播前准备、陪跑建议
拿到的画像里都不带这份小样本分布，也不带据此写出的「粉丝基础属性」。
"""

from __future__ import annotations

MIN_FANS_FOR_AUDIENCE = 100
SMALL_SAMPLE_TEXT = "粉丝还少，暂时看不出规律，开播几场后再看"
# Entries that state who the fans are (from the platform distribution or a guess on it).
AUDIENCE_SLOTS = frozenset({"demographics"})
# Program facts written from the distribution (portrait.metrics.audience_facts).
AUDIENCE_FACT_PREFIXES = ("m:audience_", "m:fans_topics", "m:fans_search", "m:fans_authors")


def _count(value):
    """A follower count: a non-negative whole number (``56`` or ``56.0``), or a digit string
    some sources pass through (Kuaishou ``"56"``); anything else (bool, ``"56.5"``, 「1.2万」)
    is unknown. The page (AudiencePanel.fanCount) reads counts the same way."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float):
        return int(value) if value.is_integer() and value >= 0 else None
    if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
        return int(value.strip())
    return None


def followers_of(persona, account=None):
    """The follower count to judge the sample by, or ``None`` when nobody knows it.

    The account's current count decides when it is known (an account past 100
    is no longer "too few", even if its stored portrait was made with the gated panel — that
    panel has no distribution, so the page asks to read again). Without it: the gated panel's
    marker, then the count the portrait recorded when it was made.
    """
    if account and _count((account or {}).get("followers")) is not None:
        return _count(account["followers"])
    persona = persona or {}
    panel = persona.get("audience_panel") or {}
    small = panel.get("small_sample") if isinstance(panel, dict) else None
    if isinstance(small, dict) and _count(small.get("followers")) is not None:
        return _count(small["followers"])
    metrics = ((persona.get("account_stage") or {}).get("metrics")) or {}
    return _count(metrics.get("followers"))


def too_few(followers):
    followers = _count(followers)
    return followers is not None and followers < MIN_FANS_FOR_AUDIENCE


def small_sample(persona, account=None):
    return too_few(followers_of(persona, account))


def gate_panel(panel, followers):
    """The audience panel with the distributions taken out when there are too few fans."""
    if not too_few(followers) or not isinstance(panel, dict):
        return panel
    return {
        **panel,
        "distributions": {},
        "interest_topics": [],
        "search_words": [],
        "interest_authors": [],
        "small_sample": {"followers": _count(followers), "min": MIN_FANS_FOR_AUDIENCE},
        "notice": SMALL_SAMPLE_TEXT,
    }


def audience_entry(entry):
    """Whether an entry is a conclusion about who the fans are, drawn from the fan statistics
    (the streamer's own words and what a live session saw in the room are kept)."""
    if entry.get("origin") in ("streamer", "live_session"):
        return False
    if entry.get("slot") in AUDIENCE_SLOTS:
        return True
    refs = entry.get("evidence_ids") or []
    return bool(refs) and all(str(ref).startswith(AUDIENCE_FACT_PREFIXES) for ref in refs)


def drop_audience_entries(entries):
    return [e for e in entries or [] if not audience_entry(e)]


def gate_persona(persona, account=None):
    """A copy of the persona without small-sample audience conclusions (unchanged otherwise)."""
    if not isinstance(persona, dict):
        return persona
    followers = followers_of(persona, account)
    if not too_few(followers):
        return persona
    out = dict(persona)
    if isinstance(persona.get("audience_panel"), dict):
        out["audience_panel"] = gate_panel(persona["audience_panel"], followers)
    if isinstance(persona.get("entries"), list):
        out["entries"] = drop_audience_entries(persona["entries"])
    if isinstance(persona.get("tags"), dict):
        out["tags"] = drop_audience_tags(persona["tags"])
    return out


def audience_tag(row):
    """A scored label worked out only from the fan statistics (e.g. crowd「31-40 岁」from
    m:audience_age); the streamer's own picks are never dropped."""
    if not isinstance(row, dict) or row.get("streamer"):
        return False
    refs = row.get("evidence_ids") or []
    return bool(refs) and all(str(ref).startswith(AUDIENCE_FACT_PREFIXES) for ref in refs)


def drop_audience_tags(tags):
    """``persona["tags"]`` (side -> field -> rows) without the fan-statistics labels."""
    out = {}
    for side, fields in (tags or {}).items():
        if not isinstance(fields, dict):
            out[side] = fields
            continue
        kept = {}
        for field, rows in fields.items():
            if isinstance(rows, list):
                rows = [row for row in rows if not audience_tag(row)]
                if not rows:
                    continue
            kept[field] = rows
        out[side] = kept
    return out
