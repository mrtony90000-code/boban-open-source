"""Program-computed facts for the post-live review (复盘 v3).

Everything here is counted from saved records; nothing calls a model. The digest feeds two
readers: the page (numbers, curve, viewers, advice use) and the review model, which only
writes conclusions about the candidate moments / questions listed here and must cite their
short ids (``e<seq>`` for an event or transcript, ``a<n>`` for an advice card).
"""

from __future__ import annotations

import math
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta, timezone

from . import advice_v2 as v2

SHANGHAI = timezone(timedelta(hours=8))
MASKED_IDS = {"111111", "0", "", "None", "null"}
INTERACTION = ("chat", "social", "fanclub", "gift")

KIND_LABELS = {
    "reply": "接观众的话",
    "topic": "主动起话题",
    "smooth": "冷场救场",
    "follow_guide": "引导关注/加团",
    "companion": "陪伴带播",
}
HOOK_LABELS = {
    "gift": "引导送礼",
    "fanclub": "引导加粉丝团",
    "follow": "引导关注",
    "share": "引导分享",
    "retain": "留住观众",
}
# PK / 连麦 phases (P's pk_state): while linked, the mix carries the other anchor's voice too.
LINKED = {"linkmic", "matching", "battle", "double", "punish", "ended"}
BATTLE = {"battle", "double", "punish", "ended"}
# Words the review must not use about a stretch in which someone was heard (F1).
SILENT = re.compile(
    r"[^，。；！？,;!?]*(没出声|没声音|没有声音|没说话|没有说话|没开口|未开口|未出声|没吭声|一言不发)[^，。；！？,;!?]*[，。；！？,;!?]?"
)
WELCOME = re.compile(r"欢迎")  # 「欢迎@某某」 templates; a viewer's own 「我来了」 is not one
# F12: what happens in the last minute before she stops is never 「没接住」/「没答谢」.
END_GRACE_SECONDS = 60
LIKES_PER_MINUTE = 2  # a stretch with at least this many like frames per minute is not "cold"
RESULT_WORDS = {"win": "赢", "lose": "输", "draw": "平"}
QUESTION = re.compile(
    r"[?？]|(吗|呢|么|嘛|没|不)[~～!！。.\s]*$|什么|怎么|咋|为啥|为什么|几[点岁个号天]|哪|多少|是不是|能不能|可不可以|有没有|会不会"
)
EMOJI_CODE = re.compile(r"\[[^\[\]]{1,8}\]")
# R-2: interjections and rhetorical questions look like questions but ask nothing of her
# (「真的假的呀」「难道不是吗」).
EXCLAIM_ONLY = re.compile(r"天哪|天呐|天啊|我的天|妈呀|我滴妈|哪里哪里|哪儿跟哪儿|哪有哪有")
# Rhetorical whatever the punctuation: nobody waits for an answer to these.
RHETORICAL = re.compile(
    r"难道(?![^?？]*[?？])|还用(?:说|问)|怎么可能|岂不|何必|这还用|"
    r"[还都这](?:还)?(?:听|看)不(?:懂|明白|出来)|能不懂"
)
# Rhetorical only when nothing else in the line asks (「今晚搞什么活动？」 is a real ask).
RHETORICAL_BARE = re.compile(
    r"(?:搞什么|(?<!是)不是吧|什么鬼|啥玩意|干什么呢你)[!！~～。.\s]*$|不就是|怎么会不|"
    r"谁不(?:知道|想|爱|喜欢)|哪有(?!人|没|卖|地方|什么|啥)"
)
ASK_WORD = re.compile(
    r"[?？]|吗|什么|怎么|咋|为啥|为什么|几[点岁个号天时]|多少|多大|是不是|能不能|可不可以|"
    r"有没有|会不会|谁|(?<![天有])哪(?!里哪里|有哪有)"
)
# R-4: 场控 / 数据号 spend their chats asking the room to follow, like and light the fan badge,
# thank gifters, welcome newcomers and post the room's rules. Ordinary fans' 「点赞」「人气」
# are left out on purpose.
HYPE = re.compile(
    r"点(?:个|一下|下|一点)?关注|亮(?:个|一下|下)?(?:灯牌|牌子)|送(?:一下|下|送)?灯牌|"
    r"做(?:一下|下|个)?数据|点(?:点|个|一下)赞|扣\s*[1１一]|刷(?:一波|起来)|"
    r"加(?:个|下)?(?:团|粉丝团)|冲(?:一波|榜|个榜)|上热门|把.{0,6}(?:打|刷)在公屏|"
    r"分享(?:一下)?直播间|感谢.{0,12}(?:支持|礼物|千分|大哥)|欢迎(?:新)?(?:进来|来到)|"
    r"上麦|麦序|不要看公屏|心愿单|团热度"
)
HYPE_MIN_CHATS = 3
HYPE_SHARE = 0.6
HYPE_SUPPORTER_SHARE = 0.8


def like_taps(event):
    """How many taps one like message carries (平台的 likes_increment); 1 when it is missing."""
    value = ((event or {}).get("metrics") or {}).get("likes_increment")
    return value if type(value) is int and value > 0 else 1


def not_a_question(text):
    """R-2 / ⑬: sticker-only lines, exclamations and rhetorical questions are not left
    unanswered by her; the model also marks playful ones (``kind=joke``)."""
    bare = EMOJI_CODE.sub("", str(text or "")).strip()
    words = re.sub(r"[^\w]", "", bare)
    if len(words) < 2:
        return True
    if RHETORICAL.search(bare):
        return True
    if RHETORICAL_BARE.search(bare) and not re.search(r"[?？]", bare):
        return True  # 「搞什么」「不是吧」 at the end, no question mark
    if ASK_WORD.search(bare):
        return False
    # No ask word left: an interjection or 「太好听了吧！」.
    return bool(EXCLAIM_ONLY.search(bare) or re.search(r"[!！]", bare))


def parse(value):
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def clock(moment):
    return moment.astimezone(SHANGHAI).strftime("%H:%M") if moment else ""


def span_text(seconds):
    """'14 分 20 秒' / '45 秒' (F2: no rounding a 14:20 session up to 15 minutes)."""
    seconds = max(0, int(seconds))
    minutes, rest = divmod(seconds, 60)
    if not minutes:
        return f"{rest} 秒"
    return f"{minutes} 分 {rest} 秒" if rest else f"{minutes} 分钟"


def whole(value):
    """Online counts are people: shown as whole numbers."""
    return None if value is None else int(round(value))


def short(text, limit=90):
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def sid_seq(event):
    seq = event.get("seq")
    if type(seq) is int:
        return seq
    tail = str(event.get("id", "")).rsplit(":", 1)[-1]
    return int(tail) if tail.isdigit() else None


def note_badges(row, event):
    """keep a viewer's highest verified 财富等级 / 粉丝团等级 and an avatar."""
    from .live_wire import MASKED_IDS, pay_grade_of

    grade = pay_grade_of(event)
    if grade is not None:
        row["grade"] = max(row.get("grade") or 0, grade)
    club = event.get("fanclub_level")
    if type(club) is int and 0 < club <= 100:
        row["fanclub_level"] = max(row.get("fanclub_level") or 0, club)
    url = event.get("avatar_url")
    aid = str(event.get("author_id") or "")
    if isinstance(url, str) and aid.strip("0") and aid not in MASKED_IDS:
        row["avatar_url"] = url


def is_masked_room(chats):
    names = [str(e.get("nickname") or "") for e in chats]
    return bool(names) and sum("***" in n for n in names) >= 0.6 * len(names)


def bigrams(text):
    text = re.sub(r"[^\w一-鿿]", "", str(text or ""))
    return {text[i : i + 2] for i in range(len(text) - 1)}


def spoken_match(say, transcript_text):
    """Share of the card's character pairs that the streamer then said (cheap, explainable)."""
    want = bigrams(say)
    if len(want) < 4:
        return 0.0, 0
    got = want & bigrams(transcript_text)
    return len(got) / len(want), len(got)


# 可用率：一条建议算「说出来了」，要求出卡后 150 秒内
# 主播自己说的话里，卡上的二字组至少 4 个、至少占 25% 是出卡前 150 秒她没说过的。
# 只看「出卡后」会把卡片复述她刚说过的话也算进去：所以要
# 去掉出卡前已经说过的内容。
ADOPT_WINDOW = timedelta(seconds=150)
ADOPT_NOVEL_RATIO = 0.25
ADOPT_NOVEL_MIN = 4
PLACEBO_SHIFT = timedelta(seconds=600)


def said_after(say, before, after):
    """(share, count) of the card's character pairs she said after the card but not before.

    ``before`` / ``after`` are iterables of her own words (strings) in the two windows."""
    want = bigrams(say)
    if len(want) < 4:
        return 0.0, 0
    heard_after = set().union(*(bigrams(x) for x in after)) if after else set()
    heard_before = set().union(*(bigrams(x) for x in before)) if before else set()
    novel = (want & heard_after) - heard_before
    return len(novel) / len(want), len(novel)


def is_said(say, before, after):
    share, count = said_after(say, before, after)
    return share >= ADOPT_NOVEL_RATIO and count >= ADOPT_NOVEL_MIN


class SpeechTimeline:
    """Her own words by arrival time, for ``is_said`` windows (sung lyrics left out)."""

    def __init__(self, pieces):
        rows = sorted((m, t) for m, t in pieces if m and str(t or "").strip())
        self.times = [m for m, _ in rows]
        self.texts = [t for _, t in rows]

    def __bool__(self):
        return bool(self.times)

    def between(self, lo, hi, *, closed_lo=False):
        """Texts that arrived in (lo, hi] (or [lo, hi] with ``closed_lo``)."""
        bisect_lo = bisect_left if closed_lo else bisect_right
        return self.texts[bisect_lo(self.times, lo) : bisect_right(self.times, hi)]

    def said(self, say, moment):
        before = self.between(moment - ADOPT_WINDOW, moment, closed_lo=True)
        after = self.between(moment, moment + ADOPT_WINDOW)
        return is_said(say, before, after)

    def placebo(self, say, moment):
        """The same test 10 minutes later (or earlier near the end); None when neither fits
        inside the stretch she was heard. Internal report only: how often chance matches."""
        if not self.times:
            return None
        first, last = self.times[0], self.times[-1]
        for shift in (PLACEBO_SHIFT, -PLACEBO_SHIFT):
            at = moment + shift
            if at - ADOPT_WINDOW >= first and at + ADOPT_WINDOW <= last:
                return self.said(say, at)
        return None


def adoption_summary(rows, *, heard):
    """One number per session from ``Digest.adoption_rows``: cards used (button 「用上了」 or
    said) minus cards marked 「不合适」. ``rate`` is None when there were no cards."""
    shown = len(rows)
    used = sum(r["clicked"] for r in rows)
    said = sum(r["said"] for r in rows)
    adopted = sum(r["adopted"] for r in rows)
    return dict(
        shown=shown,
        heard=bool(heard),
        clicked=used,
        said=said,
        adopted=adopted,
        rate=round(adopted / shown, 4) if shown else None,
    )


def shared_ids(events):
    """Placeholder author ids that many nicknames share (masked rooms): not one person."""
    spread = defaultdict(set)
    for e in events:
        if e.get("kind") in ("chat", "social", "fanclub") and e.get("author_id"):
            spread[str(e["author_id"])].add(str(e.get("nickname") or ""))
    return {author for author, seen in spread.items() if len(seen) > 3}


def author_key(event, shared=()):
    author = str(event.get("author_id") or "")
    name = str(event.get("nickname") or "").strip()
    if author in MASKED_IDS or author in shared:
        return "name:" + name
    return "id:" + author


def find_bots(events, shared=()):
    """迎宾号 / 场控: one account sending ≥3 welcome-template chats within five minutes (C5).
    Their chats stay visible in the quoted material but are not counted as viewers, questions
    or interaction."""
    times = defaultdict(list)
    for e in events:
        if e.get("kind") != "chat" or not WELCOME.search(str(e.get("text") or "")):
            continue
        moment = parse(e.get("received_at"))
        if moment:
            times[author_key(e, shared)].append(moment)
    bots = set()
    for key, moments in times.items():
        moments.sort()
        if any(
            (moments[i + 2] - moments[i]).total_seconds() <= 300 for i in range(len(moments) - 2)
        ):
            bots.add(key)
    bots.discard("name:")
    return bots


def hype_keys(events, shared=()):
    """R-4: an account whose chats are mostly repeated calls for follows is a 场控 / 数据号
    even when nobody marked it: it never ranks as one of the room's most active viewers."""
    total, hype = Counter(), Counter()
    # A viewer who sent a gift or joined the fan club this session is a supporter, even when
    # they also cheer the room on; explicitly marked 场控 are caught by staff_keys instead.
    supporters = {
        author_key(e, shared)
        for e in events
        if e.get("kind") == "gift"
        or (e.get("kind") == "fanclub" and e.get("fanclub_action") == "join")
    }
    for e in events:
        if e.get("kind") != "chat":
            continue
        key = author_key(e, shared)
        total[key] += 1
        if HYPE.search(str(e.get("text") or "")):
            hype[key] += 1
    # 场控 often buy the fan badge too, so a supporter is only exempt until the evidence is
    # overwhelming: twice the chats and nearly all of them room-work calls.
    keys = {
        key
        for key, n in hype.items()
        if (n >= HYPE_MIN_CHATS and n >= HYPE_SHARE * total[key] and key not in supporters)
        or (n >= 2 * HYPE_MIN_CHATS and n >= HYPE_SUPPORTER_SHARE * total[key])
    }
    keys.discard("name:")
    return keys


def staff_keys(events, shared=(), insiders=None):
    """F8: 场控 / 迎宾 / 自己人 known from the live roles (stamped on events, or a nickname such
    as 「%场控」): same treatment as the welcome bots, so they never rank as top viewers."""
    from .live_staff import ROLES, name_role, session_roles

    roles = session_roles(events, insiders)
    unmarked = {
        aid
        for aid, mark in ((insiders or {}).get("items") or {}).items()
        if mark.get("insider") is False
    }
    keys = set()
    for e in events:
        if e.get("kind") not in ("chat", "social", "fanclub", "gift"):
            continue
        aid = str(e.get("author_id") or "")
        if aid in unmarked:
            continue  # the streamer said this one is an ordinary viewer
        if e.get("viewer_role") in ROLES or roles.get(aid) in ROLES or name_role(e.get("nickname")):
            keys.add(author_key(e, shared))
    keys.discard("name:")
    return keys


class PkTimeline:
    """P's ``pk_state`` events as a timeline: state at a moment, PK rounds and plain links."""

    def __init__(self, events, start=None, end=None):
        self.start, self.end = start, end
        self.states = []
        for event in events:
            if event.get("kind") != "pk_state":
                continue
            moment = parse(event.get("received_at"))
            fields = v2.pk_fields(event)
            phase = fields["phase"].lower()
            if moment is None or phase not in v2.PK_PHASES:
                continue
            opponent = fields.get("opponent") if isinstance(fields.get("opponent"), dict) else {}
            self.states.append(
                dict(
                    at=moment,
                    phase=phase,
                    opponent=str(opponent.get("nickname") or "")[:30] or None,
                    muted=fields.get("opponent_muted") is True,
                    battle=str(fields.get("battle_id") or "") or None,
                    score=fields.get("score") if isinstance(fields.get("score"), dict) else None,
                    result=fields.get("result") if fields.get("result") in RESULT_WORDS else None,
                    multiplier=fields.get("multiplier")
                    if type(fields.get("multiplier")) is int
                    else None,
                    event=event,
                )
            )
        self.states.sort(key=lambda x: x["at"])
        self.times = [x["at"] for x in self.states]
        self._spans = None
        self._rounds = None

    def until(self, n):
        """When state ``n`` stops holding: the next state, the session end, and an 「ended」
        PK at most 150 s later (as the live page reads it)."""
        state = self.states[n]
        nxt = self.states[n + 1]["at"] if n + 1 < len(self.states) else (self.end or state["at"])
        if state["phase"] == "ended":
            nxt = min(nxt, state["at"] + timedelta(seconds=150))
        return nxt

    def at(self, moment):
        """State holding at ``moment`` (``None`` = not linked)."""
        if moment is None:
            return None
        n = bisect_right(self.times, moment) - 1
        if n < 0 or self.states[n]["phase"] not in LINKED:
            return None
        last_open = n == len(self.states) - 1 and self.end is None
        if moment >= self.until(n) and not (last_open and self.states[n]["phase"] != "ended"):
            return None  # (no stop time: the last state still holds)
        return self.states[n]

    def overlaps(self, lo, hi):
        """Seconds of [lo, hi) spent linked with another anchor."""
        total = 0.0
        for a, b, _ in self.spans():
            if a >= hi:
                break
            total += max(0.0, (min(b, hi) - max(a, lo)).total_seconds())
        return total

    def spans(self):
        """[(from, to, state)] for every linked stretch (clipped to the session)."""
        if self._spans is not None:
            return self._spans
        result = []
        for n, state in enumerate(self.states):
            if state["phase"] not in LINKED:
                continue
            nxt = self.until(n)
            a = max(state["at"], self.start) if self.start else state["at"]
            b = min(nxt, self.end) if self.end else nxt
            if b > a:
                result.append((a, b, state))
        self._spans = result
        return result

    def rounds(self):
        """One row per PK battle: opponent, from/to, final score, result, punishment."""
        if self._rounds is None:
            self._rounds = self._build_rounds()
        return self._rounds

    def _build_rounds(self):
        battles = {}
        order = []
        for n, state in enumerate(self.states):
            key = state["battle"]
            if not key or state["phase"] not in BATTLE | {"linkmic"}:
                continue
            if state["phase"] == "linkmic" and key not in battles:
                continue  # a link carrying an old battle id is not a new round
            row = battles.get(key)
            if row is None:
                row = battles[key] = dict(
                    battle=key,
                    opponent=None,
                    start=state["at"],
                    end=state["at"],
                    score=None,
                    result=None,
                    punished=False,
                    multiplier=None,
                    events=[],
                )
                order.append(key)
            if state["phase"] == "linkmic":
                continue  # back to a plain link after the round: the round has ended
            row["end"] = max(row["end"], self.until(n))
            row["opponent"] = state["opponent"] or row["opponent"]
            row["score"] = state["score"] or row["score"]
            row["result"] = state["result"] or row["result"]
            row["punished"] = row["punished"] or state["phase"] == "punish"
            if state["multiplier"] and state["multiplier"] > 1:
                row["multiplier"] = max(row["multiplier"] or 0, state["multiplier"])
            row["events"].append(state["event"])
        result = []
        for key in order:
            row = battles[key]
            if self.start:
                row["start"] = max(row["start"], self.start)
            if self.end:
                row["end"] = min(row["end"], self.end)
            if row["end"] <= row["start"]:
                continue  # entirely outside the session
            last = result[-1] if result else None
            if (
                last
                and last["opponent"]
                and last["opponent"] == row["opponent"]
                and not last["result"]
                and (row["start"] - last["end"]).total_seconds() <= 60
            ):
                # One round split over several battle ids (matching → battle, a reconnect);
                # a round with a result followed by a rematch stays two rounds.
                last["end"] = max(last["end"], row["end"])
                last["score"] = row["score"] or last["score"]
                last["result"] = row["result"] or last["result"]
                last["punished"] = last["punished"] or row["punished"]
                last["multiplier"] = row["multiplier"] or last["multiplier"]
                last["events"] += row["events"]
                continue
            result.append(row)
        # A round that never got going (no score, no result, under half a minute) is not one.
        return [
            r
            for r in result
            if r["score"] or r["result"] or (r["end"] - r["start"]).total_seconds() >= 30
        ]

    def links(self, rounds):
        """Plain 连麦 stretches (no battle) of at least 30 s: opponent and seconds."""
        busy = [(r["start"], r["end"]) for r in rounds]
        result = []
        for a, b, state in self.spans():
            if state["phase"] != "linkmic":
                continue
            covered = sum(max(0.0, (min(b, y) - max(a, x)).total_seconds()) for x, y in busy)
            if (b - a).total_seconds() - covered < 30:
                continue
            if result and result[-1]["opponent"] == state["opponent"] and result[-1]["end"] >= a:
                result[-1]["end"] = b
                continue
            result.append(dict(opponent=state["opponent"], start=a, end=b, event=state["event"]))
        return result


def piece_voice(event, state):
    """Whose voice a transcript piece is, for the review (F1).

    host: P attributed it to the streamer, or nobody else was on the line (solo: historical
    meaning), or the other anchor was muted; opponent: P attributed it to the other anchor;
    linked: linked with another anchor and P could not tell (may be either).
    """
    who = v2.speaker_of(event)
    if who == "host":
        return "host"
    if who == "opponent":
        return "opponent"
    linked = state is not None or v2.pk_time(event)
    if not linked or (state and state["muted"]):
        return "host"
    return "linked"


def host_part(event, voice):
    """The words the streamer may be credited with: P's host sentences inside a linked piece."""
    if voice == "host":
        if v2.speaker_of(event) == "host":
            return v2.host_words(event)
        # Solo or muted opponent: an unresolved sentence is hers; P's opponent ones are not.
        return v2.not_opponent_words(event)
    if voice == "linked" and isinstance(event.get("segments"), list) and event["segments"]:
        return v2.host_words(event)  # only sentences P's voiceprint gave to her
    return ""


class Digest:
    """Builds the digest; ``refs`` maps every short id to its public record for citations."""

    def __init__(
        self,
        session,
        events,
        transcripts,
        rounds,
        advice_state,
        operator,
        gifts=None,
        insiders=None,
        focuses=None,
    ):
        self.session = session
        self.advice_state = advice_state or {}
        self.focuses = focuses
        self.sid = session["id"]
        self.start = parse(session.get("started_at"))
        self.end = parse(session.get("stopped_at"))
        self.events = [e for e in events if e.get("kind") != "asr_partial"]
        # Formal pieces plus provisional ones a failed formal pass left behind (F1: shown as
        # 「临时识别」 rather than reading the stretch as silence).
        self.transcripts = sorted(
            [
                t
                for t in transcripts
                if t.get("kind") != "asr_partial" and str(t.get("text") or "").strip()
            ],
            key=lambda t: (
                parse(t.get("received_at")) or self.start or datetime.min.replace(tzinfo=UTC)
            ),
        )
        self.rounds = rounds
        self.scene = (advice_state or {}).get("scene") or {}
        self.labels = self.scene.get("speech_labels") or {}
        self.pk = PkTimeline(self.events, self.start, self.end)
        self.voices = {}
        for t in self.transcripts:
            state = self.pk.at(parse(t.get("received_at")))
            voice = piece_voice(t, state)
            self.voices[t.get("id")] = dict(
                voice=voice,
                opponent=(state or {}).get("opponent"),
                host_text=host_part(t, voice),
            )
        self.shared_ids = shared_ids(self.events)
        self.bots = (
            find_bots(self.events, self.shared_ids)
            | staff_keys(self.events, self.shared_ids, insiders)
            | hype_keys(self.events, self.shared_ids)
        )
        self.chats = [
            e
            for e in self.events
            if e.get("kind") == "chat" and author_key(e, self.shared_ids) not in self.bots
        ]
        self.operator = operator or []
        self.gifts = gifts
        self.gift_event_ids = {
            g.get("event_id") for g in (gifts or {}).get("items", []) if g.get("event_id")
        }
        self.refs = {}
        self.online_raw = []
        # 复盘改版：关键数的原始数值（kpis 顺手记下），落库供「和上一场比」。
        self.stats = {}

    # ------------------------------------------------------------------ refs

    def ref_event(self, event, *, label=None):
        seq = sid_seq(event)
        key = f"e{seq}"
        if key not in self.refs:
            kind = event.get("kind")
            self.refs[key] = dict(
                id=key,
                record_id=event.get("id") or f"{self.sid}:{seq}",
                kind="transcript" if kind == "asr_final" or event.get("is_final") else kind,
                at=event.get("received_at"),
                clock=clock(parse(event.get("received_at"))),
                nickname=event.get("nickname") if kind != "asr_final" else None,
                text=short(event.get("text"), 200),
                label=label or self.labels.get(event.get("id")),
            )
            if kind in ("asr_final", "asr_incomplete") or "is_final" in event:
                self.refs[key].update(
                    kind="transcript",
                    nickname=None,
                    who=self.who(event),
                    provisional=not event.get("is_final"),
                )
            elif kind == "pk_state":
                self.refs[key].update(nickname=None, who="PK 记录")
        return key

    def who(self, t):
        """Who is speaking in a transcript piece, in the streamer's words (F1)."""
        info = self.voices.get(t.get("id")) or dict(voice="host", opponent=None)
        opponent = info["opponent"]
        if info["voice"] == "opponent":
            return f"对面主播（{opponent}）" if opponent else "对面主播"
        if info["voice"] == "linked":
            return "连麦中·没分清是谁" + (f"（对面：{opponent}）" if opponent else "")
        return {
            "唱歌歌词": "你（唱歌）",
            "念弹幕": "你（念弹幕）",
            "答谢点名": "你（答谢）",
        }.get(self.labels.get(t.get("id")), "你")

    def speech_row(self, t, limit=110):
        return dict(
            id=self.ref_event(t),
            t=clock(parse(t.get("received_at"))),
            who=self.who(t) + ("·临时识别" if not t.get("is_final") else ""),
            text=short(t.get("text"), limit),
        )

    def ref_card(self, index, card):
        key = f"a{index}"
        self.refs[key] = dict(
            id=key,
            record_id=card.get("id"),
            kind="advice",
            at=card.get("created_at"),
            clock=clock(parse(card.get("created_at"))),
            text=short(card.get("say"), 200),
            nickname=(card.get("target") or {}).get("nickname"),
        )
        return key

    # ------------------------------------------------------------- timeline

    def minutes(self):
        if not self.start:
            return []
        last = self.end or max(
            (parse(e.get("received_at")) for e in self.events if parse(e.get("received_at"))),
            default=self.start,
        )
        total = max(1, math.ceil((last - self.start).total_seconds() / 60))
        rows = [
            dict(
                i=i,
                at=(self.start + timedelta(minutes=i)).isoformat(),
                clock=clock(self.start + timedelta(minutes=i)),
                online=None,
                observed=False,
                chat=0,
                chatters=set(),
                social=0,
                fanclub=0,
                gift=0,
                enter=0,
                like=0,
                like_taps=0,
                speech=0,
                other_voice=0,
                song=0,
                linked=False,
            )
            for i in range(total)
        ]
        online = defaultdict(list)
        self.online_raw = []
        # B4: the opening readings that the live accumulator held back as unstable are not
        # charted, averaged or taken as the peak either. Sessions from before that rule
        # (no ``stable`` key) keep every reading.
        stats = self.session.get("online_stats") or {}
        online_from_ms = None
        if "stable" in stats:
            first = stats.get("first_sample_at_ms")
            online_from_ms = first if type(first) is int else float("inf")

        def slot(moment):
            if not moment:
                return None
            index = int((moment - self.start).total_seconds() // 60)
            return rows[index] if 0 <= index < total else None

        for event in self.events:
            row = slot(parse(event.get("received_at")))
            if row is None:
                continue
            kind = event.get("kind")
            row["observed"] = True
            sample = (event.get("metrics") or {}).get("online") or {}
            moment = parse(event.get("received_at"))
            settled = online_from_ms is None or int(moment.timestamp() * 1000) >= online_from_ms - 1
            if type(sample.get("value")) in (int, float) and sample["value"] >= 0 and settled:
                online[row["i"]].append(sample["value"])
                self.online_raw.append(sample["value"])
            if kind == "chat":
                if author_key(event, self.shared_ids) not in self.bots:
                    row["chat"] += 1
                    row["chatters"].add(str(event.get("nickname") or ""))
            elif kind == "social" and event.get("action") in (1, None):
                row["social"] += 1
            elif kind == "fanclub":
                row["fanclub"] += event.get("fanclub_action") == "join"
            elif kind == "gift":
                # One per finished combo with a name or sender (see review_gifts); unverified
                # light-gift frames and intermediate combo frames are not counted.
                row["gift"] += event.get("id") in self.gift_event_ids
            elif kind in ("enter", "like"):
                row[kind] += 1
                if kind == "like":
                    row["like_taps"] += like_taps(event)
        for t in self.transcripts:
            row = slot(parse(t.get("received_at")))
            if row is not None:
                label = self.labels.get(t.get("id"), "")
                voice = self.voices.get(t.get("id"), {}).get("voice", "host")
                if voice != "host":
                    row["other_voice"] += 1
                else:
                    row["song" if label == "唱歌歌词" else "speech"] += 1
        for i, values in online.items():
            rows[i]["online"] = whole(sum(values) / len(values))
        for row in rows:
            row["chatters"] = len(row["chatters"] - {""})
            at = parse(row["at"])
            # Half a minute or more linked with another anchor: a PK / 连麦 minute.
            row["linked"] = self.pk.overlaps(at, at + timedelta(minutes=1)) >= 30
        return rows

    # -------------------------------------------------------------- moments

    def window_material(self, start, end, *, chats=18, speech=10, cards=3):
        lo, hi = start - timedelta(seconds=30), end
        hi = min(hi, self.end) if self.end else hi
        inside = [
            e
            for e in self.events
            if (
                e.get("kind") in ("chat", "social")
                or (e.get("kind") == "fanclub" and e.get("fanclub_action") == "join")
                or (e.get("kind") == "gift" and e.get("id") in self.gift_event_ids)
            )
            and (m := parse(e.get("received_at")))
            and lo <= m < hi
        ]
        chat_rows = [e for e in inside if e.get("kind") == "chat"]
        picked = select_even(chat_rows, chats)
        others = [e for e in inside if e.get("kind") != "chat"][:6]
        said = [
            t
            for t in self.transcripts
            if (m := parse(t.get("received_at"))) and lo <= m < hi + timedelta(seconds=20)
        ]
        lines = []
        for e in sorted(picked + others, key=lambda e: e.get("received_at") or ""):
            name = e.get("nickname") or "观众"
            text = e.get("text") if e.get("kind") == "chat" else event_phrase(e)
            lines.append(
                dict(
                    id=self.ref_event(e),
                    t=clock(parse(e.get("received_at"))),
                    who=name,
                    text=short(text, 80),
                )
            )
        speech_rows = [self.speech_row(t) for t in select_even(said, speech)]
        card_rows = [
            dict(id=key, t=self.refs[key]["clock"], say=self.refs[key]["text"][:80])
            for key, card in self.card_index.items()
            if (m := parse(card.get("created_at"))) and lo <= m < hi
        ][:cards]
        return dict(viewers=lines, streamer=speech_rows, cards=card_rows)

    def pk_rounds(self):
        """PK rounds for the page / model, each citing P's pk_state records."""
        if hasattr(self, "_pk_rounds"):
            return self._pk_rounds
        rows = []
        for n, r in enumerate(self.pk.rounds(), 1):
            events = r["events"]
            cite = [events[0]] + ([events[-1]] if len(events) > 1 else [])
            score = r["score"] or {}
            ours = score.get("ours") if type(score.get("ours")) is int else None
            theirs = score.get("theirs") if type(score.get("theirs")) is int else None
            outcome = r["result"]
            if outcome and ours is not None and theirs is not None:
                implied = "win" if ours > theirs else "lose" if ours < theirs else "draw"
                if implied != outcome:
                    outcome = None  # result and score disagree: show the score only
            rows.append(
                dict(
                    id=f"P{n}",
                    opponent=r["opponent"],
                    start=r["start"],
                    end=r["end"],
                    at=r["start"].isoformat(),
                    clock=f"{clock(r['start'])}–{clock(r['end'])}",
                    seconds=int((r["end"] - r["start"]).total_seconds()),
                    ours=ours,
                    theirs=theirs,
                    result=outcome,
                    # Already on when 陪跑 connected (first seen in punishment, or right at the
                    # start): its length here is not the round's length.
                    joined_late=v2.pk_fields(r["events"][0])["phase"].lower() in {"punish", "ended"}
                    or (bool(self.start) and (r["start"] - self.start).total_seconds() <= 60),
                    punished=r["punished"],
                    multiplier=r["multiplier"],
                    evidence_ids=[self.ref_event(e) for e in cite],
                )
            )
        self._pk_rounds = rows
        return rows

    def index_of(self, moment, rows):
        return min(len(rows) - 1, max(0, int((moment - self.start).total_seconds() // 60)))

    def moments(self, rows):
        if not rows:
            return []
        observed = [r for r in rows if r["observed"]]
        if len(observed) < 3 and not self.pk.states:
            return []
        result = []
        taken = set()
        # PK rounds first (F1): each round is on the timeline with its opponent and result;
        # the longest / decided six when a session had more.
        rounds = self.pk_rounds()
        keep = sorted(
            rounds,
            key=lambda r: (not (r["result"] or r["ours"] is not None), -r["seconds"]),
        )[:6]
        for r in sorted(keep, key=lambda r: r["start"]):
            if r["seconds"] < 45 and not (r["result"] or r["ours"] is not None):
                continue  # a round that never got going is only listed in the PK summary
            a, b = self.index_of(r["start"], rows), self.index_of(r["end"], rows) + 1
            result.append(self._moment("pk", a, b, rows, start=r["start"], end=r["end"], pk=r))
            taken |= set(range(a, b))
        score = [r["chat"] + 3 * r["social"] + 3 * r["fanclub"] + 4 * r["gift"] for r in rows]
        window = 3
        sums = [sum(score[i : i + window]) for i in range(max(1, len(rows) - window + 1))]
        mean = sum(score) / len(score)
        floor = max(6, mean * window * 1.5)
        high = []
        for i in sorted(range(len(sums)), key=lambda i: -sums[i]):
            if len(high) >= 4 or sums[i] < floor:
                break
            span = set(range(i, i + window))
            if span & taken:
                continue
            taken |= span | {i - 1, i + window}
            high.append(self._moment("high", i, i + window, rows))
        if not high and sums:
            # Evenly busy room: still name its busiest stretch when it stands out a little.
            best = max(range(len(sums)), key=lambda i: sums[i])
            if sums[best] >= max(6, mean * window * 1.2) and not (
                set(range(best, best + window)) & taken
            ):
                high.append(self._moment("high", best, best + window, rows))
        for m in high:
            # F2: a busy stretch that lost more than a tenth of the room is not a highlight.
            before, after = m["stats"]["online_from"], m["stats"]["online_to"]
            if before and after is not None and after < before * 0.9:
                m["type"] = "busy_drop"
        result += high
        # Quiet stretches (F2): no chat / follow / fanclub / gift, not in PK / 连麦; many likes
        # but no words is its own case (「大家在点赞但没说话」).
        quiet, run = [], []
        for r in rows:
            if (
                r["observed"]
                and not r["linked"]
                and not any(r[k] for k in INTERACTION)
                and r["i"] not in taken
            ):
                run.append(r["i"])
            else:
                if len(run) >= 3:
                    quiet.append(run)
                run = []
        if len(run) >= 3:
            quiet.append(run)

        def likes_around(i):
            """Likes per minute over this minute and its neighbours (likes come in bursts)."""
            near = [rows[j]["like"] for j in (i - 1, i, i + 1) if 0 <= j < len(rows)]
            return sum(near) / len(near)

        parts = []
        for run in quiet:
            # Split by minute: stretches with likes coming in are 「只点赞没说话」, not cold.
            piece, kind = [], None
            for i in run + [None]:
                now = (
                    None
                    if i is None
                    else ("likes" if likes_around(i) >= LIKES_PER_MINUTE / 2 else "cold")
                )
                if piece and now != kind:
                    parts.append((kind, piece))
                    piece = []
                if i is not None:
                    piece.append(i)
                    kind = now
        parts = [(kind, piece) for kind, piece in parts if len(piece) >= 3]
        for kind, piece in sorted(parts, key=lambda x: len(x[1]), reverse=True)[:3]:
            result.append(self._moment(kind, piece[0], piece[-1] + 1, rows))
        # Largest online fall over three minutes (only with a meaningful audience).
        drops = []
        for i in range(3, len(rows)):
            before, after = rows[i - 3]["online"], rows[i]["online"]
            if before and after is not None and before >= 5 and (before - after) / before >= 0.3:
                drops.append((before - after, i))
        if drops:
            _, i = max(drops)
            if not any(m["from_i"] <= i and i - 3 <= m["to_i"] for m in result):
                result.append(self._moment("drop", i - 3, i + 1, rows))
        result = [m for m in result if m["seconds"] > 0]
        result.sort(key=lambda m: (m["at"], m["from_i"]))
        for n, m in enumerate(result, 1):
            m["id"] = f"M{n}"
        return result

    def _moment(self, kind, a, b, rows, *, start=None, end=None, pk=None):
        b = min(b, len(rows))
        span = rows[a:b]
        start = start or parse(rows[a]["at"])
        end = end or start + timedelta(minutes=b - a)
        if self.end:
            end = min(end, self.end)  # F2: never past the end of the session
        online = [r["online"] for r in span if r["online"] is not None]
        material = self.window_material(start, end)
        stats = dict(
            minutes=round((end - start).total_seconds() / 60),
            seconds=int((end - start).total_seconds()),
            chat=sum(r["chat"] for r in span),
            chatters=max((r["chatters"] for r in span), default=0),
            social=sum(r["social"] for r in span),
            fanclub=sum(r["fanclub"] for r in span),
            gift=sum(r["gift"] for r in span),
            like=sum(r["like"] for r in span),
            like_taps=sum(r["like_taps"] for r in span),
            speech=sum(r["speech"] + r["song"] for r in span),
            other_voice=sum(r["other_voice"] for r in span),
            online_from=online[0] if online else None,
            online_to=online[-1] if online else None,
            online_peak=max(online) if online else None,
        )
        ids = [x["id"] for part in material.values() for x in part]
        moment = dict(
            type=kind,
            from_i=a,
            to_i=b - 1,
            at=start.isoformat(),
            clock=f"{clock(start)}–{clock(end)}",
            seconds=stats["seconds"],
            stats=stats,
            material=material,
            evidence_ids=ids,
        )
        if pk:
            moment["pk"] = {
                k: pk[k]
                for k in (
                    "id",
                    "opponent",
                    "ours",
                    "theirs",
                    "result",
                    "punished",
                    "multiplier",
                    "joined_late",
                )
            }
            moment["evidence_ids"] = pk["evidence_ids"] + ids
            moment["opponents"] = [pk["opponent"]] if pk["opponent"] else []
        else:
            moment["opponents"] = sorted(
                {
                    state["opponent"]
                    for x, y, state in self.pk.spans()
                    if state["opponent"] and x < end and y > start
                }
            )
        return moment

    # ------------------------------------------------------------- questions

    def questions(self, limit=24):
        chats = self.chats
        open_from_scene = [
            (str(q.get("viewer") or ""), str(q.get("question") or ""))
            for q in (self.scene.get("open_questions") or [])
        ]

        def still_open(e):
            # The final scene's open questions name a viewer and paraphrase the ask.
            name, text = str(e.get("nickname") or ""), str(e.get("text") or "")
            return any(
                viewer == name and spoken_match(text, question)[0] >= 0.3
                for viewer, question in open_from_scene
            )

        candidates, askers, latest = [], {}, {}
        for e in chats:
            text = str(e.get("text") or "").strip()
            at = parse(e.get("received_at"))
            if not at:
                continue
            if not QUESTION.search(EMOJI_CODE.sub("", text)) or not_a_question(text):
                continue  # 「？？？」, stickers, 「天哪」, rhetorical asks: no question (F12, R-2)
            if self.asks_someone_else(text):
                continue  # asked of another viewer, not of the streamer (F12)
            if self.end and (self.end - at).total_seconds() < END_GRACE_SECONDS:
                continue  # asked in the last minute: no time to answer (F12)
            # The same words from several accounts within three minutes are one question (C5).
            norm = re.sub(r"[^\w一-鿿]", "", text)
            twin = latest.get(norm)
            if twin is not None and (at - twin[1]).total_seconds() <= 180:
                askers[twin[0].get("id")].add(str(e.get("nickname") or ""))
                continue
            latest[norm] = (e, at)
            askers[e.get("id")] = {str(e.get("nickname") or "")}
            candidates.append(e)
        flagged = [e for e in candidates if still_open(e)][-6:]
        rest = [e for e in candidates if e not in flagged]
        picked = sorted(
            flagged + select_even(rest, max(0, limit - len(flagged))),
            key=lambda e: e.get("received_at") or "",
        )
        targeted = {
            (card.get("target") or {}).get("event_id"): key for key, card in self.card_index.items()
        }
        # R-2: who matters more to her income and the room — gift senders, fan-club members,
        # new followers — and asks repeated by several viewers or still open at the end.
        supporters = {str(g.get("nickname") or "") for g in (self.gifts or {}).get("items", [])} | {
            str(x.get("nickname") or "")
            for x in self.events
            if x.get("kind") in ("gift", "fanclub")
            or (x.get("kind") == "social" and x.get("action") in (1, None))
        }
        supporters.discard("")
        result = []
        for n, e in enumerate(picked, 1):
            at = parse(e.get("received_at"))
            after = [
                t
                for t in self.transcripts
                if (m := parse(t.get("received_at"))) and at <= m <= at + timedelta(seconds=150)
            ][:4]
            later = [
                c
                for c in chats
                if c.get("nickname") == e.get("nickname")
                and (m := parse(c.get("received_at")))
                and at < m <= at + timedelta(seconds=150)
            ][:2]
            item = dict(
                id=f"Q{n}",
                event=self.ref_event(e),
                clock=clock(at),
                at=e.get("received_at"),
                who=e.get("nickname") or "观众",
                text=short(e.get("text"), 100),
                askers=len(askers.get(e.get("id")) or ()) or 1,
                streamer_after=[self.speech_row(t, 100) for t in after],
                viewer_after=[
                    dict(
                        id=self.ref_event(c),
                        t=clock(parse(c.get("received_at"))),
                        text=short(c.get("text"), 60),
                    )
                    for c in later
                ],
                card=targeted.get(e.get("id")),
                still_open_at_end=still_open(e),
            )
            item["weight"] = (
                2 * min(item["askers"], 4)
                + (3 if item["still_open_at_end"] else 0)
                + (3 if str(e.get("nickname") or "") in supporters else 0)
                + (1 if item["card"] else 0)
                + (1 if re.search(r"[?？]", item["text"]) else 0)
                + (1 if any(QUESTION.search(x["text"]) for x in item["viewer_after"]) else 0)
            )
            item["evidence_ids"] = (
                [item["event"]]
                + [x["id"] for x in item["streamer_after"]]
                + [x["id"] for x in item["viewer_after"]]
                + ([item["card"]] if item["card"] else [])
            )
            result.append(item)
        return result, len(candidates)

    # --------------------------------------------------------------- viewers

    def viewers(self, limit=5):
        board = defaultdict(
            lambda: dict(
                chat=0, social=0, fanclub=0, gift=0, gift_value=0, first=None, last=None, lines=[]
            )
        )
        names = {}

        def key_of(author, name):
            return author_key(dict(author_id=author, nickname=name), self.shared_ids)

        for e in self.events:
            kind = e.get("kind")
            name = str(e.get("nickname") or "").strip()
            if kind not in ("chat", "social", "fanclub") or not name or set(name) <= {"*"}:
                continue
            key = key_of(e.get("author_id"), name)
            if key in self.bots:
                continue  # 迎宾号 / 场控 are not the room's most active viewers
            names[key] = name
            row = board[key]
            note_badges(row, e)
            if kind == "chat":
                row["chat"] += 1
                if len(row["lines"]) < 40:
                    row["lines"].append(e)
            elif kind == "social" and e.get("action") in (1, None):
                row["social"] += 1
            elif e.get("fanclub_action") == "join":
                row["fanclub"] += 1
            row["first"] = row["first"] or e.get("received_at")
            row["last"] = e.get("received_at")
        for gift in (self.gifts or {}).get("items", []):
            name = str(gift.get("nickname") or "").strip()
            if not name or set(name) <= {"*"}:
                continue
            key = key_of(gift.get("author_id"), name)
            if key in self.bots:
                continue  # 场控 / 迎宾 who send gifts are still not top viewers (F8)
            names.setdefault(key, name)
            row = board[key]
            row["gift"] += int(gift.get("count") or 1)
            if type(gift.get("diamonds")) in (int, float):
                row["gift_value"] += gift["diamonds"]
        ranked = sorted(
            board.items(),
            key=lambda kv: (
                -(
                    kv[1]["chat"]
                    + 3 * kv[1]["social"]
                    + 3 * kv[1]["fanclub"]
                    + 2 * kv[1]["gift"]
                    + kv[1]["gift_value"] / 10
                )
            ),
        )
        result = []
        for key, row in ranked[:limit]:
            if not (row["chat"] or row["gift"]):
                continue
            samples = select_even(row["lines"], 3)
            name = names.get(key, key.split(":", 1)[-1])
            result.append(
                dict(
                    nickname=name,
                    # Platform-masked names ("易***") may stand for several viewers.
                    masked="***" in name,
                    chat=row["chat"],
                    followed=row["social"] > 0,
                    fanclub=row["fanclub"],
                    # 财富等级 / 粉丝团等级 / 头像 as the platform sent them.
                    **{k: row[k] for k in ("grade", "fanclub_level", "avatar_url") if row.get(k)},
                    gift=row["gift"],
                    gift_value=row["gift_value"] or None,
                    first=clock(parse(row["first"])),
                    last=clock(parse(row["last"])),
                    samples=[
                        dict(id=self.ref_event(e), text=short(e.get("text"), 50)) for e in samples
                    ],
                )
            )
        return result

    # ---------------------------------------------------------------- advice

    def feedback(self):
        """advice id -> 「用上了」/「不合适」 she clicked herself (last click wins)."""
        feedback = {}
        own = {card.get("id") for card in self.card_index.values()}
        for action in self.operator:
            # 页面自动判定的「已念」（origin=auto）不算主播点的「用上了」；复盘另按转写比对。
            if (
                action.get("kind") == "feedback"
                and action.get("advice_id") in own
                and action.get("origin") != "auto"
            ):
                feedback[action["advice_id"]] = action.get("value")
        return feedback

    def speech(self):
        """Her own words (F1: never the other anchor's), sung lyrics left out."""
        return SpeechTimeline(
            (parse(t.get("received_at")), (self.voices.get(t.get("id")) or {}).get("host_text"))
            for t in self.transcripts
            if self.labels.get(t.get("id")) != "唱歌歌词"
        )

    def adoption_rows(self, *, placebo=False):
        """One row per card for the 可用率: button and 「说出来了」 per card.
        ``placebo`` adds the shifted-window test the internal report uses."""
        if not hasattr(self, "card_index"):
            self.index_cards()
        if not placebo and getattr(self, "_adoption", None) is not None:
            return self._adoption  # 复盘改版：建议卡发出点复用同一份，不重算
        feedback = self.feedback()
        speech = self.speech()
        rows = []
        for card in self.card_index.values():
            created = parse(card.get("created_at"))
            verdict = feedback.get(card.get("id"))
            said = bool(speech and created and speech.said(card.get("say"), created))
            row = dict(
                id=card.get("id"),
                created_at=card.get("created_at"),
                label=HOOK_LABELS.get(card.get("hook"))
                or KIND_LABELS.get(card.get("kind"), "其他建议"),
                kind=card.get("kind"),
                clicked=verdict == "used",
                unsuitable=verdict == "unsuitable",
                said=said,
                # 「不合适」 is her own word on the card: it is not counted as used.
                adopted=verdict != "unsuitable" and (verdict == "used" or said),
            )
            if placebo:
                row["placebo"] = (
                    speech.placebo(card.get("say"), created) if speech and created else None
                )
            rows.append(row)
        if not placebo:
            self._adoption = (rows, bool(speech))
        return rows, bool(speech)

    def advice(self):
        feedback = self.feedback()
        rows, heard = self.adoption_rows()
        said_by_id = {r["id"]: r for r in rows}
        groups = defaultdict(lambda: dict(shown=0, used=0, unsuitable=0, said=0, adopted=0))
        candidates = []
        for key, card in self.card_index.items():
            hook = card.get("hook")
            label = HOOK_LABELS.get(hook) or KIND_LABELS.get(card.get("kind"), "其他建议")
            group = groups[label]
            group["shown"] += 1
            verdict = feedback.get(card.get("id"))
            if verdict == "used":
                group["used"] += 1
            elif verdict == "unsuitable":
                group["unsuitable"] += 1
            row = said_by_id.get(card.get("id")) or {}
            group["said"] += int(bool(row.get("said")))
            group["adopted"] += int(bool(row.get("adopted")))
            created = parse(card.get("created_at"))
            if not created:
                continue
            best = (0.0, 0, None, "")
            for t in self.transcripts:
                m = parse(t.get("received_at"))
                if not m or not created <= m <= created + timedelta(seconds=150):
                    continue
                if self.labels.get(t.get("id")) == "唱歌歌词":
                    continue
                # F1: only the streamer's own words can show a card was used; the other
                # anchor's (or an unresolved PK voice) never count as 「你说」.
                own = (self.voices.get(t.get("id")) or {}).get("host_text") or ""
                ratio, shared = spoken_match(card.get("say"), own)
                if ratio > best[0]:
                    best = (ratio, shared, t, own)
            if best[2] is not None and best[0] >= 0.15 and best[1] >= 3 and row.get("adopted"):
                # Only a candidate: the review model decides whether the idea was really used.
                # only cards the 可用率 counts as used, so the model's list and
                # the number above it agree (the loose match alone mostly found cards that
                # repeated what she had just said).
                candidates.append(
                    dict(
                        card=key,
                        label=label,
                        ratio=round(best[0], 2),
                        say=self.refs[key]["text"][:90],
                        said=self.ref_event(best[2]),
                        said_text=short(best[3], 120),
                        provisional=not best[2].get("is_final"),
                        clock=self.refs[key]["clock"],
                    )
                )
        items = [
            dict(label=label, **value)
            for label, value in sorted(groups.items(), key=lambda kv: -kv[1]["shown"])
        ]
        return dict(
            shown=len(self.card_index),
            explicit_feedback=len(feedback),
            used=sum(v == "used" for v in feedback.values()),
            unsuitable=sum(v == "unsuitable" for v in feedback.values()),
            groups=items,
            candidates=sorted(candidates, key=lambda c: -c["ratio"])[:16],
            # 可用率：程序口径。
            adoption=adoption_summary(rows, heard=heard),
        )

    # ------------------------------------------------------------------ kpis

    def kpis(self, rows):
        chats = self.chats
        result = []
        if self.start and self.end:
            seconds = (self.end - self.start).total_seconds()
            result.append(dict(key="duration", label="陪跑时长", value=span_text(seconds)))
            self.stats["duration_s"] = int(seconds)
        stats = self.session.get("online_stats") or {}
        covered = stats.get("covered_ms")
        twa = (
            stats["weighted_sum"] / covered
            if type(covered) in (int, float)
            and covered > 0
            and type(stats.get("weighted_sum")) in (int, float)
            else None
        )
        values = [r["online"] for r in rows if r["online"] is not None]
        peak = max(self.online_raw, default=None)
        if twa is not None or values:
            avg = twa if twa is not None else sum(values) / len(values)
            self.stats["online_avg"] = whole(avg)
            if peak is not None:
                self.stats["online_peak"] = whole(peak)
            result.append(
                dict(
                    key="online",
                    label="平均在线",
                    value=str(whole(avg)),
                    note=f"最高 {whole(peak)}" if peak is not None else None,
                )
            )
        connected = (self.session.get("capabilities") or {}).get("events") == "available"
        if connected or chats:
            names = {str(e.get("nickname") or "") for e in chats} - {""}
            self.stats["chat"] = len(chats)
            self.stats["chatters"] = len(names)
            skipped = sum(1 for e in self.events if e.get("kind") == "chat") - len(chats)
            notes = [f"{len(names)} 个昵称发言"] if chats else []
            if skipped:
                notes.append(f"另有 {skipped} 条迎宾/场控消息未计入")
            result.append(
                dict(
                    key="chat",
                    label="弹幕",
                    value=str(len(chats)),
                    note="，".join(notes) or None,
                )
            )
        likes = [e for e in self.events if e.get("kind") == "like"]
        if likes:
            # C3：和陪跑页观众旁的「点赞 ×N」同一算法——
            # 平台每条点赞消息带「这次点了几下」，加起来是点赞下数；
            # 原来数的是消息条数（89 次 vs 陪跑中 ×602）。
            taps = sum(like_taps(e) for e in likes)
            self.stats["like_taps"] = taps
            result.append(
                dict(
                    key="like",
                    label="点赞",
                    value=f"{taps} 下",
                    note=f"按点了多少下累计，和陪跑时一样（{len(likes)} 条点赞消息）"
                    if taps != len(likes)
                    else None,
                )
            )
        rounds = self.pk_rounds()
        if rounds:
            wins = sum(r["result"] == "win" for r in rounds)
            losses = sum(r["result"] == "lose" for r in rounds)
            self.stats.update(pk_rounds=len(rounds), pk_wins=wins, pk_losses=losses)
            parts = [f"赢 {wins}"] if wins else []
            parts += [f"输 {losses}"] if losses else []
            result.append(
                dict(
                    key="pk",
                    label="PK",
                    value=f"{len(rounds)} 局",
                    note="，".join(parts) or None,
                )
            )
        follows = sum(
            1 for e in self.events if e.get("kind") == "social" and e.get("action") in (1, None)
        )
        self.stats["follow"] = follows
        if follows:
            result.append(dict(key="follow", label="新关注", value=str(follows)))
        joins = sum(
            1
            for e in self.events
            if e.get("kind") == "fanclub" and e.get("fanclub_action") == "join"
        )
        self.stats["fanclub"] = joins
        if joins:
            result.append(dict(key="fanclub", label="加入粉丝团", value=str(joins)))
        kpi = gift_kpi(self.gifts)
        if kpi:
            result.append(kpi)
        return result

    # ----------------------------------------------------------------- build

    def index_cards(self):
        cards = []
        seen = set()
        for r in sorted(self.rounds, key=lambda r: r.get("started_at") or ""):
            for card in r.get("cards") or ([r["advice"]] if r.get("advice") else []):
                if card.get("id") in seen or not card.get("say"):
                    continue
                seen.add(card.get("id"))
                cards.append(card)
        self.card_index = {}
        for n, card in enumerate(cards, 1):
            self.card_index[self.ref_card(n, card)] = card

    def build(self):
        self.index_cards()
        rows = self.minutes()
        moments = self.moments(rows)
        questions, question_total = self.questions()
        chats = self.chats
        masked = is_masked_room(chats)
        notes = []
        if masked:
            notes.append("平台把这场观众昵称打了码（如「易***」），同一前缀的昵称可能是不同的人。")
        if any(not t.get("is_final") for t in self.transcripts):
            notes.append("部分语音只有临时识别（正式识别没完成），原话标了「临时识别」。")
        if (self.session.get("capabilities") or {}).get("events") == "not_connected" and not chats:
            # a room with no interaction channel (Kuaishou today) has no 弹幕 or
            # gift columns; say why instead of leaving them silently out.
            notes.append("这场还没接上弹幕和礼物，复盘里没有这两项，不等于没人互动。")
        audio = self.audio_gap(rows)
        if audio["note"]:
            notes.insert(0, audio["note"])  # F11: first, before anything is read as silence
        pk = self.pk_section()
        linked = bool(self.pk.spans())
        kpis = self.kpis(rows)
        advice = self.advice()
        from .review_extras import build_extras

        extras = build_extras(
            self,
            rows,
            self.advice_state,
            audio=audio,
            adoption=advice.get("adoption"),
            linked=linked,
            focuses=self.focuses,
        )
        return dict(
            version=3,
            session=dict(
                id=self.sid,
                started_at=self.session.get("started_at"),
                stopped_at=self.session.get("stopped_at"),
                start_clock=clock(self.start),
                end_clock=clock(self.end),
            ),
            kpis=kpis,
            curve=[
                dict(
                    at=r["at"],
                    clock=r["clock"],
                    online=r["online"],
                    chat=r["chat"],
                    linked=r["linked"] or None,
                )
                for r in rows
            ],
            moments=moments,
            questions=questions,
            question_total=question_total,
            viewers=self.viewers(),
            gifts=self.gift_section(),
            advice=advice,
            pk=pk,
            # The live understanding's last story line is background only; with PK / 连麦 it
            # may give the other anchor's words to the streamer (F1), so it is left out.
            story=None
            if linked
            else dict(
                summary=[short(x, 120) for x in (self.scene.get("summary") or [])[:5]],
                tail=short(self.scene.get("story_so_far"), 1400),
            ),
            notes=notes,
            audio=audio,
            masked_room=masked,
            voice=dict(
                host=sum(1 for x in self.voices.values() if x["voice"] == "host"),
                other=sum(1 for x in self.voices.values() if x["voice"] != "host"),
                provisional=sum(1 for t in self.transcripts if not t.get("is_final")),
            ),
            **extras,
        )

    def asks_someone_else(self, text):
        """An @mention of anyone but the streamer herself (「@主播 几点下播？」 is to her)."""
        room = self.session.get("room") or {}
        own = [
            re.sub(r"\s", "", str(x))
            for x in (room.get("owner_nickname"), room.get("nickname"))
            if x
        ]
        mentions = re.findall(r"@\s?([^\s@，,。？?！!:：]{1,30})", text)
        if not mentions:
            return False
        if not own:  # her name unknown: only 「@主播」 is clearly to her
            return not any(m.startswith("主播") for m in mentions)
        return not any(
            m.startswith("主播") or m.startswith(name[:4]) or (len(m) >= 2 and name.startswith(m))
            for m in mentions
            for name in own
            if name
        )

    def asr_off(self):
        """r9 F1: why there was no speech recognition at all this session, or None.

        ``asr_off``: the session was started without it (``asr_enabled`` false, or its asr
        connection marked disabled / not_connected) and no transcript ever came in;
        ``no_audio``: the pulled stream had no audio track. A session with any transcript is
        never 「off」."""
        if self.transcripts:
            return None
        asr = ((self.session.get("connections") or {}).get("asr") or {}).get("status")
        # not_connected: the capture never ran recognition (switched off for the whole
        # service, or before AI was enabled) — still off, not a mic problem.
        if self.session.get("asr_enabled") is False or asr in ("disabled", "not_connected"):
            return "asr_off"
        if self.session.get("audio_track") == "missing":
            return "no_audio"
        return None

    def audio_gap(self, rows):
        """F11: minutes in which no voice at all was transcribed. The program cannot tell 「没收到
        声音」 from 「主播没说话」 there, so the review must not judge whether she spoke."""
        total = len(rows)
        missing = [
            r for r in rows if not (r.get("speech") or r.get("song") or r.get("other_voice"))
        ]
        note = None
        off = self.asr_off()
        if off:
            # r9 F1: no recognition was running, so there is nothing to judge her voice by;
            # say so plainly instead of 「没收到你的声音」 (which reads as a mic problem).
            note = (
                "本场没开语音识别，复盘只按读到的互动和数据整理，不评价你说了什么。"
                if off == "asr_off"
                else "这场直播的拉流里没有声音，复盘只按读到的互动和数据整理，不评价你说了什么。"
            )
        elif total and len(missing) == total:
            note = "这场没收到你的声音（收音可能没接通），下面只按弹幕和互动整理。"
        elif len(missing) >= 3:
            note = f"这场有{len(missing)}分钟没收到你的声音，这些时段只按弹幕和互动整理。"
        return dict(
            asr_off=off,
            missing_minutes=len(missing),
            total_minutes=total,
            missing_clocks=[r["clock"] for r in missing][:60],
            note=note,
        )

    def pk_section(self):
        """PK rounds and plain links for the page and the model (F1); None without PK."""
        rounds = self.pk_rounds()
        links = self.pk.links(self.pk.rounds())
        if not rounds and not links:
            return None
        rows = [{k: v for k, v in r.items() if k not in ("start", "end")} for r in rounds]
        link_rows = [
            dict(
                opponent=x["opponent"],
                at=x["start"].isoformat(),
                clock=f"{clock(x['start'])}–{clock(x['end'])}",
                seconds=int((x["end"] - x["start"]).total_seconds()),
                evidence_ids=[self.ref_event(x["event"])],
            )
            for x in links
        ]
        wins = sum(r["result"] == "win" for r in rounds)
        losses = sum(r["result"] == "lose" for r in rounds)
        draws = sum(r["result"] == "draw" for r in rounds)
        opponents = list(dict.fromkeys(r["opponent"] for r in rounds if r["opponent"]))
        line = ""
        if rounds:
            outcome = "、".join(
                part
                for part in (
                    f"赢 {wins} 局" if wins else "",
                    f"输 {losses} 局" if losses else "",
                    f"平 {draws} 局" if draws else "",
                )
                if part
            )
            line = f"这场打了 {len(rounds)} 局 PK" + (f"，{outcome}" if outcome else "")
            if opponents:
                line += "，对手：" + "、".join(opponents[:4]) + ("等" if len(opponents) > 4 else "")
        elif link_rows:
            line = "这场和其他主播连麦 " + str(len(link_rows)) + " 次"
        return dict(
            rounds=rows,
            links=link_rows,
            wins=wins,
            losses=losses,
            draws=draws,
            line=line,
            opponents=opponents,
        )

    def gift_section(self):
        return gift_section_of(self.gifts)


def gift_kpi(gifts):
    """「收到礼物」 KPI from the gift ledger (``review_gifts.session_gifts``), or None."""
    gifts = gifts or {}
    if not gifts.get("items"):
        return None
    count = sum(int(g.get("count") or 1) for g in gifts["items"])
    total = gifts.get("total_diamonds")
    unit = gifts.get("unit") or "钻"
    partial = "，部分礼物价值未知" if gifts.get("value_complete") is False else ""
    if any(
        g.get("price_basis") == "reference_unofficial" and g.get("diamonds") for g in gifts["items"]
    ):
        partial += "，含非官方参考价"
    return dict(
        key="gift",
        label="收到礼物",
        value=f"{count} 个",
        note=f"约 {total:g} {unit}（按礼物标价估算{partial}）"
        if type(total) in (int, float) and total
        else None,
    )


def refresh_gifts(digest, gifts):
    """A saved digest with its gift numbers recomputed from today's ledger.

    Saved reviews froze gift totals that included gifts the PK opponent received; the page
    shows the current (own-room only) ledger instead. The model-written text is not changed.
    """
    if not isinstance(digest, dict):
        return digest
    kpis = [
        k for k in digest.get("kpis") or [] if not (isinstance(k, dict) and k.get("key") == "gift")
    ]
    kpi = gift_kpi(gifts)
    if kpi:
        kpis.append(kpi)
    return {**digest, "gifts": gift_section_of(gifts), "kpis": kpis}


def refresh_saved(digest, db, owner, session):
    """``refresh_gifts`` with the current ledger; the saved digest unchanged on any error."""
    if not isinstance(digest, dict):
        return digest
    try:
        from .live_gifts import review_ledger_db

        gifts = review_ledger_db(db, owner, session)
    except Exception:
        return digest
    if not gifts or gifts.get("items") is None:
        return digest
    return refresh_gifts(digest, gifts)


def gift_section_of(gifts):
    gifts = gifts or {}
    items = [g for g in gifts.get("items", []) if g.get("nickname")]
    if not items:
        return None
    count, diamonds = Counter(), Counter()
    priced = all(type(g.get("diamonds")) in (int, float) for g in items)
    for g in items:
        count[g["nickname"]] += int(g.get("count") or 1)
        if priced:
            diamonds[g["nickname"]] += g["diamonds"]
    board = diamonds if priced else count
    names = Counter()
    for g in items:
        names[str(g.get("gift_name") or "礼物")] += int(g.get("count") or 1)
    return dict(
        priced=priced,
        top=[
            dict(nickname=n, count=count[n], diamonds=diamonds[n] if priced else None)
            # amount first, then count: free gifts (0 快币) still rank by how many were sent
            for n in sorted(board, key=lambda n: (-diamonds[n], -count[n]))[:5]
        ],
        kinds=[dict(name=n, count=c) for n, c in names.most_common(5)],
        unattributed=sum(
            int(g.get("count") or 1) for g in gifts.get("items", []) if not g.get("nickname")
        ),
        unit=gifts.get("unit") or "钻",
        source=gifts.get("source"),
    )


def event_phrase(event):
    kind = event.get("kind")
    if kind == "social":
        return "关注了主播"
    if kind == "fanclub":
        return "加入了粉丝团" if event.get("fanclub_action") == "join" else "粉丝团动态"
    if kind == "gift":
        name = event.get("gift_name") or "礼物"
        return f"送出{name}" + (f"×{event['count']}" if event.get("count") else "")
    return str(event.get("text") or "")


def select_even(items, limit):
    items = list(items)
    if len(items) <= limit:
        return items
    if limit <= 0:
        return []
    if limit == 1:
        return items[-1:]
    return [items[round(i * (len(items) - 1) / (limit - 1))] for i in range(limit)]


def build_digest(
    session,
    events,
    transcripts,
    rounds,
    advice_state,
    operator,
    gifts=None,
    insiders=None,
    focuses=None,
):
    digest = Digest(
        session, events, transcripts, rounds, advice_state, operator, gifts, insiders, focuses
    )
    value = digest.build()
    value["refs"] = digest.refs
    return value
