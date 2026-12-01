"""Explicit, session-scoped operator input; never counted as platform observations."""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .live_tone import clean, session_flavor, write_preference
from .service import ServiceError
from .store import encode, now
from .workspace_reset import install_schema


class OperatorAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action_id: str = Field(min_length=8, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    kind: Literal["priority", "feedback", "phase", "density", "flavor", "tone"]
    event_seq: int | None = Field(default=None, ge=1, strict=True)
    advice_id: str | None = Field(default=None, min_length=1, max_length=160)
    value: Literal["used", "unsuitable"] | None = None
    # feedback 由谁给的。button = 主播点「用上了 / 不合适」；auto = 页面用转写比对
    # 自动判定「主播已念」（只会是 used）。缺省 button。technique_stats 把 auto 按隐式命中算。
    origin: Literal["button", "auto"] | None = None
    phase_index: int | None = Field(default=None, ge=0, le=100, strict=True)
    # 建议多一点 / 标准 / 少一点 for this session .
    density: Literal["more", "standard", "less"] | None = None
    # 主播点主卡「更撩／更逗」改写回复卡；base_revision 是点的时候的版本。
    flavor: Literal["flirt", "tease"] | None = None
    base_revision: int | None = Field(default=None, ge=0, le=1000, strict=True)
    # 本场味道：「改回默认」（none）；flirt / tease 也接受（直接设本场味道，不改写卡）。
    tone: Literal["flirt", "tease", "none"] | None = None

    @model_validator(mode="after")
    def exact_fields(self):
        values = self.model_dump(exclude_none=True)
        wanted = {"action_id", "kind"} | {
            "priority": {"event_seq"},
            "feedback": {"advice_id", "value"},
            "phase": {"phase_index"},
            "density": {"density"},
            "flavor": {"advice_id", "flavor", "base_revision"},
            "tone": {"tone"},
        }[self.kind]
        if self.kind == "feedback" and "origin" in values:
            wanted = wanted | {"origin"}
            if self.origin == "auto" and self.value != "used":
                raise ValueError("operator_action_fields")
        if set(values) != wanted or self.model_fields_set != wanted:
            raise ValueError("operator_action_fields")
        return self


# K10: 「用上了 / 不合适」 is held 5 seconds on the page for 「撤销」. One tapped
# just before a stop (or a natural end) still belongs to this session, so feedback is accepted
# while stopping and for a short while after the end. Other actions still need a live session.
FEEDBACK_GRACE_SECONDS = 30


def feedback_grace(live) -> bool:
    if live.get("status") == "stopping":
        return True
    ended = live.get("stopped_at")
    if not ended:
        return False
    try:
        at = datetime.fromisoformat(str(ended).replace("Z", "+00:00"))
    except ValueError:
        return False
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    return (datetime.now(UTC) - at).total_seconds() <= FEEDBACK_GRACE_SECONDS


class OperatorStore:
    LIMIT = 1000
    # 页面自动判定的「已念」不占主播手动操作的 1000 次名额，单独封顶。
    AUTO_LIMIT = 2000
    WINDOW = 50

    def __init__(self, store):
        self.store = store
        with store.connection(True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS live_operator_actions(
                owner TEXT NOT NULL, session_id TEXT NOT NULL, seq INTEGER NOT NULL,
                action_id TEXT NOT NULL, fingerprint TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY(owner,session_id,seq), UNIQUE(owner,session_id,action_id))""")
            install_schema(db)

    def append(self, owner, sid, action):
        payload = action.model_dump(exclude_none=True)
        fingerprint = hashlib.sha256(encode(payload).encode()).hexdigest()
        with self.store.connection(True) as db:
            row = db.execute(
                "SELECT fingerprint,payload FROM live_operator_actions "
                "WHERE owner=? AND session_id=? AND action_id=?",
                (owner, sid, action.action_id),
            ).fetchone()
            if row:
                if row[0] != fingerprint:
                    raise ServiceError(
                        "operator_id_conflict", "这次操作编号已用于其他内容，请刷新后再试。", 409
                    )
                return json.loads(row[1])
            row = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND id=?", (owner, sid)
            ).fetchone()
            if not row:
                raise ServiceError(
                    "live_not_found",
                    "这一场已经找不到了。请刷新页面；如果正在直播，重新点「开始陪跑」。",
                    404,
                )
            live = json.loads(row[0])
            if live["status"] not in {"connecting", "running", "reconnecting"} and not (
                action.kind == "feedback" and feedback_grace(live)
            ):
                raise ServiceError("operator_inactive", "本场接收已结束，不能再添加现场操作。", 409)
            total = db.execute(
                "SELECT COUNT(*) FROM live_operator_actions WHERE owner=? AND session_id=?",
                (owner, sid),
            ).fetchone()[0]
            auto = db.execute(
                "SELECT COUNT(*) FROM live_operator_actions WHERE owner=? AND session_id=? "
                "AND json_extract(payload,'$.origin')='auto'",
                (owner, sid),
            ).fetchone()[0]
            if action.origin == "auto":
                if auto >= self.AUTO_LIMIT:
                    raise ServiceError(
                        "operator_limit", "本场自动记录已达上限；现场接收不受影响。", 409
                    )
            elif total - auto >= self.LIMIT:
                raise ServiceError(
                    "operator_limit", "本场手动操作已达 1000 次上限；现场接收不受影响。", 409
                )
            receipt = {
                **payload,
                "seq": total + 1,
                "session_id": sid,
                "account_id": live["account_id"],
                "created_at": now(),
                "source": "operator_self_report",
            }
            if action.kind == "priority":
                row = db.execute(
                    "SELECT payload FROM live_events WHERE owner=? AND session_id=? AND seq=?",
                    (owner, sid, action.event_seq),
                ).fetchone()
                event = json.loads(row[0]) if row else None
                if not event or event.get("kind") != "chat":
                    raise ServiceError(
                        "operator_event_missing", "只能标记本场实际收到的弹幕。", 409
                    )
                receipt["event"] = {
                    key: event.get(key)
                    for key in ("id", "seq", "kind", "nickname", "text", "received_at")
                }
            elif action.kind == "feedback":
                rows = db.execute(
                    "SELECT payload FROM live_advice_rounds WHERE owner=? AND session_id=?",
                    (owner, sid),
                ).fetchall()
                advice = next(
                    (
                        card
                        for (raw,) in rows
                        for item in [json.loads(raw)]
                        for card in (
                            item.get("cards") or ([item["advice"]] if item.get("advice") else [])
                        )
                        if card.get("id") == action.advice_id
                    ),
                    None,
                )
                if not advice:
                    raise ServiceError(
                        "operator_advice_missing", "这条建议不属于当前场次，无法记录反馈。", 409
                    )
                # 带上当时的版本和味道，分得清是原卡不好还是改坏了。
                receipt["advice"] = {
                    key: advice.get(key)
                    for key in (
                        "id",
                        "kind",
                        "say",
                        "why",
                        "created_at",
                        "expires_at",
                        "revision",
                        "flavor",
                    )
                    if key in advice or key not in {"revision", "flavor"}
                }
            elif action.kind == "flavor":
                receipt["advice"] = self._flavor_card(db, owner, sid, action)
                # the tap also sets this session's flavor and the account's preference.
                write_preference(db, owner, live["account_id"], action.flavor, sid)
            elif action.kind == "tone":
                write_preference(db, owner, live["account_id"], clean(action.tone), sid)
            elif action.kind == "phase":
                segments = live.get("plan_snapshot", {}).get("segments", [])
                if action.phase_index >= len(segments):
                    raise ServiceError(
                        "operator_phase_missing", "该环节不在本场已保存流程中。", 409
                    )
                segment = segments[action.phase_index]
                receipt["phase"] = {
                    "index": action.phase_index,
                    "role": segment.get("role"),
                    "title": segment.get("title"),
                }
            db.execute(
                "INSERT INTO live_operator_actions VALUES(?,?,?,?,?,?)",
                (owner, sid, total + 1, action.action_id, fingerprint, encode(receipt)),
            )
            return receipt

    @staticmethod
    def _flavor_card(db, owner, sid, action):
        """The reply card a 「更撩／更逗」 tap names: on the reply list now, not read yet and
        under the per-card limit (FLAVOR_MAX). Messages stay neutral (no service names)."""
        from .advice_store import FLAVOR_MAX

        try:
            row = db.execute(
                "SELECT payload FROM live_advice_state WHERE owner=? AND session_id=?",
                (owner, sid),
            ).fetchone()
        except sqlite3.OperationalError:  # advice never started in this store
            row = None
        state = json.loads(row[0]) if row else {}
        card = next(
            (
                c
                for c in state.get("reply_cards") or []
                if c.get("id") == action.advice_id
                and c.get("lane") == "reply"
                and c.get("kind") != "companion"  # its cheer/steps would not follow the line
            ),
            None,
        )
        if not card:
            raise ServiceError("operator_advice_missing", "这条建议已经换掉了，改不了。", 409)
        used = db.execute(
            "SELECT 1 FROM live_operator_actions WHERE owner=? AND session_id=? "
            "AND json_extract(payload,'$.kind')='feedback' "
            "AND json_extract(payload,'$.advice_id')=? LIMIT 1",
            (owner, sid, action.advice_id),
        ).fetchone()
        if used:
            raise ServiceError("flavor_read", "这条已经念过了，不用再改。", 409)
        asked = db.execute(
            "SELECT COUNT(*) FROM live_operator_actions WHERE owner=? AND session_id=? "
            "AND json_extract(payload,'$.kind')='flavor' "
            "AND json_extract(payload,'$.advice_id')=?",
            (owner, sid, action.advice_id),
        ).fetchone()[0]
        # Only rewrites that landed count toward the limit; failed taps have a looser cap.
        if int(card.get("flavor_count") or 0) >= FLAVOR_MAX:
            raise ServiceError("flavor_limit", f"这一条已经改了 {FLAVOR_MAX} 次，等下一条吧。", 409)
        if asked >= FLAVOR_MAX * 2:
            raise ServiceError("flavor_limit", "这一条改得太多次了，等下一条吧。", 409)
        return {
            key: card.get(key)
            for key in ("id", "kind", "say", "why", "created_at", "revision", "flavor")
        }

    def revision(self, owner, sid):
        with self.store.connection() as db:
            return db.execute(
                "SELECT COUNT(*) FROM live_operator_actions WHERE owner=? AND session_id=?",
                (owner, sid),
            ).fetchone()[0]

    def context(self, owner, sid, *, char_budget=6000):
        """Newest mechanical window; preserve all source records outside model input."""
        value = self.view(owner, sid)
        # 自动「已念」不进模型输入的操作窗口（不挤掉主播自己的操作）。
        mine = [item for item in value["actions"] if item.get("origin") != "auto"]
        actions = json.loads(encode(mine[-12:]))
        for action in actions:
            for key in ("event", "advice"):
                reference = action.get(key, {})
                for field in ("say", "why", "text", "title", "nickname"):
                    text = reference.get(field)
                    if isinstance(text, str) and len(text) > 500:
                        reference[field] = text[:500]
                        reference[field + "_truncated"] = True

        def project():
            return {
                "actions": actions,
                "total_count": value["total_count"],
                "omitted_count": value["total_count"] - len(actions),
                "phase": value["phase"],
                "source": value["source"],
                "notice": (
                    "用户手工输入和使用自报，不证明平台事实或效果；省略的早期操作仍保留本场。"
                ),
            }

        while actions and len(json.dumps(project(), ensure_ascii=False)) > char_budget:
            actions.pop(0)
        result = project()
        if len(json.dumps(result, ensure_ascii=False)) > char_budget:
            result = {
                "actions": [],
                "total_count": value["total_count"],
                "omitted_count": value["total_count"],
                "source": value["source"],
            }
        return result

    def view(self, owner, sid, *, through=None):
        with self.store.connection() as db:
            query = "SELECT payload FROM live_operator_actions WHERE owner=? AND session_id=?"
            args = [owner, sid]
            if through is not None:
                query += " AND seq<=?"
                args.append(through)
            rows = db.execute(query + " ORDER BY seq", args).fetchall()
            try:
                row = db.execute(
                    "SELECT json_extract(payload,'$.flavor_initial') FROM live_sessions "
                    "WHERE owner=? AND id=?",
                    (owner, sid),
                ).fetchone()
            except sqlite3.OperationalError:  # no live_sessions table in a bare store
                row = None
            initial = row[0] if row else None
        items = [json.loads(row[0]) for row in rows]
        flavor, flavor_source = session_flavor(items, initial)
        recent = items[-self.WINDOW :]
        last_phase = next((item for item in reversed(items) if item["kind"] == "phase"), None)
        phase = last_phase["phase"] if last_phase else None
        priority = next(
            (item["event_seq"] for item in reversed(items) if item["kind"] == "priority"), None
        )
        feedback, origin = {}, {}
        for item in items:
            if item["kind"] != "feedback":
                continue
            auto = item.get("origin") == "auto"
            # An automatic 「已念」 never overrides what the streamer marked herself.
            if auto and item["advice_id"] in feedback and origin[item["advice_id"]] == "button":
                continue
            feedback[item["advice_id"]] = item["value"]
            origin[item["advice_id"]] = "auto" if auto else "button"
        density = next(
            (item["density"] for item in reversed(items) if item["kind"] == "density"), None
        )
        return {
            "actions": recent,
            "total_count": len(items),
            "omitted_count": max(0, len(items) - len(recent)),
            "phase": phase,
            # B12: when the segment was picked, so the page can keep the plan's clock
            # running from there.
            "phase_at": last_phase.get("created_at") if last_phase else None,
            "priority_event_seq": priority,
            "feedback_by_advice": feedback,
            "feedback_origin_by_advice": origin,
            "density": density,
            # 本场味道（none = 默认）；flavor_source: tap 本场点的 / carried 上一场沿用 /
            # reset 本场改回了默认。
            "flavor": flavor,
            "flavor_source": flavor_source,
            "source": "operator_self_report",
            "notice": (
                "用户手工标记与自报，不代表平台事件、已执行效果或模型判断；"
                "较早操作仍完整保存在本场记录。"
            ),
        }
