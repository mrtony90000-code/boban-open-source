"""Conservative lexical enforcement of explicit taboo topics and fixed rules."""

import re

from .schema import BOUNDARY_SLOTS

SYSTEM_KEYWORDS = (
    "身份证",
    "手机号",
    "电话号码",
    "家庭住址",
    "真实姓名",
    "月收入",
    "年收入",
    "未成年人打赏",
    "裸聊",
    "约炮",
    "种族歧视",
    "煽动仇恨",
)


def taboo_keywords(entries):
    result = set(SYSTEM_KEYWORDS)
    for entry in entries:
        if entry.get("slot") not in BOUNDARY_SLOTS or entry.get("id", "").startswith("system-"):
            continue
        for part in re.split(r"[，,；;\n、。]", entry.get("value", "")):
            part = re.sub(
                r"^(?:请|不要|不允许|不许|禁止|避免|不能|不)(?:再|去)?(?:谈论|讨论|提及|提到|聊|谈|说|碰)?",
                "",
                part.strip(),
            )
            part = re.sub(r"(?:的话题|话题|相关内容|相关的内容)$", "", part).strip()
            if len(part) >= 2:
                result.add(part)
    return result


def violates(text, entries):
    return any(word in text for word in taboo_keywords(entries))
