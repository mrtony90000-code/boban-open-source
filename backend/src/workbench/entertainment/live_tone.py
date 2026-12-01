"""本场味道：主播点了主卡「更撩／更逗」后，本场后面的建议卡都按这个味道出，
并记进这个账号的偏好，下一场开播自动沿用；「改回默认」同时清掉本场味道和账号偏好。

- 本场味道 = 本场最后一次「更撩／更逗」（kind=flavor）或「改回默认」（kind=tone）操作；
  本场还没点过时用开播时从账号偏好带进来的 ``flavor_initial``。后点的覆盖先点的。
- 账号偏好存在 documents 表 ``kind='account-preferences'``、id 是账号键（payload 也带
  account_id），所以「移除这个账号」和「一键初始化」随账号的其它文档一起处理。
  ``flavor_preference = {flavor, set_at, session_id}``；改回默认时置为 None。
- 旧数据没有偏好时按默认（无味道）。系统帮找的账号同样处理。
"""

from __future__ import annotations

import json

from .store import encode, next_revision, now

FLAVORS = ("flirt", "tease")
KIND = "account-preferences"


def clean(value):
    return value if value in FLAVORS else None


def read_preference(db, owner, account):
    """The account's saved flavor preference ({flavor, set_at, session_id}) or None."""
    try:
        row = db.execute(
            "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
            (owner, KIND, account),
        ).fetchone()
    except Exception:  # noqa: BLE001 - no documents table in a bare test store: default
        return None
    if not row:
        return None
    try:
        pref = (json.loads(row[0]) or {}).get("flavor_preference")
    except (TypeError, ValueError):
        return None
    if not isinstance(pref, dict) or not clean(pref.get("flavor")):
        return None
    return pref


def initial_flavor(store, owner, account):
    """The flavor a new session of this account starts with (None = default)."""
    with store.connection() as db:
        pref = read_preference(db, owner, account)
    return pref["flavor"] if pref else None


def write_preference(db, owner, account, flavor, session_id):
    """Inside the caller's write transaction: save (or clear, flavor=None) the preference."""
    row = db.execute(
        "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
        (owner, KIND, account),
    ).fetchone()
    try:
        old = json.loads(row[0]) if row else {}
    except (TypeError, ValueError):
        old = {}
    if not isinstance(old, dict):
        old = {}  # a broken row never blocks the tap; it is rewritten whole
    revision = old.get("revision") if isinstance(old.get("revision"), int) else 0
    if old.get("flavor_preference") is None and flavor is None:
        return  # nothing saved, nothing to clear
    value = {
        **old,
        "account_id": account,
        "flavor_preference": (
            {"flavor": flavor, "set_at": now(), "session_id": session_id} if flavor else None
        ),
    }
    value["revision"] = next_revision(db, owner, KIND, account, revision)
    value["updated_at"] = now()
    db.execute(
        "INSERT INTO documents VALUES (?,?,?,?) ON CONFLICT(owner,kind,id) "
        "DO UPDATE SET payload=excluded.payload",
        (owner, KIND, account, encode(value)),
    )
    db.execute(
        "INSERT INTO revisions VALUES (?,?,?,?,?)",
        (owner, KIND, account, value["revision"], encode(value)),
    )


def session_flavor(items, initial):
    """(flavor or None, source) of a session from its operator actions in order: the last
    「更撩／更逗」 or 「改回默认」 wins; none yet → the flavor carried in at the start."""
    for item in reversed(items):
        if item.get("kind") == "flavor":
            return clean(item.get("flavor")), "tap"
        if item.get("kind") == "tone":
            flavor = clean(item.get("tone"))
            return flavor, "tap" if flavor else "reset"
    flavor = clean(initial)
    return flavor, "carried" if flavor else None


# 整场基调（出卡材料 ``session_tone``）：口径同 advice_v2.FLAVOR_NOTES，但写成整场的底色，
# 不是这一句的改写指令；不越过平台红线和硬约束，观众开黄腔照样不接。
TONE_NOTES = {
    "flirt": (
        "本场基调「更撩」（主播自己选的）：整场说话带点撩，土味情话、推拉、夸具体的点、留一点想象"
        "空间，让被点到的人心里一动；不必每句都用力，自然带出来就行。不露骨、不低俗、不说身体；"
        "撩的话不拿礼物换关系（不说「送了就是我的人」这类），不约私下联系、见面；感谢礼物、要礼物"
        "照常。观众开黄腔照样不接。"
    ),
    "tease": (
        "本场基调「更逗」（主播自己选的）：整场说话更好笑一点，自嘲、夸张、反差、接梗、轻轻调侃；"
        "不必每句都抖包袱，自然带出来就行。不贬低观众，不拿外貌身材开玩笑。"
    ),
}


def tone_note(flavor):
    return TONE_NOTES.get(flavor)
