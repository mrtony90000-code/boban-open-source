"""How well each technique works for each streamer.

Signals per shown advice card, all read from records that already exist (no new table, no
model call):
- button: the streamer's "用上了 / 不合适" (`live_operator_actions`, kind=feedback);
- implicit adoption: within 150 s of the card the streamer said words of it she had not said
  in the 150 s before (`review_digest.SpeechTimeline.said` over final transcripts, sung
  lyrics skipped;, the same test as the review's 可用率);
- review conclusion: the post-live review model's per-card verdict (`result.v3.adoption`)
  confirms or rejects the implicit candidate.

A technique is counted under several keys: the knowledge card ids the advice card was built
from (`card["techniques"]`, e.g. "KT-146"), their categories ("cat:PK拉票") and the card's
kind/hook label ("hook:引导送礼"). Counts are kept per streamer (owner + account) and across
all streamers; a new streamer's numbers start from the all-streamer average (Beta-style
smoothing), so only counts are shared between streamers, never anyone's words.

Interface requirement for the advice owner (A): save the knowledge card ids each advice card
was built from on the saved card, `card["techniques"] = ["KT-…", …]`. Without it only the
`hook:` keys are counted, and `technique_cards(stats=…)` cannot move any knowledge card.

Wired into the live card rounds by through `StreamerStats` below, behind the
settings switch `advice_v2_technique_stats` (default off).

Usage (advice / review owners):

    stats_reader = TechniqueStats(store)  # one long-lived instance per service: it caches
    stats = stats_reader.streamer(owner, account_id, reader=reader, session_id=sid)
    cards = live_knowledge.technique_cards(reader, tags, stats=stats, ...)
    stats["top"]            # the streamer's best categories, for the review page

Everything returned is numbers and labels; it never contains transcript or chat text.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import sqlite3
import threading
import time
import weakref
from collections import defaultdict

from .account_origin import SQL_IS_SYSTEM_PICK
from .review_digest import HOOK_LABELS, KIND_LABELS, SpeechTimeline, parse

log = logging.getLogger(__name__)

CANDIDATE_WEIGHT = 0.5  # implicit match the review has not confirmed (yet)
PRIOR_STRENGTH = 10.0  # pseudo-cards behind every prior
MIN_SUPPORT = 3  # cards shown (all streamers) before a key moves ranking on its own
MIN_OTHERS = 5  # other streamers' cards before their totals are shown
PROTECTED_CATEGORIES = {"合规禁区"}  # reminders the streamer does not like still show
SESSION_CATEGORY_EFFECT = -0.5  # siblings of a card marked 不合适 this session (the card: -1)
TECHNIQUE_ID = re.compile(r"KT-\d{3,4}")
SUNG = "唱歌歌词"
LIVE_STATUSES = {"starting", "connecting", "running", "reconnecting", "stopping"}
ZERO = dict(shown=0, adopted=0.0, clicked=0, implicit=0.0, confirmed=0, rejected=0, unsuitable=0)


def card_keys(card):
    """Keys an advice card counts under (before category expansion)."""
    keys = []
    raw = card.get("techniques") or card.get("technique_ids") or []
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, list):
        for item in raw:
            value = item.get("id") if isinstance(item, dict) else item
            if isinstance(value, str) and TECHNIQUE_ID.fullmatch(value) and value not in keys:
                keys.append(value)
    label = HOOK_LABELS.get(card.get("hook")) or KIND_LABELS.get(card.get("kind"))
    if label:
        keys.append("hook:" + label)
    # a card the streamer rewrote 「更撩／更逗」 also counts under its flavor.
    if card.get("flavor") in {"flirt", "tease"}:
        keys.append("flavor:" + card["flavor"])
    return keys


def session_outcomes(cards, feedback, transcripts, *, sung=(), verdicts=None):
    """One row per shown card: {keys, adopted, clicked, implicit, confirmed, rejected,
    unsuitable}. `feedback` maps advice id → "used"/"unsuitable"; `transcripts` are
    (received_at, text, piece_id) for final pieces; `verdicts` maps advice id → bool from the
    review. Pure function: the store-reading side lives in `TechniqueStats`."""
    verdicts = verdicts or {}
    sung = set(sung or ())
    speech = SpeechTimeline((parse(t[0]), str(t[1] or "")) for t in transcripts if t[2] not in sung)
    rows, seen = [], set()
    for card in cards:
        cid = card.get("id")
        if not cid or cid in seen or not str(card.get("say") or "").strip():
            continue
        seen.add(cid)
        keys = card_keys(card)
        if not keys and card.get("techniques") != []:
            continue
        # a card that followed none of the offered knowledge cards (empty
        # `techniques`) moves no key but still counts as a shown card in the base rates, as
        # it did when it took the round's ids.
        verdict = feedback.get(cid)
        clicked = verdict == "used"
        auto = verdict == "auto_used"  # 回复流: the page's own 「已念」 (source=auto)
        implicit, confirmed, rejected = 0.0, 0, 0
        created = parse(card.get("created_at"))
        # the same 「说出来了」 test as the review's 可用率 — words she said
        # after the card that she had not said in the 150 s before (a card often repeats
        # what she just said; the old ≥15 % match counted that as taken).
        # a rewritten card counts when she said any of its versions.
        versions = [card.get("say"), *(card.get("flavor_history") or [])]
        candidate = bool(speech and created and any(speech.said(v, created) for v in versions if v))
        review = verdicts.get(cid)
        if review is True and candidate:
            implicit, confirmed = 1.0, 1
        elif review is True:
            # An older review confirmed a loosely matched card the 「说出来了」 test does not
            # count: half weight, like an unconfirmed match.
            implicit = CANDIDATE_WEIGHT
        elif review is False:
            rejected = 1
        elif candidate or auto:
            implicit = CANDIDATE_WEIGHT
        rows.append(
            dict(
                keys=keys,
                adopted=max(1.0 if clicked else 0.0, implicit),
                clicked=int(clicked),
                implicit=implicit,
                confirmed=confirmed,
                rejected=rejected,
                unsuitable=int(verdict == "unsuitable"),
            )
        )
    return rows


def _add(target, row):
    target["shown"] += 1
    for field in ("adopted", "clicked", "implicit", "confirmed", "rejected", "unsuitable"):
        target[field] += row[field]


def aggregate(rows, categories=None):
    """{key: counts} with every knowledge id also counted under "cat:<category>"."""
    categories = categories or {}
    out = defaultdict(lambda: dict(ZERO))
    for row in rows:
        keys = list(row["keys"])
        for key in row["keys"]:
            cat = categories.get(key)
            if cat and "cat:" + cat not in keys:
                keys.append("cat:" + cat)
        for key in keys:
            _add(out[key], row)
    return out


def _rate(hits, shown, prior, strength=PRIOR_STRENGTH):
    return (hits + strength * prior) / (shown + strength)


def everyone_prior(all_rows, categories=None):
    """All streamers' part of `score` (the same for every streamer until the next rescan)."""
    total = len(all_rows)
    return dict(
        everyone=aggregate(all_rows, categories),
        total=total,
        base=_rate(sum(r["adopted"] for r in all_rows), total, 0.1, 10.0),
        base_bad=_rate(sum(r["unsuitable"] for r in all_rows), total, 0.02, 10.0),
    )


def score(personal_rows, all_rows, categories=None, *, session_rows=(), everyone=None):
    """Effect per key in [-1, 1] for one streamer, with all streamers as the prior.
    `everyone` is `everyone_prior(all_rows, categories)` when the caller already has it."""
    shared = everyone or everyone_prior(all_rows, categories)
    everyone, total = shared["everyone"], shared["total"]
    base, base_bad = shared["base"], shared["base_bad"]
    mine = aggregate(personal_rows, categories)
    now = aggregate(session_rows, categories)
    keys, session_bad = {}, []
    for key in set(everyone) | set(mine) | set(now):  # a live session's click counts too
        g, m = everyone.get(key, ZERO), mine.get(key, ZERO)
        prior = _rate(g["adopted"], g["shown"], base)
        prior_bad = _rate(g["unsuitable"], g["shown"], base_bad)
        rate = _rate(m["adopted"], m["shown"], prior)
        bad = _rate(m["unsuitable"], m["shown"], prior_bad)
        # Log ratio against the average card: average → 0, 4× as often taken → +1, a quarter
        # as often → −1. Clicked "不合适" above the average pulls it down further.
        lift = math.log(max(rate, 1e-6) / max(base, 1e-6)) / math.log(4)
        penalty = max(0.0, bad - base_bad) * 5.0
        effect = max(-1.0, min(1.0, lift - penalty))
        if now.get(key, ZERO)["unsuitable"]:
            effect = -1.0  # "不合适" counts at once for the rest of this session
            session_bad.append(key)
        others = g["shown"] - m["shown"]
        keys[key] = dict(
            shown=m["shown"],
            adopted=round(m["adopted"], 2),
            clicked=m["clicked"],
            implicit=round(m["implicit"], 2),
            confirmed=m["confirmed"],
            rejected=m["rejected"],
            unsuitable=m["unsuitable"],
            # Other streamers' totals only once several cards stand behind them, so one other
            # streamer's numbers cannot be read off a rarely used key.
            all_shown=g["shown"] if others >= MIN_OTHERS else None,
            all_adopted=round(g["adopted"], 2) if others >= MIN_OTHERS else None,
            rate=round(rate, 4),
            prior=round(prior, 4),
            effect=round(effect, 3),
            support=g["shown"],  # everyone's rows already include this streamer's
        )
    top = sorted(
        (
            (v["effect"], k)
            for k, v in keys.items()
            if (k.startswith("cat:") or k.startswith("hook:"))
            and v["shown"] >= MIN_SUPPORT
            and v["adopted"] > 0
        ),
        reverse=True,
    )[:3]
    return dict(
        cards_seen=len(personal_rows),
        all_cards=total,
        base_rate=round(base, 4),
        keys=keys,
        session_unsuitable=sorted(session_bad),
        top=[dict(key=k, label=k.split(":", 1)[1], effect=e) for e, k in top],
    )


def excluded_now(stats, card):
    """a card the streamer marked 不合适 in this session is not retrieved
    again in this session (it is out of the picks, not just lower). Compliance reminders
    still show. Later sessions count it through the usual effect (-1 in the history)."""
    if card.get("category") in PROTECTED_CATEGORIES:
        return False
    try:
        return card.get("id") in set((stats or {}).get("session_unsuitable") or ())
    except TypeError:
        return False


def effect_for(stats, card):
    """Ranking shift source for one knowledge card: its own id when it has been shown often
    enough, else its category. Compliance categories never go below 0."""
    keys = (stats or {}).get("keys") or {}
    effect = 0.0
    own = keys.get(card.get("id"))
    cat = keys.get("cat:" + str(card.get("category")))
    session_bad = set((stats or {}).get("session_unsuitable") or ())
    mine = own and own["support"] >= MIN_SUPPORT
    if mine:
        effect = own["effect"]
    elif cat and cat["support"] >= MIN_SUPPORT:
        effect = cat["effect"]
    if not isinstance(effect, (int, float)) or not math.isfinite(effect):
        effect = 0.0
    if card.get("id") in session_bad:
        effect = -1.0  # this session's "不合适" on this very card, however little history
    elif "cat:" + str(card.get("category")) in session_bad:
        # the rest of its category goes -0.5 this session, so the card she
        # rejected falls behind its siblings. The category's own history is not used here
        # (it is mostly that rejected card); a sibling's own lower history stays.
        effect = min(effect, SESSION_CATEGORY_EFFECT) if mine else SESSION_CATEGORY_EFFECT
    effect = max(-1.0, min(1.0, float(effect)))
    if card.get("category") in PROTECTED_CATEGORIES:
        effect = max(0.0, effect)
    return effect


def _rows_of(db, sql, args):
    """All rows, or none when that table does not exist (the other signals still count)."""
    try:
        return db.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        return []


def _optional(db, sql, args):
    try:
        return db.execute(sql, args).fetchone()
    except sqlite3.OperationalError:
        return None


class TechniqueStats:
    """Reads saved sessions (read-only) and keeps per-session outcome rows cached; a session
    is recomputed only when its rounds, feedback, transcripts or review change."""

    def __init__(self, store, *, min_interval=5.0, max_age=600.0, settled_only=False):
        """`settled_only` (live card rounds): history counts only sessions that
        are no longer live; a settled session is read once and again only when its
        fingerprint changes (a review finishing), never on `max_age`. The session asked
        about (`streamer(session_id=…)`) adds just its own clicks, read cheaply each time."""
        self.store = store
        self.min_interval = min_interval
        self.max_age = max_age
        self.settled_only = settled_only
        self._scanned = float("-inf")
        self._lock = threading.Lock()
        self._rows = {}  # (owner, sid) -> (fingerprint, account, rows, read_at)
        self._version = 0  # bumped on every rescan
        self._prior = None  # (version, categories, everyone_prior(...)) for the latest rescan
        self._cats = weakref.WeakKeyDictionary()  # reader -> {knowledge id: category}

    def _categories(self, reader):
        if reader is None:
            return {}
        try:
            reader.technique_meta()  # refuses a card file changed after load
            hit = self._cats.get(reader)
            if hit is None:
                hit = {c["id"]: c["category"] for c in reader.techniques()}
                self._cats[reader] = hit
            return hit
        except TypeError:  # reader without weak references: no cache
            try:
                return {c["id"]: c["category"] for c in reader.techniques()}
            except Exception:  # noqa: BLE001 - categories are optional
                return {}
        except Exception:  # noqa: BLE001 - KnowledgeError, odd reader: no categories
            return {}

    def _fingerprints(self, db):
        prints = defaultdict(list)
        for table in (
            "live_advice_rounds",
            "live_operator_actions",
            "live_transcripts",
            "live_reviews",
            "live_advice_state",
        ):
            # Several writers update rows in place (review completion, partial → final
            # transcript, round upsert), so the payload size is part of the fingerprint.
            try:
                found = db.execute(
                    f"SELECT owner, session_id, count(*), max(rowid), total(length(payload)) "
                    f"FROM {table} GROUP BY owner, session_id"
                ).fetchall()
            except sqlite3.OperationalError:  # table not created yet in this deployment
                found = []
            for owner, sid, count, last, size in found:
                if table != "live_advice_state":
                    prints[(owner, sid)].append((table, count, last, size))
                elif (owner, sid) in prints:
                    prints[(owner, sid)].append((table, count, last, size))
        return prints

    def _load(self, db, owner, sid, *, clicks_only=False):
        # only the streamer's view; an older session stored as
        # viewer_role="companion" counts as the streamer's own, like every other.
        cards = []
        for (payload,) in _rows_of(
            db,
            "SELECT payload FROM live_advice_rounds WHERE owner=? AND session_id=? ORDER BY rowid",
            (owner, sid),
        ):
            try:
                item = json.loads(payload)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            # The v2 engine saves the knowledge ids the round offered (`technique_ids`, up to
            # two). Since -9 each card saves the one it actually followed
            # (`techniques`, possibly empty) and that wins; only older cards without the key
            # take the round's. Program-made cards (smooth fallback) were not built from them.
            round_ids = item.get("technique_ids")
            for card in item.get("cards") or ([item["advice"]] if item.get("advice") else []):
                if not isinstance(card, dict):
                    continue
                if (
                    round_ids
                    and "techniques" not in card
                    and not card.get("technique_ids")
                    and not card.get("program")
                ):
                    card = {**card, "techniques": round_ids}
                cards.append(card)
        feedback = {}
        for (payload,) in _rows_of(
            db,
            "SELECT payload FROM live_operator_actions WHERE owner=? AND session_id=? ORDER BY seq",
            (owner, sid),
        ):
            try:
                action = json.loads(payload)
            except ValueError:
                continue
            if not isinstance(action, dict):
                continue
            if action.get("kind") == "feedback" and action.get("advice_id"):
                value = action.get("value")
                if action.get("origin") == "auto":
                    # 回复流: the page judged she read it (origin=auto) — an
                    # implicit hit (CANDIDATE_WEIGHT), not a click, never over her own button.
                    if feedback.get(action["advice_id"]) is None:
                        feedback[action["advice_id"]] = "auto_used" if value == "used" else None
                    continue
                feedback[action["advice_id"]] = value
        if clicks_only:  # the live session: its buttons count now, the rest once it ends
            return session_outcomes(cards, feedback, [])
        transcripts = [
            (at, text, pid)
            for at, text, final, pid in _rows_of(
                db,
                "SELECT json_extract(payload,'$.received_at'), json_extract(payload,'$.text'), "
                "json_extract(payload,'$.is_final'), "
                "coalesce(json_extract(payload,'$.id'), piece_id) FROM live_transcripts "
                "WHERE owner=? AND session_id=?",
                (owner, sid),
            )
            if final
        ]
        sung = set()
        row = _optional(
            db,
            "SELECT json_extract(payload,'$.scene.speech_labels') FROM live_advice_state "
            "WHERE owner=? AND session_id=?",
            (owner, sid),
        )
        if row and row[0]:
            try:
                labels = json.loads(row[0])
                sung = {k for k, v in labels.items() if v == SUNG}
            except (ValueError, AttributeError):
                sung = set()
        verdicts = {}
        row = _optional(
            db,
            "SELECT json_extract(payload,'$.result.v3.adoption'), "
            "json_extract(payload,'$.snapshot.digest.refs') FROM live_reviews "
            "WHERE owner=? AND session_id=? ORDER BY version DESC LIMIT 1",
            (owner, sid),
        )
        if row and row[0] and row[1]:
            try:
                adoption, refs = json.loads(row[0]), json.loads(row[1])
                for item in adoption:
                    record = (refs.get(item.get("card")) or {}).get("record_id")
                    if record and isinstance(item.get("used"), bool):
                        verdicts[record] = item["used"]
            except (ValueError, AttributeError, TypeError):
                verdicts = {}
        return session_outcomes(cards, feedback, transcripts, sung=sung, verdicts=verdicts)

    def _all_rows(self):
        now = time.monotonic()
        if now - self._scanned < self.min_interval:
            return dict(self._rows)  # one rescan per few seconds is plenty for live rounds
        try:
            rows = self._read_rows()
        except sqlite3.Error:  # live tables not created in this deployment yet
            return dict(self._rows)
        self._scanned = now
        self._version += 1
        return rows

    def _read_rows(self):
        with self.store.connection() as db:
            prints = self._fingerprints(db)
            accounts = {}
            for owner, sid, account, status in db.execute(
                # 系统帮找的账号的场次（别人的直播间）不进技巧统计。
                "SELECT owner, id, account_id, json_extract(payload,'$.status') "
                "FROM live_sessions WHERE NOT " + SQL_IS_SYSTEM_PICK.format(col="payload")
            ):
                if self.settled_only and status in LIVE_STATUSES:
                    continue  # still live: its rows change every round
                accounts[(owner, sid)] = account
            with self._lock:
                for key, fp in prints.items():
                    if key not in accounts:
                        continue
                    fp = tuple(sorted(fp))
                    hit = self._rows.get(key)
                    # Same fingerprint and fresh enough: reuse. The fingerprint (count, rowid,
                    # payload size) can miss a same-length in-place edit, so every session is
                    # also re-read after `max_age` seconds.
                    # settled_only: a finished session's only later write is its review,
                    # which changes the payload size, so `max_age` re-reads are skipped.
                    if hit and hit[0] == fp:
                        if self.settled_only or time.monotonic() - hit[3] < self.max_age:
                            continue
                    try:
                        items = self._load(db, *key)
                    except (sqlite3.Error, ValueError, TypeError, AttributeError, KeyError):
                        items = []  # one damaged session never breaks the others
                    self._rows[key] = (fp, accounts[key], items, time.monotonic())
                for key in list(self._rows):
                    if key not in prints or key not in accounts:
                        del self._rows[key]
                return dict(self._rows)

    def streamer(self, owner, account_id, *, reader=None, session_id=None):
        """Stats for one streamer (owner + account). `reader` maps knowledge ids to their
        categories; `session_id` makes this session's "不合适" clicks count immediately."""
        rows = self._all_rows()
        categories = self._categories(reader)
        version = self._version
        live = []
        if self.settled_only and session_id and (owner, session_id) not in rows:
            try:
                with self.store.connection() as db:
                    live = self._load(db, owner, session_id, clicks_only=True)
            except (sqlite3.Error, ValueError, TypeError, AttributeError, KeyError):
                live = []
        everyone, personal, current = [], [], []
        for (o, sid), (_, account, items, _) in rows.items():
            everyone.extend(items)
            if o == owner and account == account_id:
                personal.extend(items)
                if sid == session_id:
                    current.extend(items)
        cached = self._prior
        if cached and cached[0] == version and cached[1] is categories:
            shared = cached[2]
        else:
            shared = everyone_prior(everyone, categories)
            self._prior = (version, categories, shared)
        current.extend(live)
        result = score(personal, everyone, categories, session_rows=current, everyone=shared)
        result.update(owner_scope="streamer", account_id=account_id)
        return result


class StreamerStats:
    """One per service for the live card rounds. A round never waits for it.

    - `get` returns at once: the cached numbers for (owner, account, session), or None the
      first time. When they are older than `ttl` seconds the key is queued and one
      background thread (per service) refreshes the queue; the next round sees the result.
    - History = settled sessions only (`TechniqueStats(settled_only=True)`), rescanned at
      most every `history_interval` seconds; the live session adds just its own button
      clicks on each refresh, so a 「不合适」 reaches the ranking within about `ttl` plus
      one refresh.
    - Cold start: a new streamer starts from all streamers' numbers; with no history at all
      every effect is 0 and the ranking is the plain retrieval.
    """

    def __init__(self, store, *, ttl=30.0, history_interval=300.0, keep=600.0):
        self.stats = TechniqueStats(store, min_interval=history_interval, settled_only=True)
        self.ttl, self.keep = ttl, keep
        self._hits = {}  # (owner, account, sid) -> (monotonic, result)
        self._pending = {}  # key -> reader, waiting for the refresher
        self._mutex = threading.Lock()
        self._running = False

    def cached(self, owner, account_id, session_id):
        hit = self._hits.get((owner, account_id, session_id))
        return hit[1] if hit else None

    def _drain(self):
        while True:
            with self._mutex:
                if not self._pending:
                    self._running = False
                    return
                key, reader = self._pending.popitem()
            try:
                result = self.stats.streamer(key[0], key[1], reader=reader, session_id=key[2])
            except Exception:  # noqa: BLE001 - stats are optional; keep the last numbers
                log.warning("technique stats refresh failed", exc_info=True)
                continue
            now = time.monotonic()
            self._hits[key] = (now, result)
            for old in [k for k, (at, _) in list(self._hits.items()) if now - at > self.keep]:
                self._hits.pop(old, None)

    def _start(self):
        try:
            loop = asyncio.get_running_loop()
            future = loop.run_in_executor(None, self._run)
        except Exception:  # noqa: BLE001 - e.g. executor shut down: try again next round
            with self._mutex:
                self._running = False
            return
        future.add_done_callback(_swallow)

    def _run(self):
        try:
            self._drain()  # clears `_running` itself, under the mutex, when the queue is empty
        except BaseException:
            with self._mutex:
                self._running = False
            raise

    async def get(self, owner, account_id, session_id, reader=None):
        key = (owner, account_id, session_id)
        hit = self._hits.get(key)
        if hit and time.monotonic() - hit[0] < self.ttl:
            return hit[1]
        with self._mutex:
            self._pending[key] = reader
            start = not self._running
            self._running = True
        if start:
            self._start()
        return hit[1] if hit else None


def _swallow(future):
    if not future.cancelled():
        future.exception()
