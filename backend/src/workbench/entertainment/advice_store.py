"""Private, transactional advice state and round receipts, scoped to a live session."""

import json
import sqlite3
from datetime import UTC, datetime

from .live_doorbell import DOORBELL
from .live_lifecycle import session_open
from .store import encode, now
from .workspace_reset import install_schema


def keep_plan_nodes(state, cards):
    """Plan node reminders stay on screen until they expire; round cards come after them."""
    current = datetime.now(UTC)
    kept = [
        c
        for c in state.get("active_cards", [])
        if c.get("kind") == "plan_node"
        and datetime.fromisoformat(c["expires_at"]) > current
        and c["id"] not in {x.get("id") for x in cards}
    ]
    return [*kept[:1], *cards]


# 线 0 滚动流：lane=reply 的回复卡单独成列表，不顶掉舞台卡。
REPLY_KEEP_SECONDS = 600
REPLY_KEEP_MAX = 40
# 回复卡出来超过这么久，或主播已念（feedback used，含页面自动判定 origin=auto），就不再合并新礼物。
REPLY_LOCK_SECONDS = 20
# merge_gift 允许改的字段（线 4 合并礼物后会重写文案）。
REPLY_MERGE_FIELDS = ("gift_merge", "say", "why", "bridge", "spoken_gifts", "techniques")
# 决定 4「更撩／更逗」：同一张回复卡最多改写这么多次；每一版原句都留在 flavor_history。
FLAVOR_MAX = 3
# techniques：改写后卡面引用的技巧卡跟着新句子走，「不合适」和招式统计记到对的卡上。
FLAVOR_FIELDS = ("say", "why", "bridge", "techniques")


# 复盘改版：实时总结只存最新一份；每次新的现场理解另记一条「在做什么、气氛、话题」，
# 复盘按它切话题段、气氛段。只在有变化时追加，最多 600 条；更早的丢掉。
SCENE_LOG_MAX = 600
SCENE_LOG_BEAT = 300  # 没变化时每 5 分钟也记一条


def _iso(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def append_scene_log(state, scene):
    at = scene.get("updated_at")
    if not at:
        return
    log = state.setdefault("scene_log", [])
    entry = dict(
        activity=str(scene.get("activity") or "")[:12] or None,
        mood=str(scene.get("mood") or "")[:4] or None,
        topic=str(scene.get("topic") or "").strip()[:30] or None,
    )
    if log and all(log[-1].get(k) == v for k, v in entry.items()):
        # 只记变化：没变就不再追加（复盘按「这条起一直到下一条」算）；但每隔 SCENE_LOG_BEAT 秒
        # 记一次「还是这样」，复盘才分得清「一直没变」和「现场理解停了」。
        last = _iso(log[-1].get("at"))
        current = _iso(at)
        if not last or not current or (current - last).total_seconds() < SCENE_LOG_BEAT:
            return
    log.append(dict(at=at, **entry))
    if len(log) > SCENE_LOG_MAX:
        del log[: len(log) - SCENE_LOG_MAX]


def prune_replies(cards, current):
    """Newest first; only the last ten minutes, at most forty cards."""
    kept = []
    for card in cards:
        try:
            age = (current - datetime.fromisoformat(card["created_at"])).total_seconds()
        except (KeyError, TypeError, ValueError):
            continue
        if age < REPLY_KEEP_SECONDS:
            kept.append(card)
    return kept[:REPLY_KEEP_MAX]


class AdviceStore:
    def __init__(self, store):
        self.store = store
        with store.connection(True) as db:
            for statement in """
              CREATE TABLE IF NOT EXISTS live_advice_state(
                owner TEXT NOT NULL,session_id TEXT NOT NULL,payload TEXT NOT NULL,
                PRIMARY KEY(owner,session_id));
              CREATE TABLE IF NOT EXISTS live_advice_rounds(
                owner TEXT NOT NULL,session_id TEXT NOT NULL,id TEXT NOT NULL,payload TEXT NOT NULL,
                PRIMARY KEY(owner,session_id,id));
            """.split(";"):
                if statement.strip():
                    db.execute(statement)
            install_schema(db)

    def get(self, owner, sid):
        with self.store.connection() as db:
            return self._get(db, owner, sid)

    @staticmethod
    def _get(db, owner, sid):
        row = db.execute(
            "SELECT payload FROM live_advice_state WHERE owner=? AND session_id=?", (owner, sid)
        ).fetchone()
        return json.loads(row[0]) if row else None

    @staticmethod
    def _save(db, owner, state):
        db.execute(
            "INSERT INTO live_advice_state VALUES(?,?,?) ON CONFLICT(owner,session_id) "
            "DO UPDATE SET payload=excluded.payload",
            (owner, state["session_id"], encode(state)),
        )
        # ring the page's doorbell (no-op unless a page listens and something it
        # shows changed). This runs inside the write transaction: the doorbell waits 80 ms
        # before the page is told, and the page reads once more shortly after if that read is
        # still behind the rung versions (LiveRoom.tsx). A rolled-back write at worst rings
        # for nothing; its change then reaches the page by the 1.5 s poll.
        try:
            DOORBELL.saved(owner, state)
        except Exception:  # noqa: BLE001 - never affects the write
            pass

    @staticmethod
    def _round(db, owner, sid, item):
        db.execute(
            "INSERT INTO live_advice_rounds VALUES(?,?,?,?) "
            "ON CONFLICT(owner,session_id,id) DO UPDATE SET payload=excluded.payload",
            (owner, sid, item["id"], encode(item)),
        )

    def initialize(self, owner, session, enabled, *, knowledge=None):
        if self.get(owner, session["id"]):
            return  # a moved session keeps its state, including its knowledge pin
        state = dict(
            session_id=session["id"],
            account_id=session["account_id"],
            enabled=enabled,
            paused=False,
            status="waiting" if enabled else "disabled",
            generation=1,
            version=1,
            cursor=0,
            operator_cursor=0,
            understood_through=0,
            memory={},
            active_advice=None,
            advice_history=[],
            round=None,
            requests=0,
            total_tokens=0,
            unknown_usage_requests=0,
            unknown_reserved_tokens=0,
            coverage={},
            warning=None,
            updated_at=now(),
        )
        if knowledge:
            state["knowledge_manifest_sha256"] = knowledge  # knowledge_pin.py
        with self.store.connection(True) as db:
            self._save(db, owner, state)

    def mutate(self, owner, sid, callback):
        with self.store.connection(True) as db:
            state = self._get(db, owner, sid)
            if not state:
                return None
            callback(state)
            state["version"] += 1
            state["updated_at"] = now()
            self._save(db, owner, state)
            return state

    def recover(self, owner, *, sids=None, keep=()):
        """P2: ``keep`` = sessions a live worker still runs; ``sids`` = only these."""
        keep = frozenset(keep)
        with self.store.connection(True) as db:
            for row in db.execute(
                "SELECT owner,session_id,payload FROM live_advice_state WHERE owner=?", (owner,)
            ).fetchall():
                sid = row["session_id"]
                if sid in keep or (sids is not None and sid not in sids):
                    continue
                state = json.loads(row["payload"])
                if state["status"] not in {"stopped", "disabled"}:
                    state.update(
                        status="stopped", active_advice=None, warning="服务重启，实时建议已停止。"
                    )
                    state["generation"] += 1
                    state["version"] += 1
                if state.get("round") and state["round"]["status"] == "running":
                    state["round"]["status"] = "interrupted"
                    state["round"]["finished_at"] = now()
                    self._round(db, row["owner"], row["session_id"], state["round"])
                self._save(db, row["owner"], state)

    def publish_program(self, owner, sid, generation, cards, round_id):
        """Show program cards (taboo fallback) when the model round of the batch failed.

        Returns True only when the cards were actually published; the failed round's record is
        updated too so post-live review sees them.
        """
        with self.store.connection(True) as db:
            state = self._get(db, owner, sid)
            if (
                not state
                or state["generation"] != generation
                or state["status"] in {"stopped", "disabled"}
            ):
                return False
            state["active_cards"] = keep_plan_nodes(state, cards)
            state["active_advice"] = cards[0]
            state["advice_history"] = (state["advice_history"] + cards)[-12:]
            item = state.get("round")
            if item and item.get("id") == round_id:
                item.update(cards=cards, advice=cards[0], publication_status="published")
                self._round(db, owner, sid, item)
            state["version"] += 1
            state["updated_at"] = now()
            self._save(db, owner, state)
            return True

    def push_program_card(self, owner, sid, generation, card, marker):
        """Add one program card (plan node reminder) beside the current cards, once per marker."""
        with self.store.connection(True) as db:
            state = self._get(db, owner, sid)
            if (
                not state
                or state["generation"] != generation
                or state["status"] in {"stopped", "disabled"}
                or marker in state.get("program_markers", [])
            ):
                return False
            state["program_markers"] = [*state.get("program_markers", []), marker][-50:]
            state["active_cards"] = [card, *state.get("active_cards", [])][:4]
            state["active_advice"] = card
            state["advice_history"] = (state["advice_history"] + [card])[-12:]
            state["version"] += 1
            state["updated_at"] = now()
            self._save(db, owner, state)
            return True

    def begin(self, owner, sid, item, coverage):
        def change(state):
            state.update(status="running", round=item, coverage=coverage, warning=None)

        return self.mutate(owner, sid, change)

    def reserve(self, owner, sid, generation, round_id, info, limits):
        """Persist before network send. A crash can overcount, never silently refund attempts."""
        with self.store.connection(True) as db:
            state = self._get(db, owner, sid)
            if not state or state["generation"] != generation or state["status"] == "stopped":
                raise ValueError("advice_stopped")
            reserve = int(
                info.get(
                    "reservation_units",
                    int(info.get("input_chars", 0)) + int(info.get("max_output_tokens", 0)),
                )
            )
            item = state["round"]
            if not item or item["id"] != round_id:
                raise ValueError("round_changed")
            item.setdefault("attempts", []).append(
                dict(
                    number=len(item.get("attempts", [])) + 1,
                    reserved_tokens=reserve,
                    reserved_at=now(),
                )
            )
            state["requests"] += 1
            state["unknown_usage_requests"] += 1
            state["unknown_reserved_tokens"] += reserve
            state["version"] += 1
            self._save(db, owner, state)
            self._round(db, owner, sid, item)

    def complete(self, owner, sid, generation, item, result, advice, *, error=None):
        with self.store.connection(True) as db:
            state = self._get(db, owner, sid)
            live_row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, sid)
            ).fetchone()
            live = json.loads(live_row[0]) if live_row else None
            permitted = live and (
                live["status"] in {"connecting", "running", "reconnecting"}
                or live.get("stop_reason") == "manual_reconnect"
            )
            if (
                not state
                or state["generation"] != generation
                or not permitted
                or not session_open(live)
            ):
                return False
            recorded = state.get("round") or item
            item["attempts"] = recorded.get("attempts", [])
            usage = result.get("usage", {})
            known = max(
                0,
                len(item["attempts"])
                - int(usage.get("unknown_usage_requests", len(item["attempts"]))),
            )
            released = sum(sorted(x["reserved_tokens"] for x in item["attempts"])[:known])
            state["unknown_reserved_tokens"] = max(0, state["unknown_reserved_tokens"] - released)
            state["unknown_usage_requests"] = max(0, state["unknown_usage_requests"] - known)
            state["total_tokens"] += max(0, int(usage.get("total_tokens", 0)))
            item.update(
                status="failed" if error else "completed",
                finished_at=now(),
                decision=result.get("decision"),
                reason=error or result.get("reason"),
                usage=usage,
                trace=result.get("trace", []),
                publication_status=result.get(
                    "publication_status", "published" if advice else "no_new_advice"
                ),
                # Retain each published instruction for post-live review; the short
                # in-memory advice_history remains only the next-round context window.
                advice=advice[0] if advice else None,
                cards=advice or [],
            )
            state["round"] = item
            # A completed model turn consumes its exact frozen input; failed turns are not replayed
            # endlessly. New events are required to retry, and all raw records remain queryable.
            state["cursor"] = item["to_seq"]
            state["operator_cursor"] = item.get("operator_through", state.get("operator_cursor", 0))
            item["completed"] = bool(
                result.get("completed", result.get("reason", "").startswith("model_"))
            )
            if not error and item["completed"]:
                state["understood_through"] = item["to_seq"]
                state["memory"] = result.get("memory", state["memory"])
                if advice:
                    state["active_cards"] = keep_plan_nodes(state, advice)
                    state["active_advice"] = advice[0]
                    state["advice_history"] = (state["advice_history"] + advice)[-12:]
            state["status"] = "paused" if state["paused"] else ("error" if error else "waiting")
            state["warning"] = (
                # D21: no quota/billing/rate-limit detail on screen; raw cause is logged.
                "AI 分析暂时不可用，稍后自动恢复；现场仍在接收。"
                if error in {"model_rate_limited", "model_quota_exhausted"}
                else "本轮达到技术处理边界；新内容到达后继续判断。"
                if result.get("reason")
                in {"request_limit", "token_limit", "tool_limit", "input_limit"}
                else "本轮建议未完成，现场仍在接收。"
                if error or not item["completed"]
                else None
            )
            if item.get("publication_status") == "freshness_rejected":
                state["warning"] = "本轮建议时效校验未通过，未显示新建议；现场继续接收。"
            state["coverage"]["attempted_through"] = item["to_seq"]
            state["coverage"]["understood_through"] = state.get("understood_through", 0)
            state["coverage"]["round_completed"] = item["completed"]
            state["version"] += 1
            state["updated_at"] = now()
            self._round(db, owner, sid, item)
            self._save(db, owner, state)
            return True

    # ------------------------------------------------------------- engine v2

    def _v2_open(self, db, owner, sid, generation):
        state = self._get(db, owner, sid)
        if (
            not state
            or state["generation"] != generation
            or state["status"] in {"stopped", "disabled"}
        ):
            return None
        live_row = db.execute(
            "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, sid)
        ).fetchone()
        live = json.loads(live_row[0]) if live_row else None
        if (
            not live
            or not session_open(live)
            or live["status"]
            not in {
                "connecting",
                "running",
                "reconnecting",
            }
        ):
            return None
        return state

    @staticmethod
    def _v2_usage(state, usage):
        state["requests"] += int(usage.get("requests", 0))
        state["total_tokens"] += max(0, int(usage.get("total_tokens", 0)))
        # A3: the split needed to price a live minute (DeepSeek prefix-cache hits are ~1/50).
        for key in (
            "prompt_tokens",
            "completion_tokens",
            "prompt_cache_hit_tokens",
            "prompt_cache_miss_tokens",
        ):
            value = usage.get(key)
            if type(value) is int and value > 0:
                state[key] = int(state.get(key) or 0) + value

    def save_scene(self, owner, sid, generation, scene, usage):
        """Latest scene understanding (also the transcript panel's 实时总结)."""
        with self.store.connection(True) as db:
            state = self._v2_open(db, owner, sid, generation)
            if not state:
                return False
            if scene is not None:  # None: only account usage of a failed understanding
                fresh = scene.get("updated_at") != (state.get("scene") or {}).get("updated_at")
                if fresh:
                    from .advice_v2 import update_sang

                    # 以现场为准: consecutive understandings that saw the streamer sing herself.
                    update_sang(state, scene.get("sang_evidence"))
                    append_scene_log(state, scene)
                state["scene"] = scene
            self._v2_usage(state, usage)
            state["version"] += 1
            state["updated_at"] = now()
            self._save(db, owner, state)
            return True

    def publish_v2(self, owner, sid, generation, item, card, *, dwell_seconds, skip=None):
        """Record one v2 card round; show its card (newest first) or remember why none came.

        A card stays visible at least `dwell_seconds`: the previous card remains beside the new
        one until then, and older ones move to `recent_cards` (last three) for look-back.
        """
        with self.store.connection(True) as db:
            state = self._v2_open(db, owner, sid, generation)
            if not state:
                return False
            self._v2_usage(state, item.get("usage") or {})
            current = datetime.now(UTC)
            if card:
                previous = [
                    c
                    for c in state.get("active_cards", [])
                    if c.get("kind") != "plan_node" and c["id"] != card["id"]
                ]
                young = [
                    c
                    for c in previous
                    if (current - datetime.fromisoformat(c["created_at"])).total_seconds()
                    < dwell_seconds
                ][:1]
                moved = [c for c in previous if c not in young]
                state["recent_cards"] = (moved + state.get("recent_cards", []))[:3]
                state["active_cards"] = keep_plan_nodes(state, [card, *young])
                state["active_advice"] = card
                state["advice_history"] = (state["advice_history"] + [card])[-12:]
                state["last_skip"] = None
                # Session-wide lists for the "ask a question / fixed line only once" rule.
                for key in ("used_questions", "used_phrases"):
                    if key in item:
                        state[key] = item.pop(key)
            elif skip:
                state["last_skip"] = skip
            item.update(
                advice=card,
                cards=[card] if card else [],
                publication_status="published" if card else (skip or {}).get("code", "no_card"),
            )
            state["round"] = item
            state["status"] = "paused" if state["paused"] else "waiting"
            state["warning"] = None
            state["version"] += 1
            state["updated_at"] = now()
            self._round(db, owner, sid, item)
            self._save(db, owner, state)
            return True

    # ------------------------------------------------------ 线 0：回复卡列表

    def publish_reply(self, owner, sid, generation, item, card):
        """Record one reply-lane round and append its card to ``reply_cards`` (newest first).

        Unlike ``publish_v2`` this never touches the stage (``active_cards`` / ``active_advice``)
        or ``state["round"]``: reply rounds run beside the stage rounds. ``card=None`` records a
        failed or skipped reply round only. Returns True when the round was recorded.
        """
        with self.store.connection(True) as db:
            state = self._v2_open(db, owner, sid, generation)
            if not state:
                return False
            self._v2_usage(state, item.get("usage") or {})
            if card and state.get("paused"):
                # 主播点了「暂停建议」：照记这一轮，但不出卡。
                item["publication_status"] = "paused"
                card = None
            if card:
                version = int(state.get("reply_version") or 0) + 1
                old = next(
                    (c for c in state.get("reply_cards") or [] if c.get("id") == card["id"]), None
                )
                # The same id again is a newer version of that card (the page keeps the newest).
                revision = int(old.get("revision") or 0) + 1 if old else 0
                card = {**card, "lane": "reply", "revision": revision, "reply_version": version}
                rest = [c for c in state.get("reply_cards") or [] if c.get("id") != card["id"]]
                state["reply_cards"] = prune_replies([card, *rest], datetime.now(UTC))
                state["reply_version"] = version
                for key in ("used_questions", "used_phrases"):
                    if key in item:
                        state[key] = item.pop(key)
            item.update(
                lane="reply",
                advice=card,
                cards=[card] if card else [],
                publication_status="published"
                if card
                else item.get("publication_status") or "no_card",
            )
            # The advice block's own version is left alone: reply cards travel in reply_cards.
            state["updated_at"] = now()
            self._round(db, owner, sid, item)
            self._save(db, owner, state)
            return True

    def finish_reply_round(self, owner, sid, generation, item, usage):
        """a reply card published before the model finished writing — record the
        round again once the rest is read, with its usage counted toward the session."""
        with self.store.connection(True) as db:
            state = self._v2_open(db, owner, sid, generation)
            if not state:
                return False
            self._v2_usage(state, usage or {})
            state["updated_at"] = now()
            self._round(db, owner, sid, item)
            self._save(db, owner, state)
            return True

    def merge_gift(self, owner, sid, generation, card_id, patch, usage=None):
        """Merge a repeat gift into reply card ``card_id`` (same id, revision + 1).

        Returns False (the caller publishes a new card instead) when the card is unknown or
        locked: older than ``REPLY_LOCK_SECONDS``, or already marked used (button or the page's
        automatic 「已念」). Only ``REPLY_MERGE_FIELDS`` are taken from ``patch``. ``usage`` (the
        model call that rewrote the line, if any) is added to the session's usage.
        """
        with self.store.connection(True) as db:
            state = self._v2_open(db, owner, sid, generation)
            if not state:
                return False
            cards = state.get("reply_cards") or []
            card = next((c for c in cards if c.get("id") == card_id), None)
            if not card:
                return False
            current = datetime.now(UTC)
            try:
                age = (current - datetime.fromisoformat(card["created_at"])).total_seconds()
            except (KeyError, TypeError, ValueError):
                return False
            if age > REPLY_LOCK_SECONDS or self._used(db, owner, sid, card_id):
                return False
            version = int(state.get("reply_version") or 0) + 1
            if "say" in patch and card.get("flavor") and patch["say"] != card.get("say"):
                # the merge rewrote a 「更撩／更逗」 line in the plain voice; the line
                # it replaced joins the history and the card is no longer 「更撩版」.
                card["flavor_history"] = [*(card.get("flavor_history") or []), card.get("say")][
                    -(FLAVOR_MAX + 1) :
                ]
                card.pop("flavor", None)
            for key in REPLY_MERGE_FIELDS:
                if key in patch:
                    card[key] = patch[key]
            card["revision"] = int(card.get("revision") or 0) + 1
            card["reply_version"] = version
            state["reply_version"] = version
            self._v2_usage(state, usage or {})
            state["updated_at"] = now()
            self._save(db, owner, state)
            self._sync_round(db, owner, sid, card_id, card)
            return True

    def _sync_round(self, db, owner, sid, card_id, card):
        """The round record keeps the card as last shown (post-live review, technique stats)."""
        for (raw,) in db.execute(
            "SELECT payload FROM live_advice_rounds WHERE owner=? AND session_id=? "
            "ORDER BY rowid DESC LIMIT 200",
            (owner, sid),
        ).fetchall():
            round_item = json.loads(raw)
            if any(c.get("id") == card_id for c in round_item.get("cards") or []):
                round_item["cards"] = [
                    dict(card) if c.get("id") == card_id else c for c in round_item["cards"]
                ]
                if (round_item.get("advice") or {}).get("id") == card_id:
                    round_item["advice"] = dict(card)
                self._round(db, owner, sid, round_item)
                break

    def rewrite_flavor(
        self, owner, sid, generation, card_id, patch, *, flavor, base_revision, usage=None
    ):
        """the streamer's 「更撩／更逗」 rewrote reply card ``card_id`` (same id,
        revision + 1, the line before goes to ``flavor_history``). Returns "ok", or why not:
        "missing" (no such card / session closed), "used" (she read it or tapped 用上了 /
        不合适 while it was written: the rewrite is dropped), "stale" (the card changed — a
        gift merge — since the request: the caller writes again on the new version),
        "limit". Unlike ``merge_gift`` there is no age lock: she asked for it."""
        with self.store.connection(True) as db:
            state = self._v2_open(db, owner, sid, generation)
            if not state:
                return "missing"
            self._v2_usage(state, usage or {})  # the call happened, whatever comes of it
            card = next((c for c in state.get("reply_cards") or [] if c.get("id") == card_id), None)
            if not card:
                state["updated_at"] = now()
                self._save(db, owner, state)
                return "missing"
            if self._used(db, owner, sid, card_id):
                result = "used"
            elif int(card.get("revision") or 0) != int(base_revision):
                result = "stale"
            elif int(card.get("flavor_count") or 0) >= FLAVOR_MAX:
                result = "limit"
            else:
                result = "ok"
            version = int(state.get("reply_version") or 0) + 1
            if result == "ok":
                history = [*(card.get("flavor_history") or []), card.get("say") or ""]
                for key in FLAVOR_FIELDS:
                    if key in patch:
                        card[key] = patch[key]
                if "bridge" not in patch:
                    card.pop("bridge", None)  # the old 节目桥段 belonged to the old line
                card.pop("tone", None)  # this line is the rewrite's, not the session tone's
                card.update(
                    flavor=flavor,
                    flavor_count=int(card.get("flavor_count") or 0) + 1,
                    flavor_history=history[-(FLAVOR_MAX + 1) :],
                    flavor_state={"state": "done", "flavor": flavor, "at": now()},
                    revision=int(card.get("revision") or 0) + 1,
                    reply_version=version,
                )
                state["reply_version"] = version
            state["updated_at"] = now()
            self._save(db, owner, state)
            if result == "ok":
                self._sync_round(db, owner, sid, card_id, card)
            return result

    def flavor_failed(self, owner, sid, generation, card_id, *, flavor, reason, usage=None):
        """A rewrite that could not be shown: the card keeps its line and says so
        (``flavor_state.state = failed``), so the page stops waiting at once."""
        with self.store.connection(True) as db:
            state = self._v2_open(db, owner, sid, generation)
            if not state:
                return False
            self._v2_usage(state, usage or {})
            card = next((c for c in state.get("reply_cards") or [] if c.get("id") == card_id), None)
            if card is not None:
                version = int(state.get("reply_version") or 0) + 1
                card["flavor_state"] = {
                    "state": "failed",
                    "flavor": flavor,
                    "reason": str(reason or "")[:60],
                    "at": now(),
                }
                card["reply_version"] = version
                state["reply_version"] = version
            state["updated_at"] = now()
            self._save(db, owner, state)
            return card is not None

    @staticmethod
    def _used(db, owner, sid, card_id):
        try:
            row = db.execute(
                "SELECT 1 FROM live_operator_actions WHERE owner=? AND session_id=? "
                "AND json_extract(payload,'$.kind')='feedback' "
                "AND json_extract(payload,'$.advice_id')=? "
                "AND json_extract(payload,'$.value') IN ('used','unsuitable') LIMIT 1",
                (owner, sid, card_id),
            ).fetchone()
        except sqlite3.OperationalError:  # operator table not created yet
            return False
        return row is not None

    def replies(self, owner, sid, after=0):
        """Reply cards for the page: all of them, or (``after`` > 0) only those added or changed
        since reply version ``after``. A stale ``after`` (newer than the store) gets all of them.
        """
        state = self.get(owner, sid) if sid else None
        if not state:
            return {"version": 0, "cards": [], "delta": False}
        version = int(state.get("reply_version") or 0)
        cards = prune_replies(state.get("reply_cards") or [], datetime.now(UTC))
        if 0 < after <= version:
            return {
                "version": version,
                "cards": [c for c in cards if int(c.get("reply_version") or 0) > after],
                "delta": True,
            }
        return {"version": version, "cards": cards, "delta": False}

    def stop(self, owner, sid, reason):
        def change(state):
            state.update(status="stopped", active_advice=None, warning=None)
            state["generation"] += 1
            if state.get("round") and state["round"]["status"] == "running":
                state["round"].update(status="cancelled", reason=reason, finished_at=now())

        state = self.mutate(owner, sid, change)
        if state and state.get("round"):
            with self.store.connection(True) as db:
                self._round(db, owner, sid, state["round"])

    def history(self, owner, sid, limit=20):
        with self.store.connection() as db:
            return [
                json.loads(x[0])
                for x in db.execute(
                    "SELECT payload FROM live_advice_rounds WHERE owner=? AND session_id=? "
                    "ORDER BY rowid DESC LIMIT ?",
                    (owner, sid, limit),
                )
            ]
