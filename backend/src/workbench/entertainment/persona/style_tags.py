"""Streamer style tags: the closed library the streamer picks from.

The library lives in the knowledge base (`_后台/风格标签.json`) so operations can read and
review it next to KB2-028. Picks are stored as ``tag_overrides["host_style"]`` through the normal
persona save; only the streamer (page or assistant) sets them, never the synthesis model.
Each tag maps to one of the 8 core styles (`taglib.STYLES`) or none, to one of KB2-028's six
styles, and carries a one-line voice note for advice wording.
"""

import json
from pathlib import Path

FIELD = "host_style"
TITLE = "风格标签"
LIBRARY_PATH = (
    Path(__file__).resolve().parents[5]
    / "knowledge"
    / "entertainment-v2"
    / "_后台"
    / "风格标签.json"
)
KB_STYLES = ("甜美型", "搞笑型", "御姐型", "大叔型", "才艺型", "情感型")


def _load(path=LIBRARY_PATH):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    limit = data["limit"]
    if not isinstance(limit, int) or not 1 <= limit <= 8:
        raise ValueError("style_tags_limit")
    groups, rows = [], {}
    for group in data["groups"]:
        if not (isinstance(group.get("key"), str) and isinstance(group.get("title"), str)):
            raise ValueError("style_tags_group")
        tags = []
        for row in group["tags"]:
            tag = row["tag"]
            if not isinstance(tag, str) or not 1 <= len(tag) <= 8 or tag in rows:
                raise ValueError("style_tags_tag")
            # core_style must name one of taglib.STYLES (checked by tests; no import here so
            # taglib can build its field table from this module).
            if row.get("core_style") is not None and not isinstance(row["core_style"], str):
                raise ValueError("style_tags_core_style")
            if row.get("kb_style") not in KB_STYLES:
                raise ValueError("style_tags_kb_style")
            voice = row.get("voice")
            if not isinstance(voice, str) or not 4 <= len(voice) <= 60:
                raise ValueError("style_tags_voice")
            rows[tag] = {
                "tag": tag,
                "group": group["key"],
                "core_style": row.get("core_style"),
                "kb_style": row["kb_style"],
                "voice": voice,
            }
            tags.append(tag)
        if not tags:
            raise ValueError("style_tags_group_empty")
        groups.append(
            {
                "key": group["key"],
                "title": group["title"],
                "hint": group.get("hint", ""),
                "tags": tags,
            }
        )
    return limit, tuple(groups), rows


try:
    LIMIT, GROUPS, ROWS = _load()
    LOAD_ERROR = None
except (OSError, KeyError, TypeError, ValueError) as exc:
    # A missing or broken library only disables style picks; the persona keeps working.
    LIMIT, GROUPS, ROWS = 5, (), {}
    LOAD_ERROR = type(exc).__name__
TAGS = tuple(ROWS)


def guide(tags):
    """Picked tags (library order kept as given) → [{tag, group, core_style, kb_style, voice}]."""
    return [dict(ROWS[t]) for t in dict.fromkeys(tags or ()) if t in ROWS]


def picks(persona):
    """The streamer's own style picks on a persona document."""
    overrides = (persona if isinstance(persona, dict) else {}).get("tag_overrides")
    value = overrides.get(FIELD) if isinstance(overrides, dict) else None
    return [t for t in value if isinstance(t, str)] if isinstance(value, list) else []


def library_view():
    return {"limit": LIMIT, "groups": [dict(g, tags=list(g["tags"])) for g in GROUPS]}
