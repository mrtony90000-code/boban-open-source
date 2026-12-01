"""送礼账本: who sent what this session, merged into gift lines, with value and time.

Read-only over stored ``live_events``; nothing here writes. Consumers:
- 出卡 (A, advice): ``GiftLedger(store).read(owner, sid, after_seq=...)`` for new lines;
- 复盘: the same call after the session for the full ledger;
- page: ``GET /api/entertainment/live/{sid}/gifts``.

Rules
- Every stored gift frame contributes to exactly one line; no gift is dropped. Unknown gifts
  keep the platform id as "礼物#ID"; frames stored before without gift details
  appear as "礼物（详情未记录）".
- A line is one viewer + one gift while frames keep coming within ``COMBO_GAP_SECONDS``
  and the platform has not marked the combo ended. ``WebcastGiftMessage`` repeat_count is
  a running count (max kept; restarting at 1 opens a new line; the end frame repeating
  the final count adds nothing). Light-gift frames have no repeat_count: a larger count
  continues the run, an equal-or-smaller count adds a new run to the line. Same rules as
  the page's 互动栏 (frontend live-feed.ts).
- Value = unit diamonds × count. Unit comes from the frame, else the bundled catalog;
  when neither knows it the value is ``None`` (unknown, not 0) and totals say so.
- Viewer identity: a real platform uid; else a masked nickname ("风***", placeholder uid
  111111, may be several people); else unknown (each frame its own line).
  ``WebcastLightGiftMessage`` carries no sender at all (its field 5 is the receiving anchor).
- Only gifts received by this session's streamer count. During PK /
  连麦 the platform also relays gifts the other anchor received; ``classify`` turns those
  into ``kind="peer_gift"`` at ingestion, and ``attribute`` does the same when frames stored
  before the fix are read (stored rows are never rewritten). Peer gifts stay in
  ``live_events`` for audit but never reach the 互动栏, this ledger, 出卡 or 复盘 totals.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from . import gift_catalog

COMBO_GAP_SECONDS = 10
PLACEHOLDER_UIDS = {"111111"}
LEGACY_NAME = "礼物（详情未记录）"
MAX_LINES = 5000


def _positive(value):
    if isinstance(value, str) and value.isdecimal():
        value = int(value)
    return value if type(value) is int and value > 0 else None


def _at(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    # Naive stamps are UTC (never compare naive with aware datetimes).
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def real_uid(author_id):
    value = str(author_id or "")
    return value if value and value not in PLACEHOLDER_UIDS and value.strip("0") else None


def viewer_of(event, names):
    uid = real_uid(event.get("author_id"))
    nickname = event.get("nickname") if isinstance(event.get("nickname"), str) else None
    if uid:
        source = "frame" if nickname else None
        if not nickname and uid in names:
            nickname, source = names[uid], "session_event"
        return {
            "key": "uid:" + uid,
            "author_id": uid,
            "nickname": nickname,
            "nickname_source": source,
            "identity": "uid",
        }
    if nickname:
        return {
            "key": "name:" + nickname,
            "author_id": None,
            "nickname": nickname,
            "nickname_source": "frame",
            "identity": "masked" if "***" in nickname else "nickname_only",
        }
    return {
        "key": "anon:" + str(event.get("id") or event.get("seq")),
        "author_id": None,
        "nickname": None,
        "nickname_source": None,
        "identity": "unknown",
    }


def frame_count(event):
    """Running count carried by one frame (GiftMessage repeat × group; light gift count)."""
    if _positive(event.get("gift_count")):
        return min(_positive(event["gift_count"]), 100_000)
    repeat = _positive(event.get("repeat_count")) or 1
    group = _positive(event.get("group_count")) or 1
    return min(repeat * group, 100_000)


def gift_of(event, platform):
    # A Kuaishou gift is looked up in the Kuaishou catalog only (64 ids overlap with Douyin
    # and mean different gifts; review): the event's own platform wins.
    if event.get("gift_platform") in gift_catalog.PLATFORMS:
        platform = event["gift_platform"]
    gift_id = event.get("gift_id")
    gift_id = gift_id if type(gift_id) is int or (isinstance(gift_id, str) and gift_id) else None
    name, source = event.get("gift_name"), event.get("gift_name_source")
    unit = event.get("gift_diamonds")
    unit = unit if type(unit) is int and unit >= 0 else None
    unit_source = event.get("gift_diamonds_source") or ("frame" if unit is not None else None)
    row = gift_catalog.lookup(platform, gift_id) if gift_id is not None else None
    if not name or (source == "unknown" and row and row.get("name")):
        # Older stored frames: fill from the catalog when the id is known.
        if row and row.get("name"):
            name, source = row["name"], "catalog"
        elif gift_id is not None:
            name, source = gift_catalog.placeholder(gift_id), "unknown"
        else:
            name, source = LEGACY_NAME, "not_recorded"
    elif not source:
        source = "frame"
    basis = event.get("gift_price_basis")
    if unit is None and row and row.get("diamonds") is not None:
        unit, unit_source = row["diamonds"], "catalog"
        basis = row.get("basis")
    elif unit_source != "catalog":
        basis = None  # a price the frame carried is the platform's own
    combo = event.get("gift_combo")
    if not isinstance(combo, bool):
        combo = (row or {}).get("combo")
    return {
        "gift_id": gift_id,
        "gift_name": name,
        "gift_name_source": source,
        "unit_diamonds": unit,
        "diamonds_source": unit_source if unit is not None else None,
        # free_unofficial (免费礼物, 0) / reference_unofficial (参考价) / None
        "price_basis": basis if unit is not None and basis in gift_catalog.PRICE_BASES else None,
        "combo": combo,
    }


# --- Whose gift is it -------------------------------------------------------
THIS_ROOM = "this_room"  # received by the session's streamer: counted
OTHER_ANCHOR = "other_anchor"  # the PK / 连麦 opponent (or another anchor) received it
UNVERIFIED = "unverified"  # light frame without a receiver uid: cannot be attributed
PEER_KIND = "peer_gift"
GIFT_METHODS = ("WebcastGiftMessage", "WebcastLightGiftMessage")


def receiver_of(event):
    """Receiving anchor uid of a stored gift frame, or None.

    New frames carry ``receiver_uid``. Light frames stored before have it only in
    ``gift_wire["5"]`` (and wrongly copied into ``author_id``).
    """
    value = event.get("receiver_uid")
    if value in (None, "") and event.get("method") == "WebcastLightGiftMessage":
        value = (event.get("gift_wire") or {}).get("5")
    value = str(value) if value not in (None, "") else ""
    return value if value.isdecimal() and value.strip("0") else None


def gift_scope(event, host_uid, *, full_receiver_filter=True):
    """``THIS_ROOM`` / ``OTHER_ANCHOR`` / ``UNVERIFIED`` for one gift frame.

    - Light frame: counts only when its receiver is the streamer. No receiver uid (frames
      stored on before ``gift_wire`` existed) → unverified, not counted: every
      light frame with a receiver uid stored up to (190/190) was another anchor's.
    - Full frame: counts unless its toUser is present and is another anchor (frames stored
      before have no receiver recorded and keep counting).
    - Unknown streamer uid: light frames cannot be attributed; full frames keep counting.
    """
    host = str(host_uid or "")
    host = host if host.isdecimal() and host.strip("0") else None
    receiver = receiver_of(event)
    if event.get("method") == "WebcastLightGiftMessage":
        if receiver is None or host is None:
            return UNVERIFIED
        return THIS_ROOM if receiver == host else OTHER_ANCHOR
    if full_receiver_filter and receiver and host and receiver != host:
        return OTHER_ANCHOR
    return THIS_ROOM


def classify(event, host_uid, *, full_receiver_filter=True):
    """Tag a freshly decoded gift event in place; non-own gifts become ``peer_gift``.

    Returns the scope. Non-gift events are left untouched (returns None).
    """
    if event.get("kind") != "gift" or event.get("method") not in GIFT_METHODS:
        return None
    scope = gift_scope(event, host_uid, full_receiver_filter=full_receiver_filter)
    receiver = receiver_of(event)
    if receiver:
        event["receiver_uid"] = receiver
    event["gift_scope"] = scope
    if scope != THIS_ROOM:
        event["kind"] = PEER_KIND
        if event.get("method") == "WebcastLightGiftMessage":
            event.pop("author_id", None)  # legacy rows: field 5 was copied here by mistake
        name = event.get("gift_name") or "礼物"
        count = event.get("gift_count")
        times = f" ×{count}" if type(count) is int and count > 1 else ""
        event["text"] = (
            f"对方主播收到{name}{times}"
            if scope == OTHER_ANCHOR
            else f"{name}{times}（无法确认是不是本场收到的）"
        )
    return scope


def attribute(event, host_uid):
    """Read-time view of a stored event: legacy gift rows of another anchor → ``peer_gift``.

    Rows already classified at ingestion (``gift_scope`` set) are returned as they are; the
    stored row itself is never changed (a copy is returned when something changes).
    """
    if (
        not isinstance(event, dict)
        or event.get("kind") != "gift"
        or "gift_scope" in event
        or event.get("method") not in GIFT_METHODS
    ):
        return event
    light = event.get("method") == "WebcastLightGiftMessage"
    if not light and gift_scope(event, host_uid) == THIS_ROOM:
        return event  # a legacy full frame counts as before; no copy needed
    copy = dict(event)
    if light:
        copy.pop("author_id", None)  # legacy rows: field 5 (the receiver) was copied here
    classify(copy, host_uid)
    return copy


def attribute_all(events, host_uid):
    return [attribute(event, host_uid) for event in events]


def session_host_uid(db, owner, sid):
    """``room.account_uid`` of a stored session (the streamer whose gifts count), or None."""
    row = db.execute(
        "SELECT json_extract(payload,'$.room.account_uid') FROM live_sessions "
        "WHERE owner=? AND id=?",
        (owner, sid),
    ).fetchone()
    value = str(row[0]) if row and row[0] not in (None, "") else ""
    return value or None


TWIN_SECONDS = 10


def _twin_key(event):
    """(key, side) for a gift frame that can take part in light/full pairing, else None."""
    method = event.get("method")
    if method not in ("WebcastGiftMessage", "WebcastLightGiftMessage"):
        return None
    uid, gift_id = real_uid(event.get("author_id")), event.get("gift_id")
    if not uid or gift_id is None:
        return None
    key = f"{uid}|{gift_id}|{event.get('connection_epoch')}"
    return key, ("full" if method == "WebcastGiftMessage" else "light")


def twin_pairs(gifts):
    """{id(light frame): full frame} for light frames that are the same gift as a full frame.

    With the streamer's own login (live_gift_auth) the platform may send one gift both as a
    light frame and as a full frame. A pair = same real sender uid, same gift id, same events
    connection (``connection_epoch``), received within ``TWIN_SECONDS`` in either order. Pairing
    is one-to-one (each full frame absorbs at most one light frame), so a viewer's separate
    repeat gifts are never swallowed. Linear per key. Anonymous sessions have no full frames,
    so nothing pairs there; legacy frames without method/time never pair. light
    frames no longer carry a sender uid (field 5 is the receiving anchor), so they never pair;
    ``pair_online`` is
    the same rule for consumers that see one event at a time (live_audience).
    """
    groups = {}
    for event in gifts:
        found = _twin_key(event)
        at = _at(event.get("received_at")) if found else None
        if at is None:
            continue
        key, side = found
        groups.setdefault(key, ([], []))[side == "light"].append((at, event))
    out = {}
    for full, light in groups.values():
        if not full or not light:
            continue
        full.sort(key=lambda row: row[0])
        light.sort(key=lambda row: row[0])
        j = 0
        for at, light_event in light:
            while j < len(full) and (at - full[j][0]).total_seconds() > TWIN_SECONDS:
                j += 1  # too early for this and every later light frame
            if j < len(full) and (full[j][0] - at).total_seconds() <= TWIN_SECONDS:
                out[id(light_event)] = full[j][1]
                j += 1  # this full frame is used up
    return out


def light_twins(gifts):
    """ids (``id()``) of light frames that have a full twin; see ``twin_pairs``."""
    return set(twin_pairs(gifts))


def without_light_twins(events):
    """``events`` minus light gift frames whose full twin is also in ``events``.

    One gift then appears once (as the richer full frame) to consumers reading a window of raw
    events (advice_v2). Order and every other event are kept.
    """
    twins = light_twins([e for e in events if e.get("kind") == "gift"])
    return [e for e in events if id(e) not in twins] if twins else events


TWIN_STATE_LIMIT = 500


def pair_online(state, event):
    """True when ``event`` is the second half of a light/full pair already seen.

    ``state`` is a JSON-safe dict kept by the caller across events (unpaired frame times per
    key). Same rule as ``twin_pairs``: one-to-one, same uid + gift id + connection, within
    ``TWIN_SECONDS`` in either order. The first half is counted normally; the second is not.
    """
    found = _twin_key(event)
    at = _at(event.get("received_at")) if found else None
    if at is None:
        return False
    key, side = found
    other = "light" if side == "full" else "full"
    entry = state.get(key) or {"full": [], "light": []}
    for name in ("full", "light"):
        kept = []
        for stamp in entry.get(name) or []:
            then = _at(stamp)
            if then is not None and abs((at - then).total_seconds()) <= TWIN_SECONDS:
                kept.append(stamp)
        entry[name] = kept
    matched = bool(entry[other])
    if matched:
        entry[other].pop(0)
    else:
        entry[side].append(event.get("received_at"))
    state.pop(key, None)
    for stale in [
        name
        for name, value in state.items()
        if all(
            (then := _at(stamp)) is None or abs((at - then).total_seconds()) > TWIN_SECONDS
            for stamp in (value.get("full") or []) + (value.get("light") or [])
        )
    ]:
        state.pop(stale)  # nothing left there can still pair
    if entry["full"] or entry["light"]:
        state[key] = entry  # re-inserted last: the oldest keys are the first to go
    while len(state) > TWIN_STATE_LIMIT:
        state.pop(next(iter(state)))
    return matched


def build(events, *, platform="douyin", names=None, after_seq=0, max_lines=MAX_LINES):
    """Pure reducer over stored events in seq order → the ledger document."""
    names = dict(names or {})
    for event in events:
        uid = real_uid(event.get("author_id"))
        if uid and event.get("kind") != "gift" and isinstance(event.get("nickname"), str):
            names[uid] = event["nickname"]
    lines, open_lines = [], {}
    frames = 0
    gifts = sorted((e for e in events if e.get("kind") == "gift"), key=lambda e: e.get("seq", 0))
    twins = light_twins(gifts)
    for event in gifts:
        if id(event) in twins:
            continue  # the same gift also arrived as a full frame (主播授权登录); count it once
        frames += 1
        viewer = viewer_of(event, names)
        gift = gift_of(event, platform)
        count, at = frame_count(event), event.get("received_at")
        ended = str(event.get("repeat_end")) == "1"
        gift_key = str(gift["gift_id"] or gift["gift_name"])
        # WebcastGiftMessage: repeat_count is a running count within one combo (max kept).
        # A frame with repeat_count 1 starts a new gift (new line) unless it is the end-frame
        # echo of the same count or carries the open line's group_id; a different group_id
        # is always a new combo. Light gifts carry no repeat_count: a larger count continues,
        # an equal/smaller one adds a new run.
        cumulative = event.get("repeat_count") is not None
        repeat = _positive(event.get("repeat_count")) or 1
        group = event.get("group_id")
        group = str(group) if group not in (None, "", 0, "0") else None
        if viewer["identity"] == "unknown":
            # No sender: only a growing running count of the same gift may continue a line.
            key = "anon|" + gift_key
            line = open_lines.get(key) if cumulative else None
            if line and not count > line["_last"]:
                line = None
        else:
            key = viewer["key"] + "|" + gift_key
            line = open_lines.get(key)
        if line:
            last, now = _at(line["last_at"]), _at(at)
            same_group = group is not None and group == line.get("_group")
            other_group = group is not None and line.get("_group") not in (None, group)
            echo = ended and count <= line["_last"] and not other_group
            restarted = cumulative and (
                other_group
                or (repeat == 1 and not same_group and not echo and count <= line["_last"])
            )
            if (
                line["ended"]
                or restarted
                or (last and now and (now - last).total_seconds() > COMBO_GAP_SECONDS)
            ):
                line = None
        if line is None:
            line = {
                "id": event.get("id"),
                "seq_first": event.get("seq"),
                "first_at": at,
                "viewer_key": viewer["key"],
                "author_id": viewer["author_id"],
                "nickname": viewer["nickname"],
                "nickname_source": viewer["nickname_source"],
                "identity": viewer["identity"],
                **gift,
                "count": 0,
                "frames": 0,
                "event_ids": [],
                "methods": [],
                "_base": 0,
                "_last": 0,
                "_group": group,
            }
            lines.append(line)
            if viewer["identity"] != "unknown" or cumulative:
                # A no-sender light frame never continues a line: don't let it replace an
                # open no-sender combo (same as the page's "gift:anonymous:<id>" rows).
                open_lines[key] = line
        if cumulative:
            line["count"] = max(line["count"], count)
        elif line["frames"] and count > line["_last"]:
            line["count"] = line["_base"] + count  # running count continues
        else:
            line["_base"] = line["count"]
            line["count"] = line["_base"] + count
        line["_last"] = count
        line["_group"] = line["_group"] or group  # same as the page: first group seen
        line["frames"] += 1
        line["ended"] = ended
        line["seq_last"], line["last_at"] = event.get("seq"), at
        if len(line["event_ids"]) < 200:
            line["event_ids"].append(event.get("id"))
        method = event.get("method") or "unknown"
        if method not in line["methods"]:
            line["methods"].append(method)
        if not line["nickname"] and viewer["nickname"]:
            line.update(nickname=viewer["nickname"], nickname_source=viewer["nickname_source"])
    for line in lines:
        line.pop("_base"), line.pop("_last"), line.pop("_group")
        unit = line["unit_diamonds"]
        line["total_diamonds"] = unit * line["count"] if unit is not None else None
        line["tier"] = gift_catalog.tier(line["total_diamonds"])
        line["count_verified"] = False  # frame counts are not reconciled with platform billing
    viewers = {}
    for line in lines:
        row = viewers.setdefault(
            line["viewer_key"],
            {
                "viewer_key": line["viewer_key"],
                "author_id": line["author_id"],
                "nickname": line["nickname"],
                "identity": line["identity"],
                "total_diamonds": 0,
                "value_complete": True,
                "gift_count": 0,
                "lines": 0,
                "gifts": {},
                "first_at": line["first_at"],
                "last_at": line["last_at"],
                "last_seq": line["seq_last"],
            },
        )
        row["nickname"] = row["nickname"] or line["nickname"]
        row["gift_count"] += line["count"]
        row["lines"] += 1
        row["last_at"], row["last_seq"] = line["last_at"], line["seq_last"]
        if line["total_diamonds"] is None:
            row["value_complete"] = False
        else:
            row["total_diamonds"] += line["total_diamonds"]
        gift = row["gifts"].setdefault(
            str(line["gift_id"] or line["gift_name"]),
            {
                "gift_id": line["gift_id"],
                "gift_name": line["gift_name"],
                "count": 0,
                "total_diamonds": 0,
            },
        )
        gift["count"] += line["count"]
        if line["total_diamonds"] is None:
            gift["total_diamonds"] = None
        elif gift["total_diamonds"] is not None:
            gift["total_diamonds"] += line["total_diamonds"]
    viewer_rows = []
    for row in viewers.values():
        row["gifts"] = sorted(
            row["gifts"].values(), key=lambda g: (-(g["total_diamonds"] or 0), -g["count"])
        )
        row["tier"] = gift_catalog.tier(row["total_diamonds"]) if row["total_diamonds"] else None
        viewer_rows.append(row)
    viewer_rows.sort(key=lambda r: (-r["total_diamonds"], r["first_at"] or ""))
    known = [line["total_diamonds"] for line in lines if line["total_diamonds"] is not None]
    totals = {
        "frames": frames,
        "lines": len(lines),
        "gift_count": sum(line["count"] for line in lines),
        "diamonds": sum(known),
        "value_complete": len(known) == len(lines),
        "lines_value_unknown": len(lines) - len(known),
        "lines_name_unknown": sum(
            line["gift_name_source"] in {"unknown", "not_recorded"} for line in lines
        ),
        "lines_sender_unknown": sum(line["identity"] == "unknown" for line in lines),
        "lines_sender_masked": sum(line["identity"] == "masked" for line in lines),
        "viewers": sum(row["identity"] != "unknown" for row in viewer_rows),
    }
    shown = [line for line in lines if (line["seq_last"] or 0) > after_seq]
    return {
        "version": 1,
        "platform": platform,
        "currency": gift_catalog.CURRENCIES.get(platform, "unknown"),
        "after_seq": after_seq,
        "lines": shown[-max_lines:] if max_lines else shown,
        # Oldest lines left out of ``lines`` by the size cap (totals/viewers still count them).
        "lines_truncated": max(0, len(shown) - max_lines) if max_lines else 0,
        "viewers": viewer_rows,
        "totals": totals,
        "catalog": gift_catalog.summary().get(platform),
    }


class GiftLedger:
    """Reads one session's gift frames (and the senders' nicknames) from the store."""

    def __init__(self, store):
        self.store = store

    def read(self, owner, sid, *, platform="douyin", after_seq=0, max_lines=MAX_LINES):
        with self.store.connection() as db:
            return read_ledger(
                db, owner, sid, platform=platform, after_seq=after_seq, max_lines=max_lines
            )


def read_ledger(db, owner, sid, *, platform="douyin", after_seq=0, max_lines=MAX_LINES):
    """``GiftLedger.read`` on an open connection."""
    host = session_host_uid(db, owner, sid)
    gifts = [
        event
        for row in db.execute(
            "SELECT payload FROM live_events WHERE owner=? AND session_id=? "
            "AND json_extract(payload,'$.kind')='gift' ORDER BY seq",
            (owner, sid),
        )
        # Legacy rows of another anchor's gift (PK) are left out.
        if (event := attribute(json.loads(row[0]), host)).get("kind") == "gift"
    ]
    uids = sorted({u for e in gifts if (u := real_uid(e.get("author_id")))})
    names = {}
    for start in range(0, len(uids), 400):
        chunk = uids[start : start + 400]
        for author, nickname in db.execute(
            "SELECT json_extract(payload,'$.author_id'),json_extract(payload,'$.nickname') "
            "FROM live_events WHERE owner=? AND session_id=? "
            "AND json_extract(payload,'$.kind')!='gift' "
            "AND json_extract(payload,'$.nickname') IS NOT NULL "
            f"AND json_extract(payload,'$.author_id') IN ({','.join('?' * len(chunk))}) "
            "ORDER BY seq",
            (owner, sid, *chunk),
        ):
            names[str(author)] = nickname
    return build(gifts, platform=platform, names=names, after_seq=after_seq, max_lines=max_lines)


def gift_info(name, platform=None):
    """Catalog facts for a gift name (advice A3 hook): diamonds per gift, tier, combo.

    ``None`` when the name is not in the bundled list; tries Douyin then Kuaishou
    unless a platform is given. Kuaishou ``diamonds`` are 快币 (same 1 元 = 10 scale); backpack
    / fan-club gifts have no price (None).
    """
    for candidate in (platform,) if platform else gift_catalog.PLATFORMS:
        row = gift_catalog.by_name(candidate, name)
        if row:
            return {
                **row,
                "platform": candidate,
                "tier": gift_catalog.tier(row["diamonds"]),
                "source": "catalog",
            }
    return None


def review_ledger(store, owner, session):
    """Shape the review (R) adapter reads; see side note r-review-gift-adapter.md.

    items: one per ledger line; ``diamonds`` = unit × count, None when the price is
    unknown; ``nickname`` None when the platform gave no name. ``total_diamonds`` sums the
    known values (None when no line has a known value); ``value_complete`` says whether
    every line was priced.
    """
    with store.connection() as db:
        return review_ledger_db(db, owner, session)


def review_ledger_db(db, owner, session):
    """``review_ledger`` on an open connection (assistant context, saved-review refresh)."""
    sid = session.get("id") if isinstance(session, dict) else session
    platform = (session.get("room") or {}).get("platform") if isinstance(session, dict) else None
    ledger = read_ledger(db, owner, sid, platform=platform or "douyin", max_lines=None)
    items = [
        {
            "nickname": line["nickname"],
            "gift_name": line["gift_name"],
            "count": line["count"],
            "diamonds": line["total_diamonds"],
            "at": line["first_at"],
            "event_id": line["id"],
            "identity": line["identity"],
            "tier": line["tier"],
            "price_basis": line.get("price_basis"),
        }
        for line in ledger["lines"]
    ]
    known = [item["diamonds"] for item in items if item["diamonds"] is not None]
    return {
        "items": items,
        "total_diamonds": sum(known) if known else None,
        "value_complete": ledger["totals"]["value_complete"],
        "frames": ledger["totals"]["frames"],
        "currency": ledger["currency"],
        "unit": gift_catalog.unit(platform or "douyin"),
        "source": "ledger",
    }
