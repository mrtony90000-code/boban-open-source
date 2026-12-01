"""Facts the program guarantees in a session plan; the model only writes the content.

- Activity blocks (PK / guest / 福袋) start exactly at the time the streamer said; the other
  blocks are laid out around them; the timeline is contiguous, non-overlapping, within length.
- The goal runs through the plan (plan.goal, mindset, gift guidance when it is 打赏).
- Penalties, taboos and key users only come from the conversation; guests are not key users.
"""

from __future__ import annotations

import re
from copy import deepcopy

from .prelive_ops import clock_minutes, low_mood, parse_minutes, planned_minutes, positive

ACTIVITIES = {  # role → (presence slot, time slot, default length, default title, node text)
    "pk": ("pk", "pk_time", 20, "PK", "PK 准备开打"),
    "guest": ("guests", "guest_time", 20, "嘉宾连麦", "嘉宾准备上麦"),
    "giveaway": ("giveaway", "giveaway_time", 5, "发平台福袋", "准备发平台福袋"),
}
DAY = 24 * 60
GOALS = (
    ("冲打赏", re.compile(r"打赏|礼物|榜|收益|收入|音浪|创收|赚|挣|变现|生活费|恰饭")),
    ("冲人气", re.compile(r"人气|热度|在线|上热门")),
    ("涨粉", re.compile(r"涨粉|关注|粉丝|吸粉|新朋友")),
    ("唠嗑放松", re.compile(r"唠嗑|放松|聊天|休闲|随便|轻松")),
)
# P-4: 目标是收入时，程序兜底的支持话术要能直接念、说清楚怎么支持（不只是“随缘自愿”）。
GIFT_LINES = (
    "喜欢今晚的就把小心心点起来，点满屏我挨个念名字谢谢大家～",
    "还没加团的宝宝点一下灯牌，加入粉丝团，以后开播第一时间找到我！",
    "今晚想冲一下榜，喜欢我的宝宝送个小礼物撑撑场子，每一份我都记着！",
    "刚刚送礼的宝宝太给力了，谢谢你！还有想上榜的宝宝，下一个就念你的名字～",
)
# A line that names a concrete way to support (not just "随缘、自愿").
SUPPORT = re.compile(r"小心心|灯牌|粉丝团|加团|礼物|上票|投票|上榜|冲榜|榜一|人气票|点赞|刷|送")
# Talking viewers out of spending works against a 收入 goal (decision ④: 不劝观众别花).
DISCOURAGE = re.compile(
    r"别花钱|不用花钱|不用送|不用刷|别刷|不要破费|别破费|省着点|不催|不比多少|不比较|不攀比|随缘|全凭自愿|不送也没关系"
)
MINOR_WORD = re.compile(r"未成年")
SMALL_ROOM = re.compile(r"人少|没人|冷场|新人|刚开播不久|紧张|尬")
NAME_CALL = re.compile(r"点名|叫出|昵称|名字|一个一个")
SMALL_ROOM_ADVICE = "人少正好一个个认识：有人进来就叫出昵称打招呼，每条弹幕都接住。"
PENALTY = re.compile(r"(?:输了|认罚|惩罚)")
ACTION = re.compile(r"(?:唱|跳|做|喝|吃|学|穿|喊|涂|戴|画|模仿)[^，。！!？?、\s]{0,4}")


NOT_GOAL = re.compile(r"(?:不为了?|不是为了?|不图|不求|不冲|不想|不要|不用)\s*$")


NOT_GOAL_AFTER = re.compile(r"^[^，,。；;]{0,2}(?:无所谓|不重要|不在乎|不管|随便|不强求)")


def goal_hit(pattern, text):
    """The first match of a goal word not said as a "no" ("不为赚钱" / "收入无所谓")."""
    for match in pattern.finditer(text):
        if NOT_GOAL.search(text[max(0, match.start() - 4) : match.start()]):
            continue
        if NOT_GOAL_AFTER.search(text[match.end() : match.end() + 8]):
            continue
        return match
    return None


def goal_labels(slots):
    """The goals the streamer picked (multi-select), in the order they said them."""
    text = str(slots.get("goal") or "")
    found = [(m.start(), label) for label, pattern in GOALS if (m := goal_hit(pattern, text))]
    return [label for _pos, label in sorted(found)]


# "涨粉500" / "涨500个粉" / "打赏破1万" / "在线200人": goal amounts the plan must keep.
GOAL_AMOUNT = re.compile(
    r"(?:涨粉|吸粉|加粉|粉丝|关注|打赏|音浪|礼物|人气|在线|热度|榜)"
    r"[^，,。；;！!？?、\s\d]{0,3}\d+(?:\.\d+)?\s*[万千wWkK]?[个位人]?(?:粉丝?|关注|音浪)?"
    r"|涨\s*\d+(?:\.\d+)?\s*[万千wWkK]?\s*个?(?:粉丝?|关注)"
)
GOAL_SPLIT = re.compile(r"[、,，;；/／+＋\s]|和|还有|以及")
GOAL_FILLER = re.compile(r"^(?:今天|今晚|本场|这场|目标|的|是|想|希望|争取|主要|就|[：:])+")


def goal_label(text):
    """The canonical goal a phrase is about ("涨500个粉" → 涨粉), or None."""
    text = str(text or "")
    if re.search(r"涨\s*\d", text) and re.search(r"粉|关注", text):
        return "涨粉"
    return next((label for label, pattern in GOALS if goal_hit(pattern, text)), None)


def goal_parts(text):
    """[(label, shown)] in the order said; a part with a number keeps it ("涨粉500")."""
    parts = []
    for item in GOAL_SPLIT.split(str(text or "")):
        item = GOAL_FILLER.sub("", item.strip())
        label = goal_label(item)
        if not label:
            continue
        amount = GOAL_AMOUNT.search(item)
        shown = amount.group(0).strip() if amount else label
        if any(label == old for old, _shown in parts):
            if amount:  # "涨粉、涨粉500": the one with the number wins
                parts = [(old, shown if old == label else s) for old, s in parts]
            continue
        parts.append((label, shown))
    return parts


def canonical_goal(slots):
    parts = goal_parts(slots.get("goal"))
    if parts:
        return "、".join(shown for _label, shown in parts)[:40]
    labels = goal_labels(slots)
    if labels:
        return "、".join(labels)
    return str(slots.get("goal") or "").strip()[:40] or None


GOAL_CLAUSE = re.compile(r"[。！？!?\n，,；;]")
PAST_CLAUSE = re.compile(r"昨天|昨晚|前天|上次|上回|上一场|上场|上周|之前|以前|那场|平时|一般|平均")


def keep_goal_amount(slots, transcript):
    """The model may shorten "涨粉500" to "涨粉": the number the streamer said is put back."""
    goal = str(slots.get("goal") or "").strip()
    if not goal or re.search(r"\d", goal):
        return slots
    said = {}
    # Clause by clause, skipping ones about the past: "昨天在线30人" or "上次涨粉500" are
    # statistics, not tonight's target.
    for clause in GOAL_CLAUSE.split(str(transcript or "")):
        if PAST_CLAUSE.search(clause):
            continue
        for match in GOAL_AMOUNT.finditer(clause):
            label = goal_label(match.group(0))
            if label:
                said[label] = match.group(0).strip()  # the latest number for a goal wins
    parts = goal_parts(goal)
    if not said or not any(label in said for label, _shown in parts):
        return slots
    shown = [said.get(label, s) for label, s in parts]
    return {**slots, "goal": "、".join(shown)[:300]}


def activity_offsets(slots):
    """Minutes after the start for each activity the streamer gave a time for."""
    start = clock_minutes(slots.get("start_time"))
    duration = planned_minutes(slots)
    offsets = {}
    for role, (presence, time_slot, *_rest) in ACTIVITIES.items():
        if not positive(slots.get(presence)):
            continue
        said = str(slots.get(time_slot) or "")
        offset = None
        # "开播1个小时后" / "开播后一小时" / "开播半小时" / "1小时后开打": a relative time
        relative = bool(re.search(r"开播|以后|之后|后开|小时后|分钟后", said)) and not re.search(
            r"\d\s*[点:：]|[一二两三四五六七八九十]点", said
        )
        minutes = (
            parse_minutes(re.sub(r"开播|以后|之后|后|开打|再|开始|左右|大概|(?<=\d)个", "", said))
            if relative
            else None
        )
        if minutes is not None and re.search(r"小时|分钟|分|钟", said):
            offset = minutes
        elif re.search(r"开播不久|一开播|刚开播", said):
            offset = 15
        elif role == "giveaway" and re.search(r"PK|pk|打完|赢了|输了", said) and "pk" in offsets:
            offset = offsets["pk"] + ACTIVITIES["pk"][2]
        elif (
            role == "giveaway"
            and re.search(r"合唱完|连麦完|嘉宾走|嘉宾后", said)
            and ("guest" in offsets)
        ):
            offset = offsets["guest"] + ACTIVITIES["guest"][2]
        elif re.search(r"开场", said):
            offset = 10
        elif re.search(r"快下播|收尾|最后", said):
            offset = max(0, duration - 15)
        elif re.search(r"中段|中间", said):
            offset = duration // 2
        else:
            clock = clock_minutes(said)
            if clock is not None and start is not None:
                offset = (clock - start) % DAY
                if offset >= duration:
                    # "12点" after an evening start means midnight; "9点" in a morning stream
                    for shift in (720, -720):
                        candidate = (clock + shift - start) % DAY
                        if candidate < duration:
                            offset = candidate
                            break
        if offset is not None and 0 <= offset < duration:
            offsets[role] = min(offset, max(0, duration - 1))
    return offsets


def pinned_blocks(slots):
    """[(role, start, end)] the program fixes, non-overlapping, inside the plan length."""
    duration = planned_minutes(slots)
    result = []
    for role, start in sorted(activity_offsets(slots).items(), key=lambda kv: kv[1]):
        length = ACTIVITIES[role][2]
        if result and start < result[-1][2]:
            # Both times were said: the later activity keeps its time, the earlier one is shorter.
            prev_role, prev_start, _prev_end = result[-1]
            if start > prev_start:
                result[-1] = (prev_role, prev_start, start)
            else:
                start = result[-1][2]
        end = min(start + length, duration)
        if end > start:
            result.append((role, start, end))
    return result


def _scaled(blocks, start, end):
    """Fit blocks (kept in order) exactly into [start, end), proportionally to their length."""
    space = end - start
    blocks = blocks[: max(1, space)]
    lengths = [max(1, b["end_min"] - b["start_min"]) for b in blocks]
    total = sum(lengths)
    cursor, out = start, []
    for index, (block, length) in enumerate(zip(blocks, lengths, strict=True)):
        size = end - cursor if index == len(blocks) - 1 else max(1, round(space * length / total))
        size = min(size, end - cursor - (len(blocks) - index - 1))
        out.append({**block, "start_min": cursor, "end_min": cursor + size})
        cursor += size
    return out


def pin_rhythm(plan, slots):
    """Pin activity blocks to the stated times and lay the model's other blocks around them."""
    issues = []
    duration = planned_minutes(slots)
    pins = pinned_blocks(slots)
    rhythm = sorted(plan.get("rhythm") or [], key=lambda r: r["start_min"])
    roles = {role for role, *_ in pins}
    content = {}
    for block in rhythm:
        if block["role"] in roles and block["role"] not in content:
            content[block["role"]] = block
    others = [b for b in rhythm if b["role"] not in roles]
    free, cursor = [], 0
    for _role, start, end in pins:
        if start > cursor:
            free.append((cursor, start))
        cursor = end
    if cursor < duration:
        free.append((cursor, duration))
    assigned = {i: [] for i in range(len(free))}
    for block in others:
        center = (block["start_min"] + block["end_min"]) / 2
        best = min(
            range(len(free)),
            key=lambda i: (
                0
                if free[i][0] <= center < free[i][1]
                else min(abs(center - free[i][0]), abs(center - free[i][1]))
            ),
            default=None,
        )
        if best is not None:
            assigned[best].append(block)
    laid = []
    for index, (start, end) in enumerate(free):
        blocks = assigned[index]
        if not blocks:
            last = index == len(free) - 1 and end == duration
            blocks = [
                {
                    "start_min": start,
                    "end_min": end,
                    "role": "closing" if last and end - start <= 20 else "chat",
                    "title": "感谢收尾" if last and end - start <= 20 else "聊天互动",
                    "goal": "",
                    "actions": [],
                }
            ]
        laid += [{**b, "pinned": False} for b in _scaled(blocks, start, end)]
    for role, start, end in pins:
        model = content.get(role)
        default_title = ACTIVITIES[role][3]
        if not model:
            issues.append({"kind": "rhythm", "where": default_title, "fix": "activity_added"})
        elif (model["start_min"], model["end_min"]) != (start, end):
            issues.append({"kind": "rhythm", "where": model.get("title"), "fix": "pinned"})
        laid.append(
            {
                "start_min": start,
                "end_min": end,
                "role": role,
                "title": (model or {}).get("title") or default_title,
                "goal": (model or {}).get("goal") or "",
                "actions": list((model or {}).get("actions") or []),
                "pinned": True,
            }
        )
    plan["rhythm"] = cap_rhythm(sorted(laid, key=lambda r: r["start_min"]))
    pin_nodes(plan, pins)
    return issues


MAX_BLOCKS, MAX_NODES = 12, 10


def cap_rhythm(rhythm):
    """Keep within the schema: merge the shortest unpinned block into its unpinned neighbour."""
    rhythm = [dict(b) for b in rhythm]
    while len(rhythm) > MAX_BLOCKS:
        candidates = [
            i
            for i in range(len(rhythm) - 1)
            if not rhythm[i].get("pinned") and not rhythm[i + 1].get("pinned")
        ]
        if not candidates:
            break
        i = min(candidates, key=lambda k: rhythm[k]["end_min"] - rhythm[k]["start_min"])
        merged = {**rhythm[i], "end_min": rhythm[i + 1]["end_min"]}
        merged["actions"] = (rhythm[i].get("actions", []) + rhythm[i + 1].get("actions", []))[:6]
        rhythm[i : i + 2] = [merged]
    return rhythm


def pin_nodes(plan, pins):
    reminders = plan.setdefault("reminders", {"key_users": [], "taboos": [], "nodes": []})
    nodes = [n for n in reminders.get("nodes") or [] if n.get("kind") not in {r for r, *_ in pins}]
    by_kind = {}
    for node in reminders.get("nodes") or []:
        by_kind.setdefault(node.get("kind"), node)
    for role, start, _end in pins:
        node = by_kind.get(role) or {"kind": role, "text": ACTIVITIES[role][4]}
        nodes.append({**node, "kind": role, "at_min": start})
    pinned_kinds = {r for r, *_ in pins}
    keep = [n for n in nodes if n["kind"] in pinned_kinds]
    others = sorted((n for n in nodes if n["kind"] not in pinned_kinds), key=lambda n: n["at_min"])
    nodes = keep + others[: max(0, MAX_NODES - len(keep))]
    reminders["nodes"] = sorted(nodes, key=lambda n: n["at_min"])


def timeline_check(plan, slots):
    """Problems that break the go-live bar: [] means every stated time is honoured."""
    problems = []
    duration = planned_minutes(slots)
    rhythm = sorted(plan.get("rhythm") or [], key=lambda r: r["start_min"])
    cursor = 0
    for block in rhythm:
        if block["start_min"] != cursor:
            problems.append(f"gap_or_overlap_at_{block['start_min']}")
        if block["end_min"] <= block["start_min"]:
            problems.append(f"empty_block_{block.get('title')}")
        cursor = block["end_min"]
    if rhythm and cursor != duration:
        problems.append(f"ends_at_{cursor}_not_{duration}")
    nodes = (plan.get("reminders") or {}).get("nodes") or []
    for role, start, _end in pinned_blocks(slots):
        if not any(b["role"] == role and b["start_min"] == start for b in rhythm):
            problems.append(f"{role}_block_not_at_{start}")
        if not any(n.get("kind") == role and n.get("at_min") == start for n in nodes):
            problems.append(f"{role}_node_not_at_{start}")
    return problems


def enforce_goal(plan, slots, keep=()):
    issues = []
    goal = canonical_goal(slots)
    if not goal:
        return issues
    plan["goal"] = goal
    labels = goal_labels(slots)
    mindset = plan.setdefault("mindset", {"mode": "steady", "advice": [], "relief_lines": []})
    wanted = (
        "soothe"
        if low_mood(slots)
        else "push"
        if {"冲打赏", "冲人气"} & set(labels)
        else "steady"
        if labels == ["唠嗑放松"]
        else mindset.get("mode") or "steady"
    )
    if mindset.get("mode") != wanted:
        issues.append({"kind": "goal", "fix": f"mindset_{wanted}"})
        mindset["mode"] = wanted
    scripts = plan.setdefault("scripts", {})
    if "冲打赏" in labels:
        # P-4: the plan helps the streamer earn — at least three lines that say how to support,
        # first in the list (the minors line is added after them, never in their place).
        keep = set(keep or ())
        current = list(scripts.get("guide_follow_gift") or [])
        if current and all(line in keep for line in current):
            return issues  # the streamer wrote these lines by hand: theirs, untouched
        lines = []
        for line in current:
            if DISCOURAGE.search(line) and not MINOR_WORD.search(line) and line not in keep:
                issues.append({"kind": "goal", "fix": "discouraging_gift_line_removed"})
                continue
            lines.append(line)
        support = [x for x in lines if SUPPORT.search(x) and not MINOR_WORD.search(x)]
        for line in GIFT_LINES:
            if len(support) >= 3:
                break
            if line not in lines:
                support.append(line)
                issues.append({"kind": "goal", "fix": "gift_line_added"})
        others = [x for x in lines if x not in support]
        scripts["guide_follow_gift"] = (support + others)[:5]
    return issues


def anti_invention(plan, slots, transcript):
    issues = []
    reminders = plan.setdefault("reminders", {"key_users": [], "taboos": [], "nodes": []})
    from .prelive_ops_plan import taboo_key

    said = transcript.lower()
    kept = []
    for taboo in reminders.get("taboos") or []:
        key = taboo_key(taboo)
        if key and (key.lower() in said or key in str(slots.get("taboos") or "")):
            kept.append(taboo)
        else:
            issues.append({"kind": "invented", "where": "taboos", "name": taboo})
    reminders["taboos"] = kept
    guests = " ".join(str(slots.get(k) or "") for k in ("guests", "guest_who"))
    users = []
    for user in reminders.get("key_users") or []:
        name = str(user.get("nickname") or "")
        if len(name) >= 2 and name in guests and name not in str(slots.get("key_users") or ""):
            issues.append({"kind": "invented", "where": "key_users", "name": name, "fix": "guest"})
            continue
        users.append(user)
    reminders["key_users"] = users
    scripts = plan.setdefault("scripts", {})
    for kind in ("pk_vote", "opening", "hooks", "closing"):
        lines = []
        for line in scripts.get(kind) or []:
            match = PENALTY.search(line)
            actions = ACTION.findall(line[match.end() :]) if match else []
            if any(a[:2] not in said for a in actions):
                issues.append({"kind": "invented", "where": f"scripts.{kind}", "name": "penalty"})
                continue
            lines.append(line)
        scripts[kind] = lines
    return issues


def small_room(plan, slots):
    text = " ".join(str(slots.get(k) or "") for k in ("mood", "worries", "topics", "goal"))
    if not SMALL_ROOM.search(text):
        return []
    mindset = plan.setdefault("mindset", {"mode": "soothe", "advice": [], "relief_lines": []})
    if any(NAME_CALL.search(x) for x in mindset.get("advice") or []):
        return []
    mindset["advice"] = [SMALL_ROOM_ADVICE, *(mindset.get("advice") or [])][:5]
    for block in plan.get("rhythm") or []:
        if block["role"] in {"welcome", "chat"}:
            block["actions"] = ["有人进来就叫出昵称打招呼", *block.get("actions", [])][:6]
            break
    return [{"kind": "tactic", "fix": "small_room_name_call"}]


def apply(plan, slots, transcript, keep=()):
    """All program guarantees, in order. Returns issues."""
    plan = plan if isinstance(plan, dict) else {}
    issues = []
    issues += pin_rhythm(plan, slots)
    issues += enforce_goal(plan, slots, keep)
    issues += anti_invention(plan, slots, transcript)
    issues += small_room(plan, slots)
    return issues


def moved_activity_times(old_plan, new_plan, slots):
    """Hand-moved PK / guest / 福袋 blocks update the stated time slot (returns new slots)."""
    from .prelive_ops_plan import clock_text

    result = dict(slots)
    start = clock_minutes(slots.get("start_time"))
    for role, (_presence, time_slot, *_rest) in ACTIVITIES.items():
        old = next((b for b in (old_plan or {}).get("rhythm") or [] if b.get("role") == role), None)
        new = next((b for b in (new_plan or {}).get("rhythm") or [] if b.get("role") == role), None)
        if old and new and old.get("pinned") and new["start_min"] != old["start_min"]:
            if start is not None:
                minutes = (start + new["start_min"]) % DAY
                # "上午" keeps the evening bias of clock_minutes from moving a morning time
                result[time_slot] = ("上午" if minutes < 720 else "") + clock_text(minutes)
            else:
                result[time_slot] = f"开播{new['start_min']}分钟后"
    return result


def pinned_for_model(slots):
    return [
        {"role": role, "start_min": start, "end_min": end}
        for role, start, end in pinned_blocks(deepcopy(slots))
    ]
