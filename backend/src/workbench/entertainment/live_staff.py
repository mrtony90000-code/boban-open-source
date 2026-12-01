"""自己人 / 迎宾号 / 场控 recognition and repeated-question folding (C5 / T4).

Roles carried on each live event as ``viewer_role`` (None for an ordinary viewer):
- ``insider``  自己人: marked by the streamer (manual, remembered per account across
  sessions), or the bio @-mentions this viewer ("合作找@小鱼(负责人)" → 小鱼).
- ``admin`` 场控/房管: the platform marks the user as a room admin in the frame;
  an admin who is an old fan (粉丝团 ≥10 or 财富 ≥15) is an ordinary viewer marked
  ``platform_admin`` (shown as 「管理员」 on the card), unless the name says 场控/迎宾.
- ``greeter``  迎宾号: one account posting ≥3 welcome templates ("@某某 欢迎🎉",
  "欢迎来到直播间") within 5 minutes; from the third one on, for the rest of the session.

Messages from any of these are background: they should not trigger advice, count as
an unanswered question or rank as a top viewer (``is_background``). Questions asked with
the same words within 3 minutes are one question (``duplicate_of`` / ``group_questions``).
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from .advice_r5 import veteran

ROLES = ("insider", "admin", "greeter")
ROLE_LABELS = {"insider": "自己人", "admin": "场控", "greeter": "迎宾"}
GREETER_COUNT = 3
GREETER_WINDOW = 300
DUPLICATE_WINDOW = 180
MAX_INSIDERS = 500
MAX_RECENT_TEXTS = 400
KIND = "audience-insiders"

# "@某某 欢迎🎉" / "@某某 欢迎来到直播间" / "欢迎大家走进御姐…" / "欢迎新进来的宝宝"
_WELCOME = re.compile(
    r"^\s*@\S{0,30}\s*欢迎|欢迎.{0,12}(?:来到|走进|光临)|"
    r"欢迎(?:大家|各位|新进|新来|新朋友|家人们)"
)
# A viewer asking to be welcomed ("主播欢迎一下我", "求欢迎") is not a greeter.
_ASKING = re.compile(r"欢迎(?:一下|下)?我(?!们)|我(?!们).{0,2}欢迎|求.{0,3}欢迎")
# Zero-width, bidi and BOM marks Douyin and phone keyboards put around names.
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_MENTION = re.compile(
    "@([^\\s@()（）\\[\\]【】<>《》「」,，、.。:：;；!！?？/|｜~～·•…\"'“”‘’]{1,30})"
)
_STRIP_MENTION = re.compile("@[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]?\\S{0,30}")
_STICKER = re.compile(r"\[[^\]]{1,8}\]")


# F8: a nickname that says 场控 / 房管 / 迎宾 / 管理员 is staff by default;
# the streamer can unmark it (an ``insider: false`` mark wins).
_STAFF_NAME = re.compile(r"场控|房管|迎宾|管理员|超管|直播间管理|^管理|管理$")


def name_role(nickname):
    """Role a nickname announces ("%场控" → admin, "迎宾小助手" → greeter), else None."""
    name = _plain_name(nickname)
    match = _STAFF_NAME.search(name)
    if not match:
        return None
    return "greeter" if match.group(0) == "迎宾" else "admin"


def is_welcome(text):
    value = str(text or "")
    return bool(_WELCOME.search(value)) and not _ASKING.search(_STRIP_MENTION.sub("", value))


def bio_names(bio):
    """Names @-mentioned in the account bio, e.g. "合作找@小鱼(负责人)" → ["小鱼"]."""
    names = []
    # A zero-width space ends a name; other invisible marks are dropped.
    for match in _MENTION.finditer(_INVISIBLE.sub("", str(bio or "").replace("\u200b", " "))):
        name = match.group(1).strip()
        if len(name) >= 2 and name not in names:
            names.append(name)
    return names[:20]


def _plain_name(nickname):
    return re.sub(r"\s", "", _INVISIBLE.sub("", str(nickname or "")))


def bio_match(nickname, names):
    """The viewer's nickname starts with a bio-mentioned name (≥2 chars)."""
    plain = _plain_name(nickname)
    return bool(plain) and any(plain.startswith(name) for name in names if len(name) >= 2)


def question_key(text):
    """Comparable form of a question: no @mentions, stickers, spaces, punctuation or case.

    Only question-like lines count ("666", "扣1" and cheers are never folded)."""
    from .live_audience import is_question

    if not is_question(_STRIP_MENTION.sub("", str(text or ""))):
        return None
    value = _STICKER.sub("", _STRIP_MENTION.sub("", str(text or "")))
    value = "".join(
        ch
        for ch in unicodedata.normalize("NFKC", value).lower()
        if unicodedata.category(ch)[0] in "LN"
    )
    return value if len(value) >= 2 else None


def _seconds(later, earlier):
    try:
        return (datetime.fromisoformat(later) - datetime.fromisoformat(earlier)).total_seconds()
    except (TypeError, ValueError):
        return None


def is_background(event, roles=None):
    """Staff/insider traffic: context only, never an advice trigger, unanswered question
    or top viewer. Duplicates are separate (``duplicate_of``).

    ``roles``: optional {author_id: role} from ``session_roles`` / the live view, which also
    covers a greeter's first welcomes stored before the third one revealed the pattern."""
    if not isinstance(event, dict):
        return False
    if event.get("viewer_role") in ROLES:
        return True
    return bool(roles) and roles.get(str(event.get("author_id") or "")) in ROLES


def session_roles(events, insiders=None):
    """{author_id: role} for a whole stored session, judged with hindsight (for review).

    Uses roles already stamped on events, manual marks / bio names from ``insiders``
    (``Insiders.read``), and the welcome-template rule over the full session."""
    out, welcomes = {}, {}
    names = (insiders or {}).get("bio_names") or []
    marks = (insiders or {}).get("items") or {}
    for event in events:
        aid = str(event.get("author_id") or "")
        if not aid or aid == "111111":
            continue
        if event.get("viewer_role") in ROLES:
            out.setdefault(aid, event["viewer_role"])
        elif names and bio_match(event.get("nickname"), names):
            out.setdefault(aid, "insider")
        elif name_role(event.get("nickname")):
            out.setdefault(aid, name_role(event.get("nickname")))
        if event.get("kind") == "chat" and is_welcome(event.get("text")):
            at = event.get("received_at")
            times = [t for t in welcomes.get(aid, []) if (_seconds(at, t) or 0) < GREETER_WINDOW]
            times.append(at)
            welcomes[aid] = times
            if len(times) >= GREETER_COUNT:
                out.setdefault(aid, "greeter")
    for aid, mark in marks.items():
        if mark.get("insider") is False:
            out.pop(aid, None)
        elif mark.get("insider", True):
            out[aid] = "insider"
    return out


# ---- per-session tracking (kept inside the live-audience ledger) -------------------------


def track(ledger, event):
    """Update welcome counters and recent chat texts in ``ledger`` (mutates, returns it).

    Called from live_audience.observe for every stored event."""
    if event.get("kind") != "chat":
        return ledger
    at = event.get("received_at")
    aid = event.get("author_id")
    staff = ledger.setdefault("staff", {})
    if aid and str(aid) != "111111":
        row = staff.get(aid) or {}
        # Only session facts are kept here; manual marks live in the insiders document.
        if event.get("viewer_role") == "admin":
            row["admin"] = True
        elif event.get("platform_admin"):
            row["admin_veteran"] = True
            row.pop("admin", None)  # an earlier frame without levels said 场控
        elif event.get("viewer_role") == "insider":
            row["insider_seen"] = True
        elif event.get("viewer_role") == "greeter":
            row["role"] = "greeter"
        if is_welcome(event.get("text")):
            times = [t for t in row.get("welcomes", []) if (_seconds(at, t) or 0) < GREETER_WINDOW]
            times.append(at)
            row["welcomes"] = times[-GREETER_COUNT:]
            if len(times) >= GREETER_COUNT:
                row["role"] = "greeter"
        if row:
            staff[aid] = row
            if len(staff) > 3000:
                staff.pop(next(iter(staff)))
    key = question_key(event.get("text"))
    # Only an ordinary viewer's question can be the one a later duplicate points at.
    if key and not event.get("duplicate_of") and event.get("viewer_role") not in ROLES:
        recent = ledger.setdefault("recent_texts", {})
        recent[key] = {"at": at, "id": event.get("id"), "seq": event.get("seq")}
        if len(recent) > MAX_RECENT_TEXTS:
            for old in sorted(recent, key=lambda k: str(recent[k].get("at")))[
                : len(recent) - MAX_RECENT_TEXTS
            ]:
                recent.pop(old, None)
    return ledger


def annotate(item, ledger, insiders, *, at):
    """Set ``viewer_role`` / ``duplicate_of`` on an event about to be stored.

    ``ledger``: the session's live-audience ledger (before this event).
    ``insiders``: the account's insider document (``Insiders.read``).
    """
    # Roles come only from here; never trust one carried in by the provider.
    item.pop("viewer_role", None)
    item.pop("duplicate_of", None)
    item.pop("platform_admin", None)
    aid = item.get("author_id")
    role = None
    if aid and str(aid) != "111111":
        marks = (insiders or {}).get("items", {})
        mark = marks.get(str(aid))
        staff = ((ledger or {}).get("staff") or {}).get(str(aid)) or {}
        if mark and mark.get("insider") is False:
            role = None  # the streamer said this viewer is not one of theirs
        elif mark and mark.get("insider", True):
            role = "insider"
        elif (
            (item.get("room_admin") is True or staff.get("admin_veteran"))
            and (staff.get("admin_veteran") or veteran(item))
            and not name_role(item.get("nickname"))
            and not bio_match(item.get("nickname"), (insiders or {}).get("bio_names", []))
            and staff.get("role") != "greeter"
            and not (item.get("kind") == "chat" and is_welcome(item.get("text")))
        ):
            # D3: a platform admin who is an old fan (粉丝团 ≥10 / 财富 ≥15) is
            # answered like any viewer; a staff-sounding name (场控/迎宾) or one the bio
            # @-mentions (the room's own team) stays staff.
            item["platform_admin"] = True
        elif item.get("room_admin") is True or staff.get("admin"):
            role = "admin"
        elif name_role(item.get("nickname")):
            role = name_role(item.get("nickname"))
        elif staff.get("role") == "greeter":
            role = "greeter"
        elif bio_match(item.get("nickname"), (insiders or {}).get("bio_names", [])):
            role = "insider"  # judged afresh each session; never stored as a mark
        elif item.get("kind") == "chat" and is_welcome(item.get("text")):
            times = [
                t for t in staff.get("welcomes", []) if (_seconds(at, t) or 0) < GREETER_WINDOW
            ]
            if len(times) + 1 >= GREETER_COUNT:
                role = "greeter"
    elif name_role(item.get("nickname")):
        role = name_role(item.get("nickname"))  # masked id: no marks, the name still says staff
    if role:
        item["viewer_role"] = role
    item.pop("room_admin", None)
    if item.get("kind") == "chat":
        key = question_key(item.get("text"))
        prior = ((ledger or {}).get("recent_texts") or {}).get(key) if key else None
        gap = _seconds(at, prior.get("at")) if prior else None
        if prior and gap is not None and 0 <= gap < DUPLICATE_WINDOW and prior.get("id"):
            item["duplicate_of"] = prior["id"]
    return item


def roles(ledger, insiders=None):
    """{author_id: role} known so far this session (for the live view)."""
    out = {}
    for aid, row in ((ledger or {}).get("staff") or {}).items():
        if row.get("admin") and not row.get("admin_veteran"):
            out[aid] = "admin"
        elif row.get("role") == "greeter":
            out[aid] = "greeter"
        elif row.get("insider_seen"):
            out[aid] = "insider"
    for aid, mark in ((insiders or {}).get("items") or {}).items():
        if mark.get("insider") is False:
            out.pop(aid, None)
        elif mark.get("insider", True):
            out[aid] = "insider"
    return out


def group_questions(events, *, window=DUPLICATE_WINDOW):
    """Fold the same question asked by several viewers within ``window`` seconds.

    Returns [{text, key, event_id, at, askers: [nickname...], author_ids, count}] in time
    order; background (staff) events are skipped. Display as "小鱼在吗 等 2 人问".
    """
    groups, open_by_key = [], {}
    for event in events:
        if event.get("kind") != "chat" or is_background(event):
            continue
        key = question_key(event.get("text"))
        if not key:
            continue
        at = event.get("received_at")
        group = open_by_key.get(key)
        # Anchored on the first ask, like duplicate_of: a chain does not stretch it.
        gap = _seconds(at, group["at"]) if group else None
        if group is None or gap is None or gap >= window:
            group = {
                "text": event.get("text"),
                "key": key,
                "event_id": event.get("id"),
                "at": at,
                "last_at": at,
                "askers": [],
                "author_ids": [],
                "count": 0,
            }
            groups.append(group)
            open_by_key[key] = group
        group["last_at"] = at
        group["count"] += 1
        name = event.get("nickname")
        aid = event.get("author_id")
        if aid and aid in group["author_ids"]:
            continue
        if aid:
            group["author_ids"].append(aid)
        if name and name not in group["askers"]:
            group["askers"].append(name)
    for group in groups:
        group.pop("last_at", None)
        people = max(len(group["author_ids"]), len(group["askers"]), 1)
        first = group["askers"][0] if group["askers"] else "观众"
        group["label"] = first if people == 1 else f"{first} 等 {people} 人问"
    return groups


# ---- per-account insider marks (cross-session) -------------------------------------------


class Insiders:
    """自己人 marks per (owner, account): manual marks plus bio-derived names."""

    def __init__(self, store):
        self.store = store

    def read(self, owner, account_id):
        value = self.store.get(owner, KIND, account_id) or {}
        items = value.get("items") if isinstance(value.get("items"), dict) else {}
        # Always from the current bio, so an edited bio takes effect.
        account = self.store.get(owner, "account", account_id) or {}
        names = bio_names(account.get("bio"))
        return {"items": items, "bio_names": names, "revision": value.get("revision", 0)}

    def public(self, owner, account_id):
        value = self.read(owner, account_id)
        items = [
            {
                "author_id": aid,
                "nickname": mark.get("nickname"),
                "source": mark.get("source", "manual"),
                "marked_at": mark.get("marked_at"),
            }
            for aid, mark in value["items"].items()
            if mark.get("insider", True) is True
        ]
        items.sort(key=lambda row: str(row.get("marked_at") or ""))
        return {"items": items, "bio_names": value["bio_names"]}

    def mark(self, owner, account_id, author_id, *, insider, nickname=None, source="manual"):
        from .store import now

        author_id = str(author_id or "").strip()
        if not re.fullmatch(r"[0-9]{1,24}", author_id) or author_id == "111111":
            raise ValueError("insider_author_invalid")
        if self.store.get(owner, "account", account_id) is None:
            raise LookupError("account_not_found")
        current = self.read(owner, account_id)
        items = dict(current["items"])
        if insider:
            marked = sum(1 for mark in items.values() if mark.get("insider") is not False)
            if not (items.get(author_id) or {}).get("insider", False) and marked >= MAX_INSIDERS:
                raise ValueError("insider_limit")
            items[author_id] = {
                "insider": True,
                "nickname": (str(nickname).strip()[:80] or None)
                if nickname
                else (items.get(author_id) or {}).get("nickname"),
                "source": source,
                "marked_at": now(),
            }
        else:
            # Kept as an explicit "not 自己人" so a bio match or greeter guess cannot re-add it.
            unmarks = [k for k, v in items.items() if v.get("insider") is False and k != author_id]
            for old in sorted(unmarks, key=lambda k: str(items[k].get("marked_at")))[
                : max(0, len(unmarks) + 1 - MAX_INSIDERS)
            ]:
                items.pop(old)  # keep at most 500 "not 自己人" entries, oldest dropped
            items[author_id] = {
                "insider": False,
                "nickname": (items.get(author_id) or {}).get("nickname"),
                "source": source,
                "marked_at": now(),
            }
        self.store.put(owner, KIND, account_id, {"items": items})
        return self.public(owner, account_id)
