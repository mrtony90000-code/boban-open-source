"""Guild / multi-host room accounts (先识别账号类型并标注).

A room run by a guild where several hosts take turns (多人厅、点唱厅、轮麦) is not one person:
the portrait must describe the room, not invent a single streamer. Program-side keyword
detection only; nothing is inferred about which host is speaking.

Many solo streamers are signed to a guild (“XX公会签约主播”) or invite viewers “上麦”: those
words alone never make an account a room. Only room words decide; the streamer can always
correct the result (persona.account_type_override).
"""

import re

# Room words: each alone marks a room account (in the nickname, the bio or ≥2 works).
STRONG = re.compile(
    r"多人厅|系列厅|点唱厅|娱乐厅|情感厅|交友厅|电台厅|轮麦|麦序|"
    r"厅主(?!持)|厅管|厅长|招募主播|招主播|主播招募|主持轮班"
)
# Supporting words: listed as signals, never decisive on their own.
WEAK = re.compile(r"公会|签约主播|上麦|家族|团队|工作室")
# A nickname ending in 厅 (示例厅) unless it names an ordinary place.
PLACE = ("客厅", "餐厅", "展厅", "大厅", "宴会厅", "咖啡厅", "营业厅", "歌厅", "舞厅", "音乐厅")
TRAIL = re.compile(r"[\s\W_]+$", re.UNICODE)


def _hall_name(nickname):
    name = TRAIL.sub("", nickname)
    return name.endswith("厅") and not name.endswith(PLACE)


def detect(account, evidence=()):
    """{"kind": "group"|"personal", "label", "signals", "source"} from nickname, bio and works."""
    account = account or {}
    override = account.get("account_type_override")
    nickname = str(account.get("nickname") or "")
    bio = str(account.get("bio") or "")
    signals = []
    if _hall_name(nickname) or STRONG.search(nickname):
        signals.append("昵称：" + nickname[:30])
    hit = STRONG.search(bio)
    if hit:
        signals.append("简介提到「" + hit.group(0) + "」")
    work_hits = []
    for e in evidence or ():
        if e.get("kind") != "work":
            continue
        found = STRONG.search(str(e.get("text") or ""))
        if found:
            work_hits.append(found.group(0))
    if len(work_hits) >= 2:
        signals.append(f"{len(work_hits)}条作品提到「{work_hits[0]}」")
    group = bool(signals)
    weak = WEAK.search(nickname + " " + bio)
    if group and weak:
        signals.append("账号名或简介提到「" + weak.group(0) + "」")
    if override in ("group", "personal"):
        group = override == "group"
        signals = ["主播本人设置"] + signals
    return {
        "kind": "group" if group else "personal",
        "label": "多人厅 / 公会账号" if group else "个人主播",
        "signals": signals[:4] if group else [],
        "source": "streamer" if override in ("group", "personal") else "program",
    }
