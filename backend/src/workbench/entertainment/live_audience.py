"""Observed audience per session, plus hashed cross-session familiarity; no inferred wealth."""

import hashlib
import re
import threading
import time
from copy import deepcopy
from datetime import datetime

from .live_wire import pay_grade_of

# 四层：路人 / 普通粉丝 / 核心铁粉·高等级粉丝团 / 打赏用户。
LAYERS = ("路人", "普通粉丝", "核心铁粉", "打赏用户")
GIFT_TIERS = (("大", 200), ("中", 10), ("小", 0))  # diamonds per gift group
CORE_FANCLUB_LEVEL = 3
CORE_SESSIONS = 3
ACTIVE_MESSAGES = 3
# Re-entering / interacting again and again this session (助力号 regulars mostly re-enter).
ACTIVE_APPEARANCES = 4
# Flipped only after a real live window confirms the community proto field numbers.
# fan-club level/name and its anchor checked on live windows.
BADGES_VERIFIED = True
# Short cheers and praise go to the roll-call strip instead of a model round.
PRAISE = re.compile(
    r"好听|厉害|优秀|棒|牛|666|加油|支持|太好|好美|帅|漂亮|可爱|赞|绝了|爱了|上人|来啦|"
    r"👍|❤|💕|🌹|鼓掌|比心|来了|报道|报到|打卡|签到|关注了|已关注|刷到|晚上好|早上好|下午好|中午好|你好|哈喽|hello",
    re.IGNORECASE,
)
STRICT_PRAISE = re.compile(r"好听|厉害|优秀|棒|牛|666|太好|好美|帅|漂亮|可爱|绝了|爱了|赞|👍")
ROLLCALL_COOLDOWN = 300
QUESTION = re.compile(
    r"[?？]|吗|呢$|什么|怎么|为啥|为什么|几点|哪里|哪儿|多少|能不能|可以.{0,6}吗|会不会"
)
ROLLCALL_LIMIT = 80
_MEMORY = {}


def is_cheer(text):
    """A short cheer/greeting with no question: thank by name, no model card needed."""
    value = str(text or "").strip()
    plain = re.sub(r"\[[^\]]{1,8}\]", "", value).strip()
    if not plain:
        return True  # emoji or sticker only
    if QUESTION.search(plain) or re.search(r"[不没]\S{0,2}(?:好听|好|厉害|行|喜欢)", plain):
        return False
    stripped = re.sub(r"[\W\d_]", "", plain)
    return len(plain) <= 12 and (bool(PRAISE.search(value)) or not stripped)


def is_question(text):
    return bool(QUESTION.search(str(text or "")))


def viewer_hash(account_id, author_id):
    return hashlib.sha256(f"bb-viewer:{account_id}:{author_id}".encode()).hexdigest()[:20]


NOISE = {
    "connection",
    "audio_saved",
    "stats",
    "like",
    "system",
    "unknown",
    "asr_partial",
    "asr_final",
}


# Fellow streamers dropping by to support ("示例助力号(晚上8点)") are familiar faces.
PEER_STREAMER = re.compile(
    r"助力号?|首播|"
    r"(?:早上|上午|中午|下午|晚上|凌晨)\s*\d{1,2}\s*[:：点]|"
    r"\d{1,2}\s*[:：点]\s*\d{0,2}\s*分?\s*(?:开播|首播)|(?:每天|天天)\S{0,6}开播"
)
COMMON_ADDRESS = {"家人", "兄弟", "姐妹", "宝宝", "大家", "主播", "朋友", "老铁", "哥哥", "姐姐"}


def named_in(nickname, speech):
    """The streamer said this viewer's name: the whole read-aloud CJK name (first three
    characters of a long one) appears in the transcript; forms of address do not count."""
    from .live_rollcall import clean_name

    name = re.sub(r"[^\u4e00-\u9fff]", "", clean_name(nickname or ""))
    if len(name) < 2 or name[:2] in COMMON_ADDRESS:
        return False
    return (name if len(name) <= 4 else name[:3]) in speech


def _frame_count(event):
    """Gifts in one frame: the decoder's gift_count, else repeat × group (older frames)."""
    from .live_gifts import frame_count

    return frame_count(event)


def gift_tier(diamonds):
    if diamonds is None:
        return None
    return next(name for name, floor in GIFT_TIERS if diamonds >= floor)


MASKED_IDS = {"111111", "0", "", "None", "null"}
SESSION_HISTORY = 8  # sessions per viewer kept in the hashed memory (gifts, appearances)
BIG_SESSION_VALUE = 1000  # a session's gifts from one viewer that make it a big-gift session


def past_gifts(record, sid):
    """Earlier sessions' gifts of one memory record (this session `sid` excluded):
    {"sessions", "big_sessions", "streak", "gifts"} or None. streak = the latest sessions this
    viewer was seen in that all had gifts (连着几场都送)."""
    if not isinstance(record, dict):
        return None
    gifts = [g for g in record.get("g") or [] if isinstance(g, dict) and g.get("s") != sid]
    gifts = [g for g in gifts if int(g.get("v") or 0) > 0 or g.get("gn")]
    if not gifts:
        return None
    with_gifts = {g.get("s") for g in gifts}
    streak = 0
    for seen in reversed([x for x in record.get("ls") or [] if x != sid]):
        if seen not in with_gifts:
            break
        streak += 1
    names = []
    for g in reversed(gifts):
        for name in g.get("gn") or []:
            if name not in names:
                names.append(name)
    return {
        "sessions": len(gifts),
        "big_sessions": sum(int(g.get("v") or 0) >= BIG_SESSION_VALUE for g in gifts),
        "streak": streak,
        "gifts": names[:3],
    }


# ⑪: 消费等级 counts only when the session's data is real — a guest connection gets
# the placeholder 1 for everyone.
# real wealth levels (platform-wide lifetime spending). the 打赏用户
# layer follows the 「常送礼」 threshold (setting viewer_regular_pay_grade, default 15); the
# review's worry that a level alone over-tags is answered by tuning the setting on real data.
SPENDER_PAY_GRADE = 15


def spender_pay_grade():
    from .advice_money import pay_grade_limits

    return pay_grade_limits()["regular"]


def layer(row, grades_real=False):
    if row.get("gift_events", 0) > 0:
        return "打赏用户"
    grade = row.get("pay_grade")
    if grades_real and type(grade) is int and grade >= spender_pay_grade():
        return "打赏用户"
    level = row.get("fanclub_level", 0) if (BADGES_VERIFIED or row.get("fanclub_joined")) else 0
    sessions = row.get("sessions_before", 0) + 1
    if level >= CORE_FANCLUB_LEVEL or (row.get("known_before") and sessions >= CORE_SESSIONS):
        return "核心铁粉"
    if (
        row.get("followed")
        or row.get("known_before")
        or level > 0
        or row.get("fanclub_joined")
        or row.get("messages", 0) >= ACTIVE_MESSAGES
        or row.get("appearances", 0) >= ACTIVE_APPEARANCES
        or row.get("named_by_streamer")
        or PEER_STREAMER.search(str(row.get("nickname") or ""))
    ):
        # Someone chatting again and again this session is treated as a regular to warm up.
        return "普通粉丝"
    return "路人"


def rollcall_reason(event):
    kind = event.get("kind")
    if kind == "gift":
        return "礼物"
    if kind == "social" and event.get("action") == 1:
        return "关注"
    if kind == "fanclub" and event.get("fanclub_action") == "join":
        return "加团"
    if kind == "enter":
        return "进场"  # refined to 熟面孔 in observe once familiarity is known
    if kind == "chat" and is_cheer(event.get("text")):
        if not re.sub(r"\[[^\]]{1,8}\]", "", str(event.get("text") or "")).strip():
            return None  # sticker-only ("[捂脸]") is not praise: no "谢谢支持" for it
        return "夸赞"
    return None


def observe(ledger, event, known=False):
    """The ledger after one stored event (a new object; ``ledger`` is left unchanged)."""
    ledger = deepcopy(ledger or {"viewers": {}, "counts": {}, "last_seq": 0})
    observe_in_place(ledger, event, known)
    return ledger


def observe_in_place(ledger, event, known=False):
    """``observe`` applied to ``ledger`` itself. False when the event changed nothing (a
    replayed seq); every other event changes at least a count."""
    seq = event.get("seq", 0)
    if seq and seq <= ledger.get("last_seq", 0):
        return False
    ledger["last_seq"] = max(seq, ledger.get("last_seq", 0))
    kind = event.get("kind")
    # 主播授权登录 may send one gift as a light and a full frame (live_gifts.pair_online).
    # Second half = light: already counted through its full twin, nothing to add. Second half =
    # full: the gift was counted once through its light twin, but the full frame still brings
    # the nickname, the unit value and the combo count, so it updates value / gift group /
    # roll call without counting the gift (or an appearance) again.
    twin_full = False
    if kind == "gift":
        from .live_gifts import pair_online

        if pair_online(ledger.setdefault("gift_twins", {}), event):
            ledger["counts"]["gift_twin"] = ledger["counts"].get("gift_twin", 0) + 1
            if event.get("method") != "WebcastGiftMessage":
                return True
            twin_full = True
    if not twin_full:
        ledger["counts"][kind] = ledger["counts"].get(kind, 0) + 1
    from .live_staff import ROLES, track

    track(ledger, event)
    if kind == "gift":
        groups = ledger.setdefault("gift_groups", {})
        key = (
            str(event.get("author_id") or "unknown") + ":" + str(event.get("gift_id") or "unknown")
        )
        prior = groups.get(key, {})
        try:
            gap = (
                datetime.fromisoformat(event["received_at"])
                - datetime.fromisoformat(prior["last_at"])
            ).total_seconds()
        except (KeyError, ValueError, TypeError):
            gap = 3
        if (prior.get("ended") or gap > 2) and not twin_full:
            prior = {}  # a twin's full half continues its light half's group (thanked once)
        count = max(int(event.get("repeat_count") or 1), 1) * max(
            int(event.get("group_count") or 1), 1
        )
        unit = event.get("gift_diamonds")
        groups[key] = {
            "event_id": event.get("id"),
            "last_at": event.get("received_at"),
            "ended": event.get("repeat_end") == 1,
            "consumed": prior.get("consumed", False),
            "first_id": prior.get("first_id") or event.get("id"),
            "value": unit * count if type(unit) is int else None,
            "name": event.get("gift_name"),
        }
        if len(groups) > 3000:
            groups.pop(next(iter(groups)))
    if kind == "chat":
        ledger["last_chat_at"] = event.get("received_at")
        try:
            hour = str(datetime.fromisoformat(event["received_at"]).astimezone().hour)
            hours = ledger.setdefault("chat_hours", {})
            hours[hour] = hours.get(hour, 0) + 1
        except (KeyError, TypeError, ValueError):
            pass
    if kind == "stats":
        online = (event.get("metrics") or {}).get("online")
        current = online.get("value") if isinstance(online, dict) else None
        if type(current) in (int, float) and current >= 0:
            # RoomStats and RoomUserSeq alternate and may differ by a viewer or two;
            # a drop is only judged against the previous value of the same source.
            source = str(online.get("source") or "unknown")[:80]
            by_source = ledger.setdefault("online_by_source", {})
            previous = by_source.get(source)
            if type(previous) in (int, float) and previous > 0 and current <= previous * 0.7:
                ledger["pending_online_drop"] = True
            by_source[source] = current
            ledger["online_value"] = current
            ledger["online_at"] = event.get("received_at")  # freshness of the count
            samples = ledger.setdefault("online_samples", [])
            samples.append(current)
            del samples[:-2000]
            # a sparse timed trail (one point a minute, last ~15) for 在线变化
            trail = ledger.setdefault("online_trail", [])
            at = event.get("received_at")
            last = trail[-1][0] if trail else None
            try:
                gap = (
                    datetime.fromisoformat(str(at)) - datetime.fromisoformat(str(last))
                ).total_seconds()
            except (TypeError, ValueError):
                gap = None if last else 60.0
            if at and (gap is None or gap >= 60.0):
                trail.append([at, current])
                del trail[:-16]
    if kind == "online_drop":
        ledger["pending_online_drop"] = False
    if kind == "cold_room":
        ledger["last_cold_at"] = event.get("received_at")
    if isinstance(event.get("top_viewers"), list):
        # the latest 本场贡献榜 (top 3, rank only — no score reaches a viewer).
        ledger["top_viewers"] = [
            {k: row[k] for k in ("rank", "nickname", "author_id", "hidden") if k in row}
            for row in event["top_viewers"][:3]
            if isinstance(row, dict)
        ]
    aid = event.get("author_id")
    if not aid:
        return True
    viewers = ledger["viewers"]
    if aid not in viewers and len(viewers) >= 3000:
        return True
    row = viewers.setdefault(
        aid,
        {
            "author_id": aid,
            "first_seen": event.get("received_at"),
            "appearances": 0,
            "messages": 0,
            "gift_events": 0,
            "followed": False,
            "suggested_replies": 0,
        },
    )
    if known:
        row["known_before"] = True
        if type(known) is int:
            row["sessions_before"] = max(row.get("sessions_before", 0), known)
    if type(event.get("fanclub_level")) is int and str(aid) not in MASKED_IDS:
        row["fanclub_level"] = max(row.get("fanclub_level", 0), event["fanclub_level"])
    grade = pay_grade_of(event)
    if grade is not None:
        ledger["pay_grade_real"] = True
        if str(aid) not in MASKED_IDS:  # a masked placeholder row is many viewers
            row["pay_grade"] = grade
    # only the gender is kept on the ledger (how to address the viewer); avatar,
    # 抖音号 and homepage id stay on the events for the page — the ledger is rewritten on
    # every event and goes into model input.
    if event.get("gender") in ("male", "female") and str(aid) not in MASKED_IDS:
        row["gender"] = event["gender"]
    if kind == "fanclub" and event.get("fanclub_action") == "join":
        row["fanclub_joined"] = True
    # Light gifts carry the sender uid only: name them from this viewer's earlier events.
    known_name = event.get("nickname") or (
        row.get("nickname")
        if row.get("nickname") not in (None, "观众") and str(aid) != "111111"
        else None
    )
    row["nickname"] = str(known_name or "观众")[:100]
    # The current event's role wins, so an un-marked viewer gets 点名 again.
    if event.get("viewer_role") in ROLES:
        row["role"] = event["viewer_role"]
    else:
        row.pop("role", None)
    # 自己人 / 场控 / 迎宾号 are the streamer's own people: no 点名 for them.
    reason = None if row.get("role") in ROLES else rollcall_reason(event)
    if reason == "进场" and (row.get("known_before") or row.get("messages", 0) >= 2):
        reason = "熟面孔"
    roll = ledger.setdefault("rollcall", [])

    def recently(item):
        try:
            gap = (
                datetime.fromisoformat(event["received_at"]) - datetime.fromisoformat(item["at"])
            ).total_seconds()
        except (KeyError, TypeError, ValueError):
            return False
        return item.get("author_id") == aid and item["reason"] == reason and gap < ROLLCALL_COOLDOWN

    # Thank each viewer once per reason within the cooldown, gifts excepted.
    def twin_thanked(item):
        # The light half of this same gift already got its 「礼物」 roll-call line.
        try:
            gap = abs(
                (
                    datetime.fromisoformat(event["received_at"])
                    - datetime.fromisoformat(item["at"])
                ).total_seconds()
            )
        except (KeyError, TypeError, ValueError):
            return False
        return item.get("author_id") == aid and item["reason"] == "礼物" and gap <= 10

    if twin_full and any(map(twin_thanked, roll)):
        reason = None
    if reason and known_name and (reason == "礼物" or not any(map(recently, roll))):
        roll.append(
            {
                "seq": seq,
                "event_id": event.get("id"),
                "author_id": aid,
                "nickname": row["nickname"],
                "reason": reason,
                "praise": bool(STRICT_PRAISE.search(str(event.get("text") or ""))),
                "at": event.get("received_at"),
                **(
                    {
                        "tier": gift_tier(event["gift_diamonds"] * _frame_count(event)),
                        "gift_name": event.get("gift_name"),
                    }
                    if kind == "gift" and type(event.get("gift_diamonds")) is int
                    else {}
                ),
            }
        )
        del roll[:-ROLLCALL_LIMIT]
    if kind in {"chat", "enter", "gift", "social", "fanclub"} and not twin_full:
        row["appearances"] += 1
    if kind == "chat":
        row["messages"] += 1
    if kind == "gift":
        if not twin_full:
            row["gift_events"] += 1
        unit = event.get("gift_diamonds")
        if type(unit) is int:
            count = _frame_count(event)
            # Combo frames repeat the running count; keep the largest seen per gift group.
            gid = str(event.get("gift_id") or "unknown")
            values = row.setdefault("gift_values", {})
            values[gid] = max(values.get(gid, 0), unit * count)
            row["gift_value"] = sum(values.values())
            row["gift_tier"] = gift_tier(max(values.values()))
    if kind == "social" and event.get("action") == 1:
        row["followed"] = True
    # Unverified protobuf guesses must never promote a viewer to fan club.
    row["layer"] = layer(row, ledger.get("pay_grade_real", False))
    row["last_seen"] = event.get("received_at")
    return True


# 容量第一阶段: an active session's ledger lives in memory. Every stored event used to
# read, deepcopy, compare and rewrite the whole document (up to ~0.9 MB in a busy room) and
# took 61% of the event loop. Now events are folded into the in-memory ledger and the
# document is written every FLUSH_SECONDS or FLUSH_EVENTS changes, whichever comes first;
# the rarer per-round changes (suggested / consume_gifts / clear_rollcall) still write at
# once. A crash loses at most the last few seconds of ledger increments (the events
# themselves are already stored); a session that stops writes everything (``close``).
# One process owns the data directory (.workspace-runtime.lock), so the memory copy is the
# only writer of an active session's document.
FLUSH_SECONDS = 2.0
FLUSH_EVENTS = 200
LIVE_LIMIT = 64  # clean entries beyond this are dropped; a dirty one waits for its flush
_LIVE_ATTR = "_audience_live"  # on the Store: {(owner, sid): _Live}
_LIVE_LOCK = threading.Lock()


def _empty():
    return {"viewers": {}, "counts": {}, "last_seq": 0}


class _Live:
    __slots__ = ("ledger", "text", "pending", "flushed", "lock")

    def __init__(self, ledger, text):
        self.ledger = ledger
        self.text = text  # encoded ledger, None once changed since the last encode
        self.pending = 0  # changes not yet written
        self.flushed = time.monotonic()
        self.lock = threading.RLock()


class AudienceStore:
    def __init__(self, store):
        self.store = store

    def _live(self, owner, sid, create=False):
        with _LIVE_LOCK:
            entries = getattr(self.store, _LIVE_ATTR, None)
            if entries is None:
                if not create:
                    return None
                entries = {}
                setattr(self.store, _LIVE_ATTR, entries)
            entry = entries.get((owner, sid))
            if entry is not None or not create:
                return entry
        import json

        with self.store.connection() as db:
            row = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='live-audience' AND id=?",
                (owner, sid),
            ).fetchone()
        loaded = _Live(json.loads(row[0]), row[0]) if row else _Live(_empty(), None)
        with _LIVE_LOCK:
            entry = entries.setdefault((owner, sid), loaded)
            if len(entries) > LIVE_LIMIT:
                for key in [k for k, e in entries.items() if not e.pending][
                    : len(entries) - LIVE_LIMIT
                ]:
                    if key != (owner, sid):
                        entries.pop(key, None)
        return entry

    @staticmethod
    def _text(entry):
        if entry.text is None:
            from .store import encode

            entry.text = encode(entry.ledger)
        return entry.text

    def _write(self, owner, sid, entry):
        from .workspace_reset import WorkspaceResetError

        text = self._text(entry)
        pending = entry.pending
        try:
            with self.store.connection(True) as db:
                db.execute(
                    "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
                    "DO UPDATE SET payload=excluded.payload",
                    (owner, "live-audience", sid, text),
                )
        except WorkspaceResetError:
            self._drop(owner, sid)  # the workspace was reset: nothing of it may come back
            raise
        entry.pending -= pending
        entry.flushed = time.monotonic()

    def _drop(self, owner, sid):
        with _LIVE_LOCK:
            (getattr(self.store, _LIVE_ATTR, None) or {}).pop((owner, sid), None)

    def get(self, owner, sid):
        entry = self._live(owner, sid)
        if entry is None:
            return self.store.get(owner, "live-audience", sid) or _empty()
        import json

        with entry.lock:
            text = self._text(entry)
        return json.loads(text)  # a private copy, as a database read gave

    def online_value(self, owner, sid, max_age=None):
        """The ledger's current online count without copying the whole ledger (the
        card scheduler reads it every few seconds); None when unknown, or when `max_age` is
        given and the count is older than that many seconds (the stats feed stopped)."""
        entry = self._live(owner, sid)
        if entry is None:
            ledger = self.store.get(owner, "live-audience", sid) or {}
            value, at = ledger.get("online_value"), ledger.get("online_at")
        else:
            with entry.lock:
                ledger = entry.ledger or {}
                value, at = ledger.get("online_value"), ledger.get("online_at")
        if type(value) not in (int, float):
            return None
        if max_age is not None:
            try:
                seen = datetime.fromisoformat(str(at))
                age = (datetime.now(seen.tzinfo) - seen).total_seconds()
            except (TypeError, ValueError):
                return None  # no time recorded (a ledger from before): unknown
            if age > max_age:
                return None
        return value

    def mutate(self, owner, sid, change):
        import json

        from .store import encode, now

        entry = self._live(owner, sid)
        if entry is not None:
            with entry.lock:
                old = entry.ledger
                value = change(json.loads(self._text(entry)))
                if value == old:
                    return old
                value.update(revision=old.get("revision", 0) + 1, updated_at=now())
                entry.ledger, entry.text = value, None
                entry.pending += 1
                self._write(owner, sid, entry)
                return value
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='live-audience' AND id=?",
                (owner, sid),
            ).fetchone()
            old = json.loads(row[0]) if row else _empty()
            value = change(deepcopy(old))
            if value == old:
                return old
            value.update(revision=old.get("revision", 0) + 1, updated_at=now())
            db.execute(
                "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
                "DO UPDATE SET payload=excluded.payload",
                (owner, "live-audience", sid, encode(value)),
            )
            # Audience is mutable session telemetry, not revisioned persona content.
            return value

    def ingest(self, owner, sid, event):
        """Fold one stored event into the session's ledger. Returns the in-memory ledger
        itself (read it, do not change it)."""
        from .store import now

        known = (
            self.remember(owner, sid, event.get("author_id"))
            if event.get("author_id") and event.get("kind") in {"chat", "gift", "social", "fanclub"}
            else False
        )
        entry = self._live(owner, sid, create=True)
        with entry.lock:
            value = entry.ledger
            if observe_in_place(value, event, known):
                value.update(revision=value.get("revision", 0) + 1, updated_at=now())
                entry.text = None
                entry.pending += 1
                if (
                    entry.pending >= FLUSH_EVENTS
                    or time.monotonic() - entry.flushed >= FLUSH_SECONDS
                ):
                    self._write(owner, sid, entry)
        aid = str(event.get("author_id") or "")
        if event.get("kind") == "gift" and aid and aid not in MASKED_IDS:
            row = (value.get("viewers") or {}).get(event.get("author_id")) or {}
            self.remember_gift(owner, sid, aid, row.get("gift_value"), event.get("gift_name"))
        return value

    def close(self, owner, sid, *, keep=False):
        """Write everything pending now (the session stopped, or ``keep`` while it
        reconnects); the memory copy is then released unless ``keep``."""
        try:
            self.flush(owner, sid)
        finally:
            if not keep:
                self._drop(owner, sid)  # a failed final write is logged, never kept forever

    def _cache(self, owner, sid):
        cache = _MEMORY.get((id(self.store), owner, sid))
        if cache is None:
            cache = self._load_memory(owner, sid)
            _MEMORY[(id(self.store), owner, sid)] = cache
            while len(_MEMORY) > 64:
                _MEMORY.pop(next(iter(_MEMORY)))
        return cache

    def remember_gift(self, owner, sid, author_id, value, gift_name=None):
        """跨场记住大哥: this session's gift total per hashed viewer, written into
        the account's audience memory with the next flush (diamonds by the catalog's price,
        program use only — never shown). Failures are non-fatal."""
        try:
            cache = self._cache(owner, sid)
            if not cache["account_id"]:
                return
            key = viewer_hash(cache["account_id"], author_id)
            row = cache.setdefault("gifts", {}).setdefault(key, {"v": 0, "gn": []})
            if type(value) is int:
                row["v"] = max(row["v"], value)
            name = str(gift_name or "").strip()
            if name and not name.startswith("礼物#") and name not in row["gn"]:
                row["gn"] = (row["gn"] + [name[:20]])[-3:]
            cache["gift_dirty"] = True
            if time.monotonic() - cache["flushed"] > 30:
                self._flush_memory(owner, cache)
        except Exception:
            pass

    def gift_memory(self, owner, sid, author_ids):
        """author id → earlier sessions' gifts {"sessions", "big_sessions", "streak", "gifts"}
        for the viewers asked about (hashed lookup; this session excluded)."""
        try:
            cache = self._cache(owner, sid)
            if not cache["account_id"]:
                return {}
            out = {}
            for aid in author_ids:
                aid = str(aid or "")
                if not aid or aid in MASKED_IDS:
                    continue
                summary = cache["gifts_before"].get(viewer_hash(cache["account_id"], aid))
                if summary:
                    out[aid] = summary
            return out
        except Exception:
            return {}

    def viewer_notes(self, owner, sid, author_ids):
        """跨场观众记忆: author id → earlier sessions' notes [{"内容", "来自"}]
        for the viewers asked about (masked ids never looked up; this session excluded)."""
        try:
            cache = self._cache(owner, sid)
            if not cache["account_id"]:
                return {}
            from . import viewer_notes

            recalled = set(self.get(owner, sid).get("notes_recalled") or ())
            ids = [a for a in author_ids if str(a) not in recalled]
            return viewer_notes.lookup(self.store, owner, cache["account_id"], sid, ids)
        except Exception:
            return {}

    def recalled(self, owner, sid, author_id):
        """a card brought up this viewer's earlier-session notes; for the rest of the
        session they are not given again (program-held, not left to the prompt). Kept on the
        session's ledger, so it survives a move to another worker."""

        def change(ledger):
            seen = list(ledger.get("notes_recalled") or [])
            if str(author_id) not in seen:
                ledger["notes_recalled"] = (seen + [str(author_id)])[-500:]
            return ledger

        self.mutate(owner, sid, change)

    def remember(self, owner, sid, author_id):
        """Hashed per-account memory: True when this viewer interacted in an earlier session.

        Loaded once per session into memory; new viewers are flushed in small batches so the
        live event path never rewrites the whole document per event. Failures are non-fatal.
        """
        try:
            cache = self._cache(owner, sid)
            if not cache["account_id"]:
                return False
            key = viewer_hash(cache["account_id"], author_id)
            if key in cache["session"]:
                return False
            cache["session"].add(key)
            cache["pending"].append(key)
            if len(cache["pending"]) >= 20 or time.monotonic() - cache["flushed"] > 30:
                self._flush_memory(owner, cache)
            return cache["before"].get(key, False)
        except Exception:
            return False

    def flush_due(self, owner, sid):
        """Write the ledger if changes have waited FLUSH_SECONDS (a room with no new
        events); a no-op otherwise. True when it wrote."""
        entry = self._live(owner, sid)
        if entry is None:
            return False
        with entry.lock:
            if not entry.pending or time.monotonic() - entry.flushed < FLUSH_SECONDS:
                return False
            try:
                self._write(owner, sid, entry)
            finally:
                entry.flushed = time.monotonic()  # a failing database is retried every 2 s
            return True

    def flush(self, owner, sid):
        """Write this session's pending ledger changes (errors raised) and pending hashed
        viewers (non-fatal)."""
        entry = self._live(owner, sid)
        if entry is not None:
            with entry.lock:
                if entry.pending:
                    self._write(owner, sid, entry)
        cache = _MEMORY.get((id(self.store), owner, sid))
        if cache and cache.get("account_id") and (cache["pending"] or cache.get("gift_dirty")):
            try:
                self._flush_memory(owner, cache)
            except Exception:
                pass

    def _load_memory(self, owner, sid):
        import json

        with self.store.connection() as db:
            row = db.execute(
                "SELECT account_id FROM live_sessions WHERE owner=? AND id=?", (owner, sid)
            ).fetchone()
            account_id = row[0] if row else None
            doc = (
                db.execute(
                    "SELECT payload FROM documents WHERE owner=? AND kind='audience-memory' "
                    "AND id=?",
                    (owner, account_id),
                ).fetchone()
                if account_id
                else None
            )
        viewers = json.loads(doc[0]).get("viewers", {}) if doc else {}
        before, gifts_before = {}, {}
        for k, v in viewers.items():
            last, count = (v, 1) if isinstance(v, str) else (v.get("s"), int(v.get("n") or 1))
            if last == sid:
                count -= 1
            if count > 0:
                before[k] = count
            summary = past_gifts(v, sid)
            if summary:
                gifts_before[k] = summary
        return {
            "account_id": account_id,
            "sid": sid,
            "before": before,
            "gifts_before": gifts_before,
            "session": set(),
            "pending": [],
            "gifts": {},
            "flushed": time.monotonic(),
        }

    def _flush_memory(self, owner, cache):
        import json

        from .store import encode, now

        pending, cache["pending"] = cache["pending"], []
        cache["flushed"] = time.monotonic()
        with self.store.connection(True) as db:
            doc = db.execute(
                "SELECT payload FROM documents WHERE owner=? AND kind='audience-memory' AND id=?",
                (owner, cache["account_id"]),
            ).fetchone()
            memory = json.loads(doc[0]) if doc else {"viewers": {}}
            viewers = memory.setdefault("viewers", {})
            for key in pending:
                old = viewers.pop(key, None)  # re-insert so recent viewers are evicted last
                last, count = (
                    (old, 1)
                    if isinstance(old, str)
                    else ((old or {}).get("s"), (old or {}).get("n", 0))
                )
                record = {"s": cache["sid"], "n": count + (last != cache["sid"])}
                if isinstance(old, dict):
                    record.update({k: old[k] for k in ("g", "ls") if k in old})
                # Sessions seen are kept only for viewers who ever sent a gift (the streak
                # needs them; everyone else stays {"s", "n"} — the document stays small).
                if "g" in record or key in (cache.get("gifts") or {}):
                    seen = list(record.get("ls") or [])
                    if not seen or seen[-1] != cache["sid"]:
                        record["ls"] = (seen + [cache["sid"]])[-SESSION_HISTORY:]
                viewers[key] = record
            for key, gift in list((cache.get("gifts") or {}).items()):
                record = viewers.get(key)
                if not isinstance(record, dict):
                    record = {"s": cache["sid"], "n": 1, "ls": [cache["sid"]]}
                    viewers[key] = record
                seen = list(record.get("ls") or [])
                if not seen or seen[-1] != cache["sid"]:
                    record["ls"] = (seen + [cache["sid"]])[-SESSION_HISTORY:]
                history = [g for g in record.get("g") or [] if g.get("s") != cache["sid"]]
                history.append(
                    {"s": cache["sid"], "v": int(gift.get("v") or 0), "gn": gift.get("gn") or []}
                )
                record["g"] = history[-SESSION_HISTORY:]
            while len(viewers) > 20000:
                viewers.pop(next(iter(viewers)))
            memory["updated_at"] = now()
            db.execute(
                "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
                "DO UPDATE SET payload=excluded.payload",
                (owner, "audience-memory", cache["account_id"], encode(memory)),
            )
        cache["gift_dirty"] = False  # only once the write went through

    def clear_rollcall(self, owner, sid, through_seq):
        def change(ledger):
            ledger["rollcall_cleared_seq"] = max(
                min(int(through_seq), ledger.get("last_seq", 0)),
                ledger.get("rollcall_cleared_seq", 0),
            )
            return ledger

        return self.mutate(owner, sid, change)

    def relevant(self, owner, sid, events, transcripts=()):
        ledger = self.get(owner, sid)
        ids = list(dict.fromkeys(e.get("author_id") for e in events if e.get("author_id")))
        speech = " ".join(str(t.get("text") or "") for t in transcripts or ())
        rows = []
        for aid in ids:
            if aid not in ledger["viewers"]:
                continue
            row = dict(ledger["viewers"][aid])
            # The streamer greeting someone by name ("示例昵称，欢迎回来") means a known regular.
            if speech and named_in(row.get("nickname"), speech):
                row["named_by_streamer"] = True
            # Recompute layers so rows written by an older release never carry stale labels.
            rows.append({**row, "layer": layer(row, ledger.get("pay_grade_real", False))})
        return rows[:40]

    def suggested(self, owner, sid, author_ids):
        def change(ledger):
            for aid in set(author_ids):
                if aid in ledger["viewers"]:
                    ledger["viewers"][aid]["suggested_replies"] += 1
            return ledger

        self.mutate(owner, sid, change)

    def consume_gifts(self, owner, sid, events):
        ids = {e.get("id") for e in events if e.get("kind") == "gift"}

        def change(ledger):
            for group in ledger.get("gift_groups", {}).values():
                if group.get("event_id") in ids:
                    group["consumed"] = True
            return ledger

        self.mutate(owner, sid, change)


def trigger(
    events, ledger, *, now_seconds, last_round_seconds=0, started_seconds=0, cold_seconds=45
):
    """Rounds are for content: real chat, silence, viewers leaving. Thanks go to roll call."""
    fresh = [e for e in events if e.get("kind") not in NOISE]
    for event in fresh:
        kind = event.get("kind")
        if kind == "chat" and not is_cheer(event.get("text")):
            return True
        if kind in {"cold_room", "online_drop", "topic_check"}:
            return True
    return False


def has_question(events):
    return any(e.get("kind") == "chat" and is_question(e.get("text")) for e in events)


def aggregate_gifts(events, ledger, now_seconds):
    groups = ledger.get("gift_groups", {})
    result = []
    for event in events:
        if event.get("kind") != "gift":
            result.append(event)
            continue
        key = (
            str(event.get("author_id") or "unknown") + ":" + str(event.get("gift_id") or "unknown")
        )
        group = groups.get(key)
        if not group:
            continue
        try:
            age = now_seconds - datetime.fromisoformat(group["last_at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        if (
            not group.get("consumed")
            and event.get("id") == group.get("event_id")
            and (group.get("ended") or age >= 2)
        ):
            result.append(
                {**event, "aggregation": "同作者同礼物连击结束或静默两秒聚合，不推断价值"}
            )
    return result


def pending_gift_ids(ledger, now_seconds):
    result = set()
    for group in ledger.get("gift_groups", {}).values():
        try:
            age = now_seconds - datetime.fromisoformat(group["last_at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        if not group.get("consumed") and (group.get("ended") or age >= 2) and 0 <= age <= 120:
            result.add(group.get("event_id"))
    return result


def eligible_events(events, cursor, ledger, now_seconds):
    pending = pending_gift_ids(ledger, now_seconds)
    return [e for e in events if e.get("seq", 0) > cursor or e.get("id") in pending]
