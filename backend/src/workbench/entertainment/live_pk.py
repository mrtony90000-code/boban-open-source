"""Douyin PK / co-host (连麦) signalling → per-frame ``pk`` facts and a per-room ``pk_state``.

Only known fields on the wire are decoded; anything else stays absent rather than guessed.

``decode_pk(method, value)`` is stateless and returns a compact dict (or None).
``PkTracker(host_uid)`` turns those facts into ``pk_state`` events from our
host's point of view (ours/theirs), emitted only when something changed.
"""

from __future__ import annotations

import re

from .live_wire import PK_METHODS as WIRE_PK_METHODS
from .live_wire import WireError, fields, first, text

PK_METHODS = WIRE_PK_METHODS
UID_MAX = 2**63 - 1


def _sub(value, key):
    raw = first(value, key)
    if not isinstance(raw, bytes):
        return None
    try:
        return fields(raw)
    except WireError:
        return None


def _subs(value, key, limit=16):
    out = []
    for raw in value.get(key, [])[:limit]:
        if isinstance(raw, bytes):
            try:
                out.append(fields(raw))
            except WireError:
                continue
    return out


def _uid(value):
    if type(value) is int and 0 < value <= UID_MAX:
        return str(value)
    if isinstance(value, bytes) and value.isdigit() and len(value) <= 20:
        return value.decode()
    return None


def _stored_uid(value):
    """A uid / id as written in a stored pk_state (decimal string)."""
    return isinstance(value, str) and value.isdigit() and len(value) <= 20


def _iso_ms(value):
    from datetime import datetime

    try:
        return int(datetime.fromisoformat(str(value)).timestamp() * 1000)
    except ValueError:
        return None


def _int(value, maximum=10**12):
    return value if type(value) is int and 0 <= value <= maximum else None


def _ms(value):
    """Epoch milliseconds, accepted as varint or decimal string."""
    if isinstance(value, bytes) and value.isdigit() and len(value) <= 15:
        value = int(value)
    return value if type(value) is int and 10**12 <= value < 10**14 else None


# Q2-38: an anchor name sometimes arrives with a status tail
# (「小鱼（唱歌）开播了」); the opponent is 「小鱼（唱歌）」.
_NAME_TAIL = re.compile(r"\s*(?:正在直播中?|开播了|开播啦|直播中|已开播)[!！~～。.]*$")


def _name(value, limit=40):
    if not isinstance(value, bytes):
        return None
    name = text(value, limit)
    if not name:
        return name
    return _NAME_TAIL.sub("", name) or name


def _contributors(entries, uid_key, score_key, name_key, limit=3):
    out = []
    for entry in entries[:limit]:
        name = _name(first(entry, name_key))
        score = _int(first(entry, score_key))
        if name:
            out.append({"nickname": name, **({"score": score} if score is not None else {})})
    return out


def _scores(entries, score_key, uid_key):
    scores = {}
    for entry in entries:
        uid, score = _uid(first(entry, uid_key)), _int(first(entry, score_key))
        if uid and score is not None:
            scores[uid] = score
    return scores


def _battle_setting(setting):
    if not setting:
        return {}
    out = {}
    if (battle := _uid(first(setting, 2))) is not None:
        out["battle_id"] = battle
    if (start := _ms(first(setting, 3))) is not None:
        out["start_ms"] = start
    if (duration := _int(first(setting, 4), 7200)) is not None:
        out["duration_s"] = duration
    if (channel := _uid(first(setting, 6))) is not None:
        out["channel_id"] = channel
    if (punish := _int(first(setting, 19), 3600)) is not None:
        out["punish_s"] = punish
    if (finish := _ms(first(setting, 20))) is not None:
        out["finish_ms"] = finish
    return out


def _anchors(entries):
    """LinkMessage linked users: (uid, nickname) for every anchor on the link.

    Two layouts are seen: ``entry.1 = user`` and (a link start)
    ``entry.1[] = {1: user, 3: link id, …}`` — every linked anchor one level deeper.
    """
    out = {}
    for entry in entries:
        for item in _subs(entry, 1):
            user = _sub(item, 1) if isinstance(first(item, 1), bytes) else item
            if not user:
                continue
            uid, name = _uid(first(user, 1)), _name(first(user, 3), 80)
            if uid:
                out[uid] = name
    return out


def _mic_users(entries):
    """uid → nickname of everyone on the 连麦 list (LinkMessage type 12)."""
    out = {}
    for entry in entries:
        user = _sub(entry, 1)
        uid = _uid(first(user, 1)) if user else None
        if uid:
            out[uid] = _name(first(user, 3), 80)
    return out


def decode_pk(method, value):
    """Return a compact PK fact dict for one decoded message body, or None."""
    if method not in PK_METHODS:
        return None
    sent = None
    common = _sub(value, 1)
    if common:
        sent = _ms(first(common, 4))
    fact = {"signal": method, **({"sent_ms": sent} if sent else {})}
    if method in ("LinkMicMethod", "WebcastLinkMicMethod"):
        kind = _int(first(value, 2), 10_000)
        fact["message_type"] = kind
        if (channel := _uid(first(value, 8))) is not None:
            fact["channel_id"] = channel
        if (battle := _uid(first(value, 104))) is not None:
            fact["battle_id"] = battle
        scores = _scores(_subs(value, 17), 1, 2)
        if scores:
            fact["scores"] = scores
    elif method == "WebcastLinkMicBattleMethod":
        fact.update(_battle_setting(_sub(value, 2)))
        fact["event"] = "battle_start"
        names = {}
        for entry in _subs(value, 6):
            uid, info = _uid(first(entry, 1)), _sub(entry, 2)
            user = _sub(info, 1) if info else None
            if uid:
                names[uid] = _name(first(user, 2), 80) if user else None
        if names:
            fact["anchors"] = names
    elif method == "WebcastBattleStatusMessage":
        # 2 channel, 3 battle, 4 status, 6 duration s, 7 punish s, 8 start ms, 9 finish ms.
        if (channel := _uid(first(value, 2))) is not None:
            fact["channel_id"] = channel
        if (battle := _uid(first(value, 3))) is not None:
            fact["battle_id"] = battle
        fact["status"] = _int(first(value, 4), 100)
        for key, name, maximum in ((6, "duration_s", 7200), (7, "punish_s", 3600)):
            if (number := _int(first(value, key), maximum)) is not None:
                fact[name] = number
        for key, name in ((8, "start_ms"), (9, "finish_ms")):
            if (stamp := _ms(first(value, key))) is not None:
                fact[name] = stamp
    elif method in ("WebcastLinkMicBattleFinishMethod", "WebcastBattleEndPunishMessage"):
        fact.update(_battle_setting(_sub(value, 2)))
        fact["event"] = "battle_finish" if "Finish" in method else "punish_end"
        results = {}
        for entry in _subs(value, 4):
            uid, score = _uid(first(entry, 2)), _int(first(entry, 1))
            if uid and score is not None:
                results[uid] = {"score": score, "win_status": _int(first(entry, 16), 10)}
        if results:
            fact["results"] = results
        armies = {}
        for entry in _subs(value, 3):
            uid = _uid(first(entry, 1))
            if uid:
                armies[uid] = _contributors(_subs(entry, 2), 1, 4, 2)
        if armies:
            fact["assists"] = armies
        names = {}
        for entry in _subs(value, 12):
            uid, user = _uid(first(entry, 1)), _sub(entry, 2)
            inner = _sub(user, 1) if user else None
            name = _name(first(inner, 2), 80) if inner else None
            if uid and name:
                names[uid] = name
        if names:
            fact["anchors"] = names
    elif method == "WebcastLinkMicArmiesMethod":
        armies = {}
        for entry in _subs(value, 2):
            uid, group = _uid(first(entry, 1)), _sub(entry, 2)
            if uid and group:
                armies[uid] = _contributors(_subs(group, 1), 1, 2, 3)
        if armies:
            fact["assists"] = armies
    elif method == "WebcastLinkMessage":
        fact["message_type"] = _int(first(value, 2), 10_000)
        if (channel := _uid(first(value, 3))) is not None:
            fact["channel_id"] = channel
        # Observed: 6 = link started (field 9 lists every linked anchor);
        # 7 = anchors leaving (field 10 → leaving users, may be our own host);
        # 11 = follows 7 (meaning unknown, ignored); 2 = link closed.
        anchors = _anchors(_subs(value, 9))
        # -5 (frames captured in a 九宫格 room): 12 = the whole 连麦 list,
        # field 14 → repeated 4 {1: user, 10: seat}; re-sent every few seconds and on join.
        # Our own host is in it (seat 1). An empty list is a snapshot too (everyone left).
        if fact["message_type"] == 12 and isinstance(first(value, 14), bytes):
            change = _sub(value, 14)
            if change is not None:
                fact["mic_users"] = _mic_users(_subs(change, 4, 32))
        leaving = {}
        for linked in _subs(value, 10, 4):
            leaving.update(_anchors(_subs(linked, 2)))
        if anchors:
            fact["anchors"] = anchors
        if leaving:
            fact["leaving"] = leaving
    elif method == "WebcastAnchorLinkmicSilenceMessage":
        fact["silence_type"] = _int(first(value, 2), 100)
        fact["silenced_uid"] = _uid(first(value, 3))
        fact["operator_uid"] = _uid(first(value, 4))
    elif method == "WebcastLinkerContributeMessage":
        fact["anchor_uid"] = _uid(first(value, 2))
        fact["contributors"] = [
            {"nickname": name}
            for entry in _subs(value, 4, 5)
            if (name := _name(first(entry, 4))) and name != "账号已注销"
        ]
    elif method == "WebcastProfitGameStatusMessage":
        fact["status"] = _int(first(value, 2), 100)
        if (channel := _uid(first(value, 19))) is not None:
            fact["channel_id"] = channel
    return fact


WIN_STATUS = {1: "win", 2: "lose", 3: "draw"}
SCORE_EMIT_SECONDS = 10
# A battle whose start frame arrived within this long of its start time shows 0:0.
START_SCORE_MS = 15_000
# A state carried over a reconnect (no frame yet on the new connection) is dropped when
# nothing confirms it: a battle after its own end + punishment + this margin, a plain
# link after RESUME_LINK_SECONDS without a frame about that link. A link inferred from a
# mute frame alone is held the same way until a link / battle frame confirms it.
RESUME_MARGIN_SECONDS = 30
RESUME_LINK_SECONDS = 600
ACTIVE_PHASES = ("linkmic", "battle", "punish", "ended")


class PkTracker:
    """Fold per-frame PK facts into host-relative ``pk_state`` events.

    One tracker per events connection; ``host_uid`` is the verified room owner.
    ``feed(fact, now_ms)`` returns a ``pk_state`` event dict when the visible state
    changed (phase, opponent, result, or a score change at most every 10 s).
    """

    def __init__(self, host_uid):
        self.host = str(host_uid) if host_uid else None
        self.state = {"phase": "idle"}
        self.last_emit_ms = 0
        self.seq = 0
        self.battle = {}
        self.past_battles = []
        self.score_pending = False
        self.resumed_at_ms = None  # set while a carried-over state awaits its first frame
        self.seen_ms = None  # last time a carried-over link was seen live
        self.inferred_link = False  # the provisional state came from a mute frame alone
        # The battle of the last closed link. Not a past battle: frames of the running
        # battle after a stray close still count; only its ending frames are ignored.
        self.closed_battle_id = None

    def resume(self, stored, now_ms):
        """Carry the session's last stored state over a new events connection.

        Production: the old reset to idle on every new window showed
        "no PK" for 2.5 minutes of a running battle (no frame arrives without gifts). The
        next frame confirms or replaces this state; ``tick`` drops it when nothing does.
        """
        if self.host is None or not isinstance(stored, dict):
            return
        if stored.get("phase") not in ACTIVE_PHASES:
            return
        state = {"phase": stored["phase"]}
        opponent = stored.get("opponent")
        if isinstance(opponent, dict) and _stored_uid(opponent.get("uid")):
            state["opponent"] = {
                k: opponent[k] for k in ("uid", "nickname", "count") if k in opponent
            }
        for key in ("score", "result", "assists", "opponent_muted"):
            if key in stored:
                state[key] = stored[key]
        self.state = state
        battle = {}
        if _stored_uid(stored.get("battle_id")):
            battle["battle_id"] = stored["battle_id"]
        if _ms(stored.get("ends_ms")):
            battle["ends_ms"] = stored["ends_ms"]
        if _int(stored.get("punish_s"), 3600) is not None:
            battle["punish_s"] = stored["punish_s"]
        if _ms(stored.get("start_ms")):
            battle["start_ms"] = stored["start_ms"]
        if stored["phase"] in ("punish", "ended"):
            battle["finished"] = True
        ends, punish = battle.get("ends_ms"), battle.get("punish_s")
        if state["phase"] == "battle" and ends and punish and now_ms >= ends:
            # The fight ended during the gap: we are in its punishment now.
            state["phase"] = "punish"
            battle.update(ends_ms=ends + punish * 1000, finished=True)
        self.battle = battle
        past = stored.get("past_battles")
        if isinstance(past, list):
            self.past_battles = [b for b in past if _stored_uid(b)][-32:]
        self.resumed_at_ms = now_ms
        self.inferred_link = False
        # The link window counts from when the state was last seen live, not from now.
        self.seen_ms = _iso_ms(stored.get("at")) or now_ms

    def _resume_expiry_ms(self):
        ends, punish = self.battle.get("ends_ms"), self.battle.get("punish_s") or 0
        margin = RESUME_MARGIN_SECONDS * 1000
        if ends and self.state["phase"] == "battle":
            return ends + punish * 1000 + margin
        if ends and self.state["phase"] == "punish":
            return ends + margin
        return (self.seen_ms or self.resumed_at_ms) + RESUME_LINK_SECONDS * 1000

    def _confirms(self, fact, before):
        """Does this frame prove the carried-over / inferred state is still current?"""
        if before.get("phase") != self.state.get("phase"):
            return True  # the state moved on: it is now built from live frames
        battle = self.battle.get("battle_id")
        if fact.get("battle_id") and fact["battle_id"] == battle:
            return True
        if self.host in (fact.get("scores") or {}) and fact.get("battle_id") in (None, battle):
            return True
        if self.state.get("phase") == "battle":
            return False  # a link frame does not prove the battle is still on
        # Mute frames do not confirm: a late burst can follow the close of the link.
        opponent = (self.state.get("opponent") or {}).get("uid")
        return bool(opponent and opponent in (fact.get("anchors") or {}))

    def tick(self, now_ms):
        """Called while no frame arrives: drop a carried-over state nothing confirmed."""
        if self.resumed_at_ms is None:
            return None
        if now_ms < max(
            self._resume_expiry_ms(), self.resumed_at_ms + RESUME_MARGIN_SECONDS * 1000
        ):
            return None
        self.resumed_at_ms = None
        return self.close(now_ms, "resume_unconfirmed")

    def _opponent(self, uids, names=None):
        names = names or {}
        others = [uid for uid in uids if uid != self.host]
        if not others or self.host is None:
            return
        opponent = dict(self.state.get("opponent") or {})
        # Stay with the current opponent while they are still linked (3+ anchors).
        uid = opponent.get("uid") if opponent.get("uid") in others else others[0]
        if opponent.get("uid") != uid:
            opponent = {"uid": uid}
            self.state.pop("opponent_muted", None)  # a mute applied to someone else
        if names.get(uid):
            opponent["nickname"] = names[uid]
        opponent["count"] = max(len(others), opponent.get("count", 0))
        self.state["opponent"] = opponent

    def _scores(self, scores):
        if self.host is None or self.host not in scores:
            return False
        theirs = [score for uid, score in scores.items() if uid != self.host]
        score = {"ours": scores[self.host], "theirs": max(theirs) if theirs else 0}
        changed = score != self.state.get("score")
        self.state["score"] = score
        self._opponent(scores)
        return changed

    def _timing(self, fact):
        """Track the current battle's timing; True when ``fact`` opens a new battle."""
        battle = fact.get("battle_id")
        fresh = bool(battle and battle != self.battle.get("battle_id"))
        if fresh:
            if self.battle.get("battle_id"):
                self.past_battles = (self.past_battles + [self.battle["battle_id"]])[-32:]
            self.battle = {}
            # A new battle never inherits the previous one's result, score or assists.
            for key in ("result", "score", "assists"):
                self.state.pop(key, None)
        for key in ("battle_id", "start_ms", "duration_s", "punish_s", "finish_ms"):
            if key in fact:
                self.battle[key] = fact[key]
        return fresh

    def _ends_ms(self):
        """Epoch ms when the current battle / punishment countdown ends, if known."""
        phase = self.state["phase"]
        start, duration = self.battle.get("start_ms"), self.battle.get("duration_s")
        if phase == "battle" and start and duration:
            return start + duration * 1000
        finish, punish = self.battle.get("finish_ms"), self.battle.get("punish_s")
        if phase == "punish" and finish and punish:
            return finish + punish * 1000
        if phase in ("battle", "punish"):
            return self.battle.get("ends_ms")  # carried over a reconnect
        return None

    def _seconds_left(self, now_ms):
        ends = self._ends_ms()
        return None if ends is None else max(0, (ends - now_ms) // 1000)

    def _just_started(self, now_ms):
        """We saw this battle open (not joined mid-way after a reconnect or resume)."""
        start = self.battle.get("start_ms")
        return bool(start and self.resumed_at_ms is None and abs(now_ms - start) <= START_SCORE_MS)

    def _early_end(self, fact, now_ms):
        """BattleStatus 3 right at the finish (not after a punishment) = ended early."""
        finish = fact.get("finish_ms") or self.battle.get("finish_ms")
        return bool(finish and abs(now_ms - finish) <= 5_000)

    def feed(self, fact, now_ms):
        if not fact or self.host is None:
            return None
        if "scores" in fact and self.host not in fact["scores"] and "battle_id" in fact:
            # Another pair's battle in a 3+ anchor link: not ours, never a new battle.
            fact = {k: v for k, v in fact.items() if k != "battle_id"}
        battle = fact.get("battle_id")
        if battle and battle in self.past_battles:
            return None  # late frame about a battle that has already been replaced
        before_battle = self.battle.get("battle_id")
        closing_signal = fact["signal"] in (
            "WebcastLinkMicBattleFinishMethod",
            "WebcastBattleEndPunishMessage",
        ) or (fact["signal"] == "WebcastBattleStatusMessage" and fact.get("status") in (2, 3))
        missed_start = (
            fact["signal"] == "WebcastLinkMicBattleFinishMethod"
            and self.host in (fact.get("results") or {})
            and (self.battle.get("finished") or self.state["phase"] not in ("battle", "punish"))
            # A repeated result of the battle whose link just closed is not a missed one.
            and not (battle and battle == self.closed_battle_id)
        )  # our own result for a battle whose start we never saw: it does count
        if (
            closing_signal
            and not missed_start
            and self.state["phase"] == "idle"
            and not self.state.get("opponent")
        ):
            # The end (result, punishment, punishment end) of a battle whose link already
            # closed, or of one we never saw: never reopens a link (a late
            # BattleStatus one second after the close showed 「连麦中」 for 8.5 minutes).
            return None
        if (
            battle
            and before_battle
            and battle != before_battle
            and closing_signal
            and not missed_start
        ):
            # The end of some other battle (e.g. replayed after a reconnect) never ends or
            # replaces the one running now; battle ids are not ordered, so only a start,
            # a running status or our own score opens a new battle.
            return None
        before = dict(self.state)
        inferred = False
        signal = fact["signal"]
        fresh = self._timing(fact)
        if "scores" in fact and self._scores(fact["scores"]):
            self.score_pending = True
        if "anchors" in fact:
            self._opponent(list(fact["anchors"]), fact["anchors"])
        status = fact.get("status") if signal == "WebcastBattleStatusMessage" else None
        if status is not None:
            self.battle["status"] = status
        if status in (2, 3) or signal in (
            "WebcastLinkMicBattleFinishMethod",
            "WebcastBattleEndPunishMessage",
        ):
            self.battle["finished"] = True
        if signal == "WebcastLinkMicBattleMethod" or status == 1:
            if (
                self.state["phase"] != "battle"
                and not fresh
                and self.battle.get("finished")
                and "start_ms" not in fact
                and not fact.get("battle_id")  # a late frame of the finished fight keeps it
            ):
                # a next fight seen without its id or start time must
                # not count from the finished one's start.
                self.battle.pop("start_ms", None)
            self.state["phase"] = "battle"
        elif signal in ("LinkMicMethod", "WebcastLinkMicMethod") and self.host in (
            fact.get("scores") or {}
        ):
            if battle and (
                fresh
                or (self.state["phase"] in ("idle", "linkmic") and not self.battle.get("finished"))
            ):
                self.state["phase"] = "battle"
        elif signal == "WebcastLinkMicBattleFinishMethod" or status == 2:
            results = fact.get("results") or {}
            if self.host in results:
                ours = results[self.host]
                self.state["result"] = WIN_STATUS.get(ours.get("win_status"), "unknown")
                theirs = [r["score"] for uid, r in results.items() if uid != self.host]
                self.state["score"] = {
                    "ours": ours["score"],
                    "theirs": max(theirs) if theirs else 0,
                }
                self._opponent(list(results), fact.get("anchors"))
            ended = self.battle.get("status") == 3 or not self.battle.get("punish_s")
            if self.state["phase"] != "ended":
                self.state["phase"] = "ended" if ended else "punish"
        elif signal == "WebcastBattleEndPunishMessage" or status == 3:
            # status 3 closes a battle early (no punishment) or ends the punishment;
            # the explicit punishment-end frame (hosts may cut it short) never means early.
            if self.state["phase"] == "battle" or (
                status == 3 and self.state["phase"] == "punish" and self._early_end(fact, now_ms)
            ):
                self.state["phase"] = "ended"
            else:
                self.state["phase"] = "linkmic"
                for key in ("result", "score", "assists"):
                    self.state.pop(key, None)
        elif signal == "WebcastAnchorLinkmicSilenceMessage":
            silenced = fact.get("silenced_uid")
            if (
                fact.get("operator_uid") == self.host
                and fact.get("silence_type") == 1
                and silenced
                and silenced != self.host
                and not self.state.get("opponent")
            ):
                # Our host mutes another anchor: we are linked with them, even when the link
                # frames were missed (e.g. during a reconnect). Provisional like a resumed
                # state: dropped unless a link / battle frame confirms it (a late frame after
                # the link closed must not leave a link that never ends).
                self._opponent([silenced])
                if self.resumed_at_ms is None:
                    self.resumed_at_ms = self.seen_ms = now_ms
                    self.inferred_link = True
                inferred = True
            opponent = (self.state.get("opponent") or {}).get("uid")
            if (
                opponent
                and fact.get("operator_uid") == self.host
                and fact.get("silenced_uid") == opponent
            ):
                muted = {1: True, 2: False}.get(fact.get("silence_type"))
                if muted is not None:
                    self.state["opponent_muted"] = muted
        elif signal == "WebcastLinkMessage":
            opponent = (self.state.get("opponent") or {}).get("uid")
            leaving = fact.get("leaving") or {}
            others = (self.state.get("opponent") or {}).get("count", 1)
            if fact.get("message_type") == 2 or self.host in leaving:
                return self.close(now_ms, "link_closed")
            if opponent and opponent in leaving:
                if others <= 1:
                    return self.close(now_ms, "link_closed")
                # Multi-anchor link: forget this opponent; the next frame names another.
                self.state.pop("opponent", None)
                self.state.pop("opponent_muted", None)
            if fact.get("anchors") and self.state["phase"] == "idle":
                self.state["phase"] = "linkmic"
        if self.resumed_at_ms is not None and not inferred and self._confirms(fact, before):
            self.resumed_at_ms = None
        elif (
            self.resumed_at_ms is not None
            and not inferred
            and not self.inferred_link
            and signal == "WebcastAnchorLinkmicSilenceMessage"
            and fact.get("operator_uid") == self.host
            and fact.get("silenced_uid") == (self.state.get("opponent") or {}).get("uid")
        ):
            self.seen_ms = now_ms  # our host (un)mutes that anchor: the link is still on
        if "assists" in fact and self.host in fact["assists"]:
            self.state["assists"] = fact["assists"][self.host][:3]
        if self.state["phase"] == "idle" and self.state.get("opponent"):
            self.state["phase"] = "linkmic"
        if (
            self.state["phase"] == "battle"
            and "score" not in self.state
            and self._just_started(now_ms)
        ):
            # The platform sends the first score only with the first gift (often 1–3
            # minutes in); a battle we saw start is 0:0 until then (C8).
            self.state["score"] = {"ours": 0, "theirs": 0}
        quiet = ("score", "assists")
        changed = {k: v for k, v in self.state.items() if k not in quiet} != {
            k: v for k, v in before.items() if k not in quiet
        } or (  # a rematch with the same opponent is news
            self.state["phase"] in ("battle", "punish", "ended")
            and self.battle.get("battle_id") != before_battle
        )
        # Score-only changes: at most one write per 10 s, but never lost — a pending
        # change is written by the next frame after the window.
        if not changed and not (
            self.score_pending and now_ms - self.last_emit_ms >= SCORE_EMIT_SECONDS * 1000
        ):
            return None
        return self._emit(now_ms, signal)

    def close(self, now_ms, reason="link_closed"):
        """The link ended (or the connection dropped): back to idle once."""
        self.resumed_at_ms = None
        if self.battle.get("battle_id"):
            self.closed_battle_id = self.battle["battle_id"]
        if self.state["phase"] == "idle" and not self.state.get("opponent"):
            return None
        self.state = {"phase": "idle"}
        self.battle = {}
        return self._emit(now_ms, reason)

    def _emit(self, now_ms, cause):
        self.last_emit_ms = now_ms
        self.score_pending = False
        self.seq += 1
        state = {k: v for k, v in self.state.items()}
        ends = self._ends_ms()
        if ends is not None:
            state["seconds_left"] = max(0, (ends - now_ms) // 1000)
            # Absolute end of the current countdown (battle or punishment), so a reader
            # (the live page, a later reconnect) does not depend on when this was written.
            state["ends_ms"] = ends
        if self.battle.get("punish_s") is not None and state["phase"] == "battle":
            state["punish_s"] = self.battle["punish_s"]
        if self.battle.get("start_ms") and state["phase"] == "battle":
            # the platform's own start of this fight, so a reader knows how long
            # it has run even when it joined late (reconnect, resume) — not when we first saw it.
            state["start_ms"] = self.battle["start_ms"]
        if self.battle.get("battle_id"):
            state["battle_id"] = self.battle["battle_id"]
        if self.past_battles:
            # Carried over a reconnect: battle ids are not ordered (one real battle
            # rematch got a smaller id), so the replaced ones are remembered explicitly.
            state["past_battles"] = self.past_battles[-8:]
        opponent = state.get("opponent")
        name = (opponent or {}).get("nickname")
        text_value = {
            "idle": "连麦/PK 已结束",
            "linkmic": f"正在和{name or '其他主播'}连麦",
            "battle": f"PK 中（对手：{name}）" if name else "PK 中",
            "punish": "PK 结束，惩罚时间",
            "ended": "PK 结束",
        }.get(state["phase"], "PK 状态更新")
        if state.get("score") and state["phase"] in ("battle", "punish", "ended"):
            text_value += f"，比分 {state['score']['ours']}:{state['score']['theirs']}"
        if state.get("result") and state["phase"] in ("punish", "ended"):
            text_value += {"win": "，我方赢", "lose": "，我方输", "draw": "，平局"}.get(
                state["result"], ""
            )
        return {
            "kind": "pk_state",
            "source": "douyin_wss",
            "method": "local.pk_tracker",
            "source_id": f"pk_state:{state.get('battle_id', 'link')}:{self.seq}:{now_ms}",
            "text": text_value,
            "nickname": None,
            "nickname_status": "not_applicable",
            "pk": state,
            "pk_cause": cause,
        }
