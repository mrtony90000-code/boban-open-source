"""Explicit post-live generation over frozen observations; no read causes a paid call."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections import Counter
from datetime import datetime
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .brand import brand
from .owned_process import shutdown_lease
from .planning import model_plan, project_plan
from .provenance import input_provenance
from .review_store import ReviewStore
from .service import ServiceError


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class ReviewStart(StrictBody):
    request_id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")


class ReviewCancel(StrictBody):
    review_id: str = Field(min_length=1, max_length=100)


class ReviewItem(StrictBody):
    id: str = Field(min_length=1, max_length=100)
    text: str = Field(min_length=1, max_length=1200)


class ReviewApply(ReviewStart):
    review_id: str = Field(min_length=1, max_length=100)
    expected_review_version: int = Field(ge=1)
    expected_plan_revision: int = Field(ge=1)
    items: list[ReviewItem] = Field(min_length=1, max_length=3)


class ReviewProfileApply(ReviewStart):
    review_id: str = Field(min_length=1, max_length=100)
    expected_review_version: int = Field(ge=1)
    expected_profile_revision: int = Field(ge=1)
    items: list[ReviewItem] = Field(min_length=1, max_length=2)


DEFAULTS = dict(
    max_requests=6,
    max_tools=5,
    max_input_chars=60000,
    max_output_tokens=3200,
    max_audit_output_tokens=6000,
    max_total_tokens=160000,
    timeout_seconds=120,
    context_events=120,
    history_events=80,
    session_max_requests=30,
    session_max_tokens=600000,
)
log = logging.getLogger(__name__)

ENDED = {"stopped", "interrupted", "error", "expired", "failed"}
RANGES = dict(
    max_requests=(2, 12),
    max_tools=(0, 10),
    max_input_chars=(4000, 120000),
    max_output_tokens=(256, 6000),
    max_audit_output_tokens=(256, 6000),
    max_total_tokens=(1000, 1000000),
    timeout_seconds=(1, 180),
    context_events=(1, 300),
    history_events=(1, 80),
    session_max_requests=(2, 100),
    session_max_tokens=(1000, 3000000),
)


def limits_from(settings):
    result = {}
    for key, default in DEFAULTS.items():
        value = settings.get("review_" + key, default)
        lo, hi = RANGES[key]
        if type(value) not in (int, float) or not math.isfinite(value) or not lo <= value <= hi:
            raise ValueError("invalid_review_setting:" + key)
        result[key] = float(value) if key == "timeout_seconds" else int(value)
    result["max_tools"] = min(result["max_tools"], result["max_requests"] - 2)
    return result


def public_event(item, sid, max_text=1500):
    """Drop provider raw frames; cap individual evidence while disclosing text cuts."""
    keys = (
        "id",
        "seq",
        "kind",
        "text",
        "nickname",
        "received_at",
        "epoch",
        "revision",
        "is_final",
        "piece_id",
        "reason",
        "metrics",
        "start_ms",
        "end_ms",
    )
    result = {key: item[key] for key in keys if key in item}
    result["session_id"] = sid
    if isinstance(result.get("text"), str) and len(result["text"]) > max_text:
        result["text"] = result["text"][:max_text]
        result["text_truncated"] = True
    return result


def select_even(items, limit):
    if len(items) <= limit:
        return items
    if limit == 1:
        return items[-1:]
    return [items[round(i * (len(items) - 1) / (limit - 1))] for i in range(limit)]


def ranges_for(seqs):
    result = []
    for seq in sorted(set(seqs)):
        if result and seq == result[-1][1] + 1:
            result[-1][1] = seq
        else:
            result.append([seq, seq])
    return result


def public_record_overview(metrics, coverage, result):
    """Describe frozen record scope without publishing a second model narrative."""
    seconds = metrics.get("monitor_seconds")
    duration = (
        f"{seconds:.1f}".rstrip("0").rstrip(".") + " 秒"
        if type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0
        else "未记录"
    )

    def count(value):
        return f"{value} 条" if type(value) is int and value >= 0 else "未记录"

    def item_count(key):
        items = result.get(key)
        return count(len(items)) if isinstance(items, list) else "未记录"

    return (
        f"接收时长：{duration}；保存记录：{count(coverage.get('total_events'))}；"
        f"本版本已读记录：{count(coverage.get('read_event_count'))}；"
        f"未读记录：{count(coverage.get('unread_event_count'))}。"
        f"本版本包含观察：{item_count('observations')}；改进：{item_count('improvements')}。"
        "范围仅限本次接收及本版本读取的记录，不代表平台完整直播。"
    )


AUTO_PREFIX = "auto-v3-"  # ReviewPage.tsx automatic first generation


class ReviewController:
    def __init__(self, live, engine=None):
        self.live, self.service = live, live.service
        self.settings = self.service.settings
        self.store = ReviewStore(self.service.store)
        self.limits = limits_from(self.settings)
        self.engine = engine
        self.tasks = {}
        self.locks = {}
        self._stats_cache = {}
        self._compare_cache = {}
        self._extras_cache = {}

    def configured(self):
        return bool(
            self.settings.get("review_enabled", False)
            and self.settings.get("external_ai_enabled", False)
        )

    def remaining(self, owner, sid):
        versions = self.store.versions(owner, sid)
        requests = sum(len(item.get("attempts", [])) for item in versions)
        charged = sum(
            item.get("usage", {}).get("total_tokens", 0)
            + item.get(
                "unknown_reserved_tokens",
                sum(a["reserved_tokens"] for a in item.get("attempts", [])),
            )
            for item in versions
        )
        return (
            self.limits["session_max_requests"] - requests,
            self.limits["session_max_tokens"] - charged,
        )

    def require(self, owner, sid):
        return self.live.require(owner, sid)

    def listings(self, owner, key):
        """This account's sessions, then those of replaced system-pick accounts (换一个):
        those stay readable here, marked ``replaced`` (「已换掉」), read-only."""
        self.service.account(owner, key)
        with self.service.store.connection() as db:
            sessions = [
                (json.loads(row[0]), None)
                for row in db.execute(
                    "SELECT payload FROM live_sessions WHERE owner=? AND account_id=? "
                    "ORDER BY rowid DESC",
                    (owner, key),
                )
            ]
            replaced = {
                row[0]: json.loads(row[1])
                for row in db.execute(
                    "SELECT id,payload FROM documents WHERE owner=? AND kind='account' AND id!=? "
                    "AND json_valid(payload) AND json_extract(payload,'$.replaced_at') IS NOT NULL",
                    (owner, key),
                )
            }
            if replaced:
                sessions += [
                    (json.loads(row[0]), replaced[row[1]])
                    for row in db.execute(
                        "SELECT payload,account_id FROM live_sessions WHERE owner=? AND account_id "
                        "IN (SELECT value FROM json_each(?)) ORDER BY rowid DESC",
                        (owner, json.dumps(sorted(replaced))),
                    )
                ]
        items = []
        for s, gone in sessions:
            r = self.store.get(owner, s["id"])
            items.append(
                dict(
                    session_id=s["id"],
                    started_at=s.get("started_at"),
                    stopped_at=s.get("stopped_at"),
                    status=s["status"],
                    room=s.get("room"),
                    input_provenance=input_provenance(s),
                    latest_review={k: r[k] for k in ("id", "version", "status")} if r else None,
                    **(
                        {
                            "replaced": True,
                            "account_id": s.get("account_id"),
                            "account_nickname": gone.get("nickname"),
                        }
                        if gone is not None
                        else {}
                    ),
                )
            )
        return dict(items=items, available=self.configured(), limits=self.limits)

    def replaced(self, owner, account_id):
        account = self.service.store.get(owner, "account", account_id) or {}
        return bool(account.get("replaced_at"))

    def last_conclusion(self, owner, key):
        """「今晚」首页（G7）：最近一场已结束的陪跑，和它复盘的一句话结论（只读本地）。"""
        from .live import ACTIVE

        # 「停止中」也算还在进行（和前端 isLiveActive 一致），不当成上一场。
        in_progress = ACTIVE | {"stopping", "starting"}
        self.service.account(owner, key)
        with self.service.store.connection() as db:
            rows = db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND account_id=? "
                "ORDER BY rowid DESC LIMIT 20",
                (owner, key),
            ).fetchall()
        for row in rows:
            session = json.loads(row[0])
            if session.get("status") in in_progress:
                continue
            versions = self.store.versions(owner, session["id"])
            # 部分完成的复盘也有一句话结论；最新一版失败或正在重做时，沿用上一版的结论。
            headline = None
            for review in versions:
                if review.get("status") in ("succeeded", "partial"):
                    v3 = (review.get("result") or {}).get("v3") or {}
                    headline = str(v3.get("headline") or "").strip() or None
                    if headline:
                        break
            return dict(
                session_id=session["id"],
                started_at=session.get("started_at"),
                stopped_at=session.get("stopped_at"),
                review_status=versions[0].get("status") if versions else None,
                headline=headline,
            )
        return None

    def _all_events(self, owner, sid, cutoff):
        from .live_gifts import attribute, session_host_uid

        with self.service.store.connection() as db:
            host = session_host_uid(db, owner, sid)
            for row in db.execute(
                "SELECT payload FROM live_events WHERE owner=? AND session_id=? AND seq<=? "
                "ORDER BY seq",
                (owner, sid, cutoff),
            ):
                # the PK opponent's gifts (legacy rows) read as ``peer_gift``.
                yield attribute(json.loads(row[0]), host)

    def facts(self, owner, session):
        sid, cutoff = session["id"], session.get("cursor", 0)
        counts, online = Counter(), []
        events_connected = False  # 快手：本场互动通道是否真的连上过
        for item in self._all_events(owner, sid, cutoff):
            counts[item.get("kind", "unknown")] += 1
            if (
                item.get("kind") == "connection"
                and item.get("branch") == "events"
                and item.get("status") == "connected"
            ):
                events_connected = True
            sample = item.get("metrics", {}).get("online")
            if (
                sample
                and type(sample.get("value")) in (int, float)
                and math.isfinite(sample["value"])
                and sample["value"] >= 0
            ):
                online.append(
                    dict(
                        at=item["received_at"],
                        value=sample["value"],
                        approximate=bool(sample.get("approximate", True)),
                        seq=item["seq"],
                        source=sample.get("source"),
                        epoch=item.get("epoch"),
                    )
                )
        # Current resolver observation is the only retained count on some Kuaishou windows.
        if not online:
            sample = session.get("online") or {}
            if (
                type(sample.get("value")) in (int, float)
                and math.isfinite(sample["value"])
                and sample.get("observed_at")
            ):
                online.append(
                    dict(
                        at=sample["observed_at"],
                        value=sample["value"],
                        approximate=bool(sample.get("approximate", True)),
                        seq=None,
                        source=sample.get("source"),
                        epoch=session.get("epoch"),
                    )
                )
        gaps = []
        for i, sample in enumerate(online):
            delta = (
                (
                    datetime.fromisoformat(sample["at"])
                    - datetime.fromisoformat(online[i - 1]["at"])
                ).total_seconds()
                if i
                else 0
            )
            sample["break_before"] = bool(
                i and (delta > 30 or sample.get("epoch") != online[i - 1].get("epoch"))
            )
            if sample["break_before"]:
                gaps.append(dict(from_at=online[i - 1]["at"], to_at=sample["at"], seconds=delta))
        transcripts = self.live.store.transcripts(owner, sid)
        rounds = self.live.advice.store.history(owner, sid, limit=10000)
        start, end = session.get("started_at"), session.get("stopped_at")
        duration = (
            max(0, (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())
            if start and end
            else None
        )
        metrics = dict(
            monitor_seconds=duration,
            monitor_started_at=start,
            monitor_stopped_at=end,
            event_counts=dict(counts),
            online_samples=select_even(online, 1000),
            online_sample_count=len(online),
            online_chart_sampled=len(online) > 1000,
            online_gaps=gaps[:200],
            sample_average_online=sum(p["value"] for p in online) / len(online) if online else None,
            online_is_approximate=any(p["approximate"] for p in online),
            average_label="已观测在线样本算术均值（非整场时间均值）",
            final_transcript_count=sum(bool(t.get("is_final")) for t in transcripts),
            provisional_transcript_count=sum(not t.get("is_final") for t in transcripts),
            advice_round_count=len(rounds),
            advice_none_count=sum(
                r.get("decision") == "none" and r.get("completed", r.get("status") == "completed")
                for r in rounds
            ),
            advice_suggestion_count=sum(r.get("decision") == "suggest" for r in rounds),
            average_stay_seconds=None,
            gift_income=None,
            interaction_rate=None,
            unavailable_reasons=[
                "平均停留、礼物收益、精确互动率未取得创作者授权统计。",
                "建议出现和执行效果分开算；没看到采纳的动作，不能算已执行。",
            ],
        )
        limitations = [
            brand("仅覆盖播伴AI接收窗口，不代表平台完整场次。"),
            "无连续视觉理解；混音和语音识别不等同于可确认的主播本人讲话。",
            "未观测或未解析消息不等于没有发生。",
            "礼物价值、收益、平均停留及精确互动率未接入。",
        ]
        if (
            session.get("room", {}).get("platform") == "kuaishou" and not events_connected
        ) or session.get("capabilities", {}).get("interaction") == "not_connected":
            limitations.append("快手实时互动通道未接入，本场互动缺失不能解释为零互动。")
        if any(not t.get("is_final") for t in transcripts):
            limitations.append("部分转写在停止前未取得正式稿，仅作未完成线索。")
        if counts.get("unknown"):
            limitations.append(f"有 {counts['unknown']} 条未解析事件，未进入语义结论。")
        return metrics, transcripts, rounds, limitations

    def snapshot(self, owner, session):
        sid, cutoff = session["id"], session.get("cursor", 0)
        metrics, transcripts, rounds, limitations = self.facts(owner, session)
        # Equal-stride samples retain beginning/middle/end. Selection never tests semantics.
        with self.service.store.connection() as db:
            where = (
                " FROM live_events WHERE owner=? AND session_id=? AND seq<=? "
                "AND json_extract(payload,'$.kind') "
                "NOT IN ('asr_partial','asr_final','asr_incomplete')"
            )
            total = db.execute("SELECT count(*)" + where, (owner, sid, cutoff)).fetchone()[0]
            positions = set(select_even(range(total), self.limits["context_events"]))
            sampled = [
                row
                for index, row in enumerate(
                    db.execute("SELECT payload" + where + " ORDER BY seq", (owner, sid, cutoff))
                )
                if index in positions
            ]
        from .live_gifts import attribute

        host = str((session.get("room") or {}).get("account_uid") or "") or None
        events = [public_event(attribute(json.loads(row[0]), host), sid) for row in sampled]
        speech = [public_event(t, sid) for t in select_even(transcripts, 80)]
        rounds = list(reversed(rounds))
        round_total = len(rounds)
        round_refs = [
            dict(
                id=f"{sid}:round:{r['id']}",
                session_id=sid,
                kind="advice_round",
                text=json.dumps(
                    {k: r.get(k) for k in ("decision", "reason", "status", "publication_status")},
                    ensure_ascii=False,
                ),
                received_at=r.get("finished_at"),
                round_id=r["id"],
            )
            for r in select_even(rounds, 24)
        ]
        advice_state = self.live.advice.store.get(owner, sid) or {}
        advice = list(
            {
                a.get("id", f"legacy-{i}"): a
                for i, a in enumerate(
                    [
                        *(
                            card
                            for r in rounds
                            for card in (
                                r.get("cards") or ([r["advice"]] if r.get("advice") else [])
                            )
                        ),
                        *advice_state.get("advice_history", []),
                    ]
                )
            }.values()
        )
        if sum(r.get("decision") == "suggest" for r in rounds) > len(advice):
            limitations.append("部分历史建议正文未保存；当前只采用仍可读取的正文及轮次状态。")
        advice_refs = [
            dict(
                id=f"{sid}:advice:{a.get('id', i)}",
                session_id=sid,
                kind="advice",
                text=a.get("say") or a.get("text", ""),
                advice_kind=a.get("kind"),
                target=a.get("target"),
                why=a.get("why"),
                received_at=a.get("created_at"),
                evidence_ids=a.get("evidence_ids", []),
            )
            for i, a in enumerate(select_even(advice, 24))
        ]
        compact_metrics = {
            **metrics,
            "online_samples": select_even(metrics["online_samples"], 60),
            "online_gaps": metrics["online_gaps"][:30],
        }
        provenance = input_provenance(session)
        limitations.append(provenance["notice"])
        safe_session = {
            k: session.get(k)
            for k in (
                "id",
                "account_id",
                "room",
                "status",
                "started_at",
                "stopped_at",
                "stop_reason",
                "epoch",
                "capabilities",
                "profile_snapshot",
                "plan_snapshot",
            )
        }
        from .persona.projections import for_review

        safe_session["persona_card"] = for_review(safe_session.pop("profile_snapshot", None))
        safe_session["plan_snapshot"] = model_plan(safe_session.get("plan_snapshot") or {})
        safe_session["input_provenance"] = provenance
        coverage = dict(
            from_seq=1,
            to_seq=cutoff,
            retained_from_seq=1,
            total_events=sum(metrics["event_counts"].values()),
            mode="bounded_uniform_sample",
            input_provenance=provenance,
            transcript_count=len(transcripts),
            advice_round_total=round_total,
            advice_round_selected=len(round_refs),
            advice_card_total=len(advice),
            advice_card_selected=len(advice_refs),
        )
        snapshot = dict(
            session_id=sid,
            session=safe_session,
            input_provenance=provenance,
            metrics=compact_metrics,
            coverage=coverage,
            events=events,
            transcripts=speech,
            advice_rounds=round_refs,
            previous_advice=advice_refs,
            limitations=limitations,
        )

        def refresh_refs():
            snapshot["evidence_refs"] = list(
                {
                    r["id"]: r
                    for r in [
                        *snapshot["events"],
                        *snapshot["transcripts"],
                        *snapshot["advice_rounds"],
                        *snapshot["previous_advice"],
                    ]
                }.values()
            )

        refresh_refs()
        from .review_engine import model_snapshot

        minima = {"advice_rounds": 4, "previous_advice": 6, "events": 1, "transcripts": 1}
        while (
            len(json.dumps(model_snapshot(snapshot), ensure_ascii=False))
            > self.limits["max_input_chars"] * 0.4
        ):
            # Reserve room for history and its separately budgeted audit.
            # Historical system output must not crowd out the streamer's actual speech.
            key = next(
                (key for key, minimum in minima.items() if len(snapshot[key]) > minimum), None
            )
            if key is None:
                break
            count = max(minima[key], len(snapshot[key]) // 2)
            rows = snapshot[key]
            if key == "transcripts":
                final = [row for row in rows if row.get("is_final")]
                provisional = [row for row in rows if not row.get("is_final")]
                snapshot[key] = select_even(final, count) + select_even(
                    provisional, max(0, count - len(final))
                )
            else:
                snapshot[key] = select_even(rows, count)
            refresh_refs()
        selected = {e["seq"] for e in snapshot["evidence_refs"] if type(e.get("seq")) is int}
        coverage.update(
            advice_round_selected=len(snapshot["advice_rounds"]),
            advice_card_selected=len(snapshot["previous_advice"]),
            selected_event_count=len(selected),
            omitted_event_count=max(0, coverage["total_events"] - len(selected)),
            selected_ranges=ranges_for(selected),
            limitations=limitations,
            text_truncated=any(e.get("text_truncated") for e in snapshot["evidence_refs"]),
        )
        return snapshot, metrics

    # ------------------------------------------------------------ 复盘 v3

    def v3_enabled(self):
        return self.settings.get("review_engine", "v3") != "v1"

    def digest(self, owner, session):
        """Program facts of one ended session (no model call)."""
        from .live_gifts import attribute
        from .review_digest import build_digest
        from .review_gifts import session_gifts

        sid, cutoff = session["id"], session.get("cursor", 0)
        host = str((session.get("room") or {}).get("account_uid") or "") or None
        with self.service.store.connection() as db:
            events = [
                # the PK opponent's gifts (legacy rows) read as ``peer_gift``.
                attribute(json.loads(row[0]), host)
                for row in db.execute(
                    "SELECT payload FROM live_events WHERE owner=? AND session_id=? AND seq<=? "
                    "AND json_extract(payload,'$.kind')!='asr_partial' ORDER BY seq",
                    (owner, sid, cutoff),
                )
            ]
            operator = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT payload FROM live_operator_actions WHERE owner=? AND session_id=? "
                    "ORDER BY seq",
                    (owner, sid),
                )
            ]
        transcripts = self.live.store.transcripts(owner, sid)
        rounds = self.live.advice.store.history(owner, sid, limit=10000)
        state = self.live.advice.store.get(owner, sid) or {}
        gifts = session_gifts(self.service.store, owner, session, events)
        try:  # the streamer's 自己人 / 「不是场控」 marks hold in the review too
            insiders = self.live.insiders(owner, session.get("account_id"))
        except Exception:  # noqa: BLE001 - marks only refine the staff list
            insiders = None
        return build_digest(
            session,
            events,
            transcripts,
            rounds,
            state,
            operator,
            gifts,
            insiders=insiders,
            focuses=self.last_focuses(owner, session),
        )

    # ------------------------------------------------- 复盘改版

    def last_focuses(self, owner, session):
        """上一场复盘带进播前准备、开播前已经在计划里的重点（「上场带进来的重点，这场做到没有」）。

        读账号计划文档里的 review_focuses：只要开播前带入的、来自更早一场的；有几场来源时只取
        最近那一场的。主播后来删掉的就不在了。读不到返回 None（页面写「这场没有带入的重点」）。"""
        from .review_digest import parse

        start = parse(session.get("started_at"))
        if not start:
            return None
        frozen = session.get("plan_snapshot") or {}
        if isinstance(frozen.get("review_focuses"), list):
            # 带计划开播：开播时冻结的那份就是这场带进来的重点（之后再改、再删都不影响）。
            candidates = frozen["review_focuses"]
        else:
            # 没带计划开播（plan_mode none）的场次快照里没有这项：退回读计划文档，只认开播前就
            # 带入的；主播后来删掉的就不在了。
            try:
                plan = self.service.store.get(owner, "plan", session.get("account_id")) or {}
            except Exception:  # noqa: BLE001 - the check is optional
                return None
            candidates = plan.get("review_focuses") or []
        rows = []
        for focus in candidates:
            applied = parse(focus.get("applied_at"))
            source_start = parse(focus.get("source_session_started_at"))
            if (
                not str(focus.get("text") or "").strip()
                or focus.get("source_session_id") == session["id"]
                or not applied
                or applied >= start
                or (source_start and source_start >= start)
            ):
                continue
            rows.append(focus)
        if not rows:
            return None
        latest = max(rows, key=lambda f: f.get("source_session_started_at") or "")
        source = latest.get("source_session_id")
        return [
            dict(
                id=f"F{n}",
                text=str(f.get("text") or "").strip()[:200],
                title=str(f.get("title") or "").strip()[:40] or None,
                source_session_id=source,
                source_session_started_at=f.get("source_session_started_at"),
            )
            for n, f in enumerate((f for f in rows if f.get("source_session_id") == source), 1)
        ][:6]

    def previous_session(self, owner, session):
        """同一账号、在这场之前开始的最近一场已结束陪跑（不到 1 分钟的连接尝试不算）。"""
        from .review_digest import parse

        start = parse(session.get("started_at"))
        if not start:
            return None
        with self.service.store.connection() as db:
            # 只取比较要用的几个字段（场次记录里带着画像、计划快照，整条读出来很重）。
            rows = db.execute(
                "SELECT json_extract(payload,'$.id'),json_extract(payload,'$.status'),"
                "json_extract(payload,'$.started_at'),json_extract(payload,'$.stopped_at') "
                "FROM live_sessions WHERE owner=? AND account_id=? AND json_valid(payload) "
                "ORDER BY rowid DESC LIMIT 200",
                (owner, session.get("account_id")),
            ).fetchall()
        best = None
        for sid, status, started, stopped in rows:
            other = dict(id=sid, status=status, started_at=started, stopped_at=stopped)
            a, b = parse(started), parse(stopped)
            if (
                other.get("id") == session["id"]
                or other.get("status") not in ENDED
                or not a
                or not b
                or a >= start
                or (b - a).total_seconds() < 60
            ):
                continue
            if best is None or a > parse(best.get("started_at")):
                best = other
        if best is None:
            return None
        return self.live.store.get(owner, best["id"]) or None

    STATS_CACHE_MAX = 256

    def legacy_extras(self, owner, session):
        """复盘改版前存的复盘：新增的程序部分（话题段、名单、数据完整度等）现算补上，按场次缓存；
        结论、时刻和关键数照旧用存下的那一份。算不出来就不补，页面写「这场没有记录」，不报错。"""
        from .review_extras import EXTRA_KEYS

        key = (owner, session["id"], session.get("cursor", 0))
        if key not in self._extras_cache:
            try:
                fresh = self.digest(owner, session)
                self._extras_cache[key] = {k: fresh.get(k) for k in EXTRA_KEYS}
            except Exception:  # noqa: BLE001 - the saved review still opens
                log.warning("review extras unavailable", exc_info=True)
                return {}
            while len(self._extras_cache) > self.STATS_CACHE_MAX:
                self._extras_cache.pop(next(iter(self._extras_cache)))
        return self._extras_cache[key]

    def session_stats(self, owner, session):
        """一场的关键数原始数值：优先用已存复盘快照里的；旧场次没有就按程序现算一次（不调模型）并缓存。"""
        for review in self.store.versions(owner, session["id"]):
            # 快照里的 stats 是生成那一刻程序算的，和复盘成没成功无关，失败的那版也能用。
            stats = ((review.get("snapshot") or {}).get("digest") or {}).get("stats")
            if isinstance(stats, dict):
                return stats
        key = (owner, session["id"], session.get("cursor", 0))
        cache = self._stats_cache
        if key not in cache:
            if self.live.collecting(owner, session["id"]):
                return None
            try:
                cache[key] = self.digest(owner, session).get("stats")
            except Exception:  # noqa: BLE001 - comparison is optional
                log.warning("review stats unavailable", exc_info=True)
                cache[key] = None
            while len(cache) > self.STATS_CACHE_MAX:
                cache.pop(next(iter(cache)))
        return cache[key]

    COMPARE_TTL = 60.0

    def compare(self, owner, session):
        """「和上一场比」：上一场的关键数原始数值；没有上一场或算不出来时 None。
        整理中页面每 1.5 秒读一次，结果按场次缓存 1 分钟。"""
        key = (owner, session["id"])
        hit = self._compare_cache.get(key)
        if hit and time.monotonic() - hit[0] < self.COMPARE_TTL:
            return hit[1]
        value = self._compare(owner, session)
        if value is None:
            return None  # 上一场可能还在收尾：不缓存「没有」，收尾完就能比
        self._compare_cache[key] = (time.monotonic(), value)
        while len(self._compare_cache) > self.STATS_CACHE_MAX:
            self._compare_cache.pop(next(iter(self._compare_cache)))
        return value

    def _compare(self, owner, session):
        try:
            previous = self.previous_session(owner, session)
            stats = self.session_stats(owner, previous) if previous else None
        except Exception:  # noqa: BLE001 - comparison is optional
            log.warning("review compare unavailable", exc_info=True)
            return None
        if not stats:
            return None
        return dict(
            session_id=previous["id"],
            started_at=previous.get("started_at"),
            stopped_at=previous.get("stopped_at"),
            stats=stats,
        )

    @staticmethod
    def public_digest(digest, result=None):
        """Digest for the page: drop model material, keep refs that something on the page cites."""
        cited = set()
        for m in digest.get("moments", []):
            cited.update(m.get("evidence_ids", []))
        for q in digest.get("questions", []):
            cited.add(q.get("event"))
        for v in digest.get("viewers", []):
            cited.update(x["id"] for x in v.get("samples", []))
        pk = digest.get("pk") or {}
        for row in pk.get("rounds", []) + pk.get("links", []):
            cited.update(row.get("evidence_ids", []))
        v3 = (result or {}).get("v3") or {}
        for key in ("moments", "questions", "adoption", "improvements"):
            for item in v3.get(key, []):
                cited.update(item.get("evidence_ids", []))
        cited.update(v3.get("evidence_ids", []))
        refs = digest.get("refs", {})
        return {
            # Model material (story, moment material, advice candidates) stays server-side.
            **{
                k: v
                for k, v in digest.items()
                if k not in {"refs", "moments", "questions", "story"}
            },
            "moments": [
                {k: v for k, v in m.items() if k not in {"material", "opponents"}}
                for m in digest.get("moments", [])
            ],
            "questions": [
                {
                    k: q.get(k)
                    for k in (
                        "id",
                        "clock",
                        "at",
                        "who",
                        "text",
                        "event",
                        "still_open_at_end",
                        "askers",
                    )
                }
                for q in digest.get("questions", [])
            ],
            "advice": {k: v for k, v in digest.get("advice", {}).items() if k != "candidates"},
            "refs": {k: refs[k] for k in sorted(cited) if k in refs},
        }

    def v3_snapshot(self, owner, session):
        digest = self.digest(owner, session)
        from .advice_v2_runtime import persona_brief

        constraints = ((session.get("plan_snapshot") or {}).get("session_plan") or {}).get(
            "constraints"
        )
        safe_session = {
            k: session.get(k)
            for k in (
                "id",
                "account_id",
                "room",
                "status",
                "started_at",
                "stopped_at",
                "stop_reason",
                "epoch",
            )
        }
        provenance = input_provenance(session)
        safe_session["input_provenance"] = provenance
        account = self.service.store.get(owner, "account", session["account_id"]) or {}
        return dict(
            format="v3",
            session_id=session["id"],
            session=safe_session,
            input_provenance=provenance,
            metrics={},
            coverage=dict(
                from_seq=1,
                to_seq=session.get("cursor", 0),
                mode="review_v3_digest",
                input_provenance=provenance,
            ),
            digest=digest,
            persona_brief=persona_brief(session.get("profile_snapshot")),
            constraints=constraints,
            nickname=account.get("nickname") or "",
            evidence_refs=[],
        )

    def view(self, owner, sid, review_id=None):
        session = self.require(owner, sid)
        item = self.store.get(owner, sid, review_id)
        if review_id and not item:
            raise ServiceError("review_not_found", "此场次没有这个复盘版本。", 404)
        if self.v3_enabled() or (item and item["snapshot"].get("format") == "v3"):
            return self.view_v3(owner, session, item)
        if item:
            snapshot = item["snapshot"]
            metrics = item.get("metrics", snapshot["metrics"])
            coverage = item["coverage"]
            refs = snapshot["evidence_refs"]
            safe = {
                k: v
                for k, v in item.items()
                if k not in {"snapshot", "frozen_transcripts", "metrics", "request_id", "attempts"}
            }
            if isinstance(safe.get("result"), dict):
                safe["result"] = {
                    **safe["result"],
                    "summary": public_record_overview(metrics, coverage, safe["result"]),
                }
        else:
            snapshot, metrics = self.snapshot(owner, session)
            coverage, refs, safe = snapshot["coverage"], snapshot["evidence_refs"], None
        return dict(
            session={
                **snapshot["session"],
                "input_provenance": input_provenance(
                    snapshot, snapshot["session"], snapshot.get("coverage")
                ),
            },
            metrics=metrics,
            coverage=coverage,
            review=safe,
            versions=[
                {k: v[k] for k in ("id", "version", "status", "created_at")}
                for v in self.store.versions(owner, sid)
            ],
            available=self.configured(),
            limits=self.limits,
            evidence=refs[:20],
        )

    REGENERATE_LIMIT = 1  # F1: each session may be re-tidied once by hand (one model call)

    @classmethod
    def regenerations_left(cls, previous):
        """Manual 「重新整理」 left for this session. The page's automatic first generation
        (request ids ``auto-v3-…``) and failed attempts never count, so an old session can
        always get one review under the current rules plus one manual re-tidy."""
        done = sorted(
            (
                item
                for item in previous
                if item.get("status") == "succeeded" and (item.get("result") or {}).get("v3")
            ),
            key=lambda item: item.get("version") or 0,
        )
        # The first finished new-format review is free however it was asked for (an automatic
        # attempt may have failed and the streamer pressed the button); later manual ones count.
        # Reviews by the old engines never count.
        manual = [
            item
            for item in done[1:]
            if not str(item.get("request_id") or "").startswith(AUTO_PREFIX)
        ]
        return max(0, cls.REGENERATE_LIMIT - len(manual))

    def applied_items(self, owner, sid, review_id):
        """Improvements of this review already carried into the next session's plan."""
        if not review_id:
            return []
        with self.service.store.connection() as db:
            rows = db.execute(
                "SELECT payload FROM review_applications WHERE owner=? AND session_id=? "
                "AND kind='plan'",
                (owner, sid),
            ).fetchall()
        result = {}
        for (payload,) in rows:
            receipt = json.loads(payload)
            if receipt.get("review_id") != review_id:
                continue
            for item in receipt.get("items", []):
                result.setdefault(item["id"], dict(id=item["id"], applied_at=receipt["created_at"]))
        return list(result.values())

    def view_v3(self, owner, session, item):
        sid = session["id"]
        if item:
            digest = item["snapshot"].get("digest")
            if digest:
                # saved gift numbers may include the PK opponent's gifts; show the
                # current own-room ledger (stored events and the saved review are unchanged).
                from .review_digest import refresh_saved

                with self.service.store.connection() as db:
                    digest = refresh_saved(digest, db, owner, session)
                if "extras_version" not in digest:
                    digest = {**digest, **self.legacy_extras(owner, session)}
            else:
                digest = self.digest(owner, session)
            safe = {
                k: v
                for k, v in item.items()
                if k
                not in {
                    "snapshot",
                    "frozen_transcripts",
                    "metrics",
                    "request_id",
                    "attempts",
                    "trace",
                }
            }
        else:
            digest, safe = self.digest(owner, session), None
        result = (item or {}).get("result") if item else None
        if safe and safe.get("result"):
            from .review_v3 import refresh_saved

            safe["result"] = result = refresh_saved(safe["result"])
        versions = self.store.versions(owner, sid)
        return dict(
            format="v3",
            session={
                **{
                    k: session.get(k)
                    for k in (
                        "id",
                        "account_id",
                        "status",
                        "started_at",
                        "stopped_at",
                        "stop_reason",
                    )
                },
                "room": session.get("room"),
                "input_provenance": input_provenance(session),
                # 换一个换掉的账号：复盘只读。
                "account_replaced": self.replaced(owner, session.get("account_id")),
            },
            digest=self.public_digest(digest, result),
            metrics={},
            coverage={},
            review=safe,
            versions=[
                {k: v[k] for k in ("id", "version", "status", "created_at")} for v in versions
            ],
            applied=self.applied_items(owner, sid, (item or {}).get("id")),
            compare=self.compare(owner, session) if session.get("status") in ENDED else None,
            regenerate_left=self.regenerations_left(versions),
            available=self.configured(),
            limits=self.limits,
            evidence=[],
        )

    async def generate(self, owner, sid, request):
        async with self.locks.setdefault((owner, sid), asyncio.Lock()):
            session = self.require(owner, sid)
            previous = self.store.versions(owner, sid)
            same = next(
                (item for item in previous if item["request_id"] == request.request_id), None
            )
            pending = next(
                (item for item in previous if item["status"] in {"pending", "running"}), None
            )
            if same or pending:
                return self.view(owner, sid, (same or pending)["id"])
            if self.v3_enabled() and request.request_id.startswith(AUTO_PREFIX):
                # Automatic generation only fills a session that has no new-format review yet.
                ready = next(
                    (
                        item
                        for item in previous
                        if item.get("status") == "succeeded"
                        and ((item.get("result") or {}).get("v3"))
                    ),
                    None,
                )
                if ready:
                    return self.view(owner, sid, ready["id"])
            elif self.v3_enabled() and self.regenerations_left(previous) <= 0:
                raise ServiceError(
                    "review_regenerate_limit", "这场复盘已经重新整理过一次，不能再整理了。", 409
                )
            if session["status"] not in ENDED:
                raise ServiceError("review_live_active", "请先停止陪跑，再生成复盘。", 409)
            if self.live.collecting(owner, sid):
                raise ServiceError(
                    "review_cleanup_pending", "本场正在保存收尾记录，请稍后再生成。", 409
                )
            if not self.configured():
                raise ServiceError(
                    "review_disabled", "这场的文字总结暂时做不了，下面的数字和时刻照常能看。", 409
                )
            available_calls, available_tokens = self.remaining(owner, sid)
            if available_calls < 2 or available_tokens <= 0:
                raise ServiceError(
                    "review_budget_exhausted",
                    "这场复盘的整理次数用完了，下面的数字和时刻照常能看。",
                    409,
                )
            if self.v3_enabled():
                snapshot = self.v3_snapshot(owner, session)
                item, created = self.store.create(
                    owner,
                    sid,
                    session["account_id"],
                    request.request_id,
                    snapshot,
                    metrics={},
                    frozen_transcripts=[],
                )
                if created:
                    self.tasks[(owner, sid, item["id"])] = self.service.spawn(
                        self.run(owner, sid, item["id"]), kind="review"
                    )
                return self.view(owner, sid, item["id"])
            snapshot, metrics = self.snapshot(owner, session)
            item, created = self.store.create(
                owner,
                sid,
                session["account_id"],
                request.request_id,
                snapshot,
                metrics=metrics,
                frozen_transcripts=[
                    public_event(t, sid) for t in self.live.store.transcripts(owner, sid)
                ],
            )
            if created:
                self.tasks[(owner, sid, item["id"])] = self.service.spawn(
                    self.run(owner, sid, item["id"]), kind="review"
                )
            return self.view(owner, sid, item["id"])

    def history(self, owner, sid, cutoff, request, frozen_transcripts=None):
        start, end = request["from_seq"], request["to_seq"]
        if not (type(start) is int and type(end) is int and 1 <= start <= end <= cutoff):
            raise ValueError("review_history_range")
        limit = min(self.limits["history_events"], request["limit"])
        with self.service.store.connection() as db:
            total = db.execute(
                "SELECT count(*) FROM live_events WHERE owner=? "
                "AND session_id=? AND seq BETWEEN ? AND ?",
                (owner, sid, start, end),
            ).fetchone()[0]
            rows = db.execute(
                "SELECT payload FROM live_events WHERE owner=? "
                "AND session_id=? AND seq BETWEEN ? AND ? ORDER BY seq LIMIT ?",
                (owner, sid, start, end, limit),
            ).fetchall()
        items = [public_event(json.loads(row[0]), sid) for row in rows]
        transcripts = (
            frozen_transcripts
            if frozen_transcripts is not None
            else self.live.store.transcripts(owner, sid)
        )
        canonical = {t["id"]: public_event(t, sid) for t in transcripts}
        for index, item in enumerate(items):
            current = canonical.get(item["id"])
            if current:
                items[index] = {**current, "original_kind": item["kind"]}
        by_piece = {t.get("piece_id"): t for t in transcripts if t.get("is_final")}
        for item in items:
            final = by_piece.get(f"{item.get('epoch')}:{item.get('piece_id')}")
            if not item.get("is_final") and final and item.get("kind", "").startswith("asr_"):
                item["superseded_by"] = final["id"]
                item["final_status"] = "superseded_by_formal_transcript"
        return dict(
            items=items, from_seq=start, to_seq=end, total=total, truncated=total > len(rows)
        )

    def private_response(self, owner, sid, rid, response):
        from .workspace_reset import check_lease

        check_lease(self.service.store)
        self.store.record_response(owner, sid, rid, response)
        # Deliberately outside Git; original responses may contain private observations.
        root = self.service.store.root / "review-diagnostics" / rid
        if any(path.is_symlink() for path in (root, root.parent)):
            raise ValueError("review_diagnostics_symlink_forbidden")
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = root / f"response-{response['attempt']}-{uuid4().hex}.bin"
        path.touch(mode=0o600)
        path.write_bytes(response["body"])
        path.chmod(0o600)

    async def run_v3(self, owner, sid, rid, item):
        from . import advice_v2 as v2
        from .review_v3 import MAX_TOKENS, TIMEOUT_SECONDS, run_v3

        controller = self

        class Reserving:
            """Books each model request in the session ledger before it is sent."""

            def __init__(self, client):
                self.client = client
                self.reserved = 0
                self.reported = 0  # requests whose provider usage (token count) came back

            def unknown(self):
                # Requests sent without a token count keep their reservation charged.
                return max(0, self.reserved - self.reported)

            async def call(self, **kwargs):
                if not controller.store.running(owner, sid, rid):
                    raise v2.V2Error("review_cancelled")
                units = len(json.dumps(kwargs.get("material"), ensure_ascii=False)) + MAX_TOKENS
                try:
                    controller.store.reserve(
                        owner, sid, rid, {"reservation_units": units}, controller.limits
                    )
                except ValueError as error:
                    raise v2.V2Error(str(error)) from None
                self.reserved += 1
                try:
                    parsed, used, seconds = await self.client.call(**kwargs)
                except v2.V2Error as error:
                    self.reported += "total_tokens" in error.usage
                    raise
                self.reported += "total_tokens" in used
                return parsed, used, seconds

        snapshot = item["snapshot"]
        # 系统帮找的账号的复盘和自己的账号一样称「你」（旧快照里的 trial 不再读）。
        client = Reserving(v2.FlashClient(self.service.providers.transport, self.settings))
        try:
            result, usage, trace = await asyncio.wait_for(
                run_v3(
                    client,
                    snapshot["digest"],
                    persona_brief=snapshot.get("persona_brief") or "",
                    constraints=snapshot.get("constraints"),
                    nickname=snapshot.get("nickname") or "",
                ),
                timeout=TIMEOUT_SECONDS * 2 + 10,
            )
            usage = {**usage, "unknown_usage_requests": client.unknown()}
            self.store.complete(
                owner,
                sid,
                rid,
                status="succeeded" if result["status"] == "sufficient" else "partial",
                result=result,
                usage=usage,
                trace=trace,
            )
        except asyncio.CancelledError:
            self.store.cancel(owner, sid, rid)
        except v2.V2Error as error:
            self.store.complete(
                owner,
                sid,
                rid,
                status="error",
                error=error.code,
                usage={**error.usage, "unknown_usage_requests": client.unknown()},
                trace=[],
            )
        except Exception:
            self.store.complete(
                owner, sid, rid, status="error", error="review_failed", usage={}, trace=[]
            )

    async def run(self, owner, sid, rid):
        item = self.store.get(owner, sid, rid)
        if not item or not self.store.start(owner, sid, rid):
            return
        if item["snapshot"].get("format") == "v3":
            await self.run_v3(owner, sid, rid, item)
            return
        config = self.limits
        available_calls, available_tokens = self.remaining(owner, sid)
        budget = dict(
            max_calls=min(config["max_requests"], available_calls),
            max_tool_calls=config["max_tools"],
            max_input_chars=config["max_input_chars"],
            max_output_tokens=config["max_output_tokens"],
            max_audit_output_tokens=config["max_audit_output_tokens"],
            max_total_tokens=min(config["max_total_tokens"], available_tokens),
            timeout_seconds=config["timeout_seconds"],
        )
        try:
            if self.engine is None:
                from .knowledge_reader import KnowledgeReader
                from .review_engine import ReviewEngine

                self.engine = ReviewEngine(
                    self.service.providers,
                    knowledge=KnowledgeReader(
                        self.settings.get("knowledge_root"),
                        manifest_sha256=self.settings.get("knowledge_manifest_sha256"),
                    ),
                )
            result = await asyncio.wait_for(
                self.engine.run_review(
                    item["snapshot"],
                    read_history=lambda query: self.history(
                        owner,
                        sid,
                        item["snapshot"]["coverage"]["to_seq"],
                        query,
                        item.get("frozen_transcripts", item["snapshot"].get("transcripts", [])),
                    ),
                    authorize=lambda: self.store.running(owner, sid, rid),
                    budget=budget,
                    on_attempt=lambda info: self.store.reserve(owner, sid, rid, info, config),
                    on_response=lambda response: self.private_response(owner, sid, rid, response),
                ),
                timeout=config["timeout_seconds"] + 1,
            )
            payload = result.get("result")
            coverage = result.get("coverage", {})
            partial = (
                not payload
                or payload.get("status") != "sufficient"
                or not coverage.get("model_input_complete", False)
                or item["snapshot"]["coverage"].get("text_truncated", False)
            )
            self.store.complete(
                owner,
                sid,
                rid,
                status="partial" if partial else "succeeded",
                result=payload,
                usage=result.get("usage"),
                trace=result.get("trace"),
                coverage=coverage,
                error=result.get("reason") if not payload else None,
            )
        except asyncio.CancelledError:
            self.store.cancel(owner, sid, rid)
        except Exception as error:
            self.store.complete(
                owner,
                sid,
                rid,
                status="error",
                error=getattr(error, "code", "review_failed"),
                usage=getattr(error, "usage", {}),
                trace=getattr(error, "trace", []),
                coverage=getattr(error, "coverage", {}),
            )

    async def cancel(self, owner, sid, rid):
        self.require(owner, sid)
        if not self.store.cancel(owner, sid, rid):
            raise ServiceError("review_not_found", "此场次没有这个复盘版本。", 404)
        task = self.tasks.get((owner, sid, rid))
        if task and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return self.view(owner, sid, rid)

    def evidence(self, owner, sid, ids, review_id=None):
        self.require(owner, sid)
        item = self.store.get(owner, sid, review_id)
        if not item:
            raise ServiceError("review_not_found", "请先生成或选择一个复盘版本。", 404)
        if len(ids) > 20:
            raise ServiceError("review_evidence_limit", "一次最多查看20条依据。")
        snapshot = item["snapshot"]
        if snapshot.get("format") == "v3":
            refs = snapshot["digest"].get("refs", {})
            if any(eid not in refs for eid in ids):
                raise ServiceError(
                    "review_evidence_not_found",
                    "这条记录不在这一场里，请刷新复盘页再看。",
                    404,
                )
            return dict(
                items=[
                    dict(
                        id=eid,
                        kind=refs[eid].get("kind"),
                        text=refs[eid].get("text"),
                        nickname=refs[eid].get("nickname"),
                        label=refs[eid].get("label"),
                        received_at=refs[eid].get("at"),
                    )
                    for eid in ids
                ]
            )
        mapping = {e["id"]: e for e in snapshot["evidence_refs"]}
        canonical = {t["id"]: t for t in item.get("frozen_transcripts", [])}
        for eid in ids:
            if eid.startswith(sid + ":"):
                suffix = eid[len(sid) + 1 :]
                if suffix.isdigit() and 1 <= int(suffix) <= snapshot["coverage"]["to_seq"]:
                    with self.service.store.connection() as db:
                        row = db.execute(
                            "SELECT payload FROM live_events WHERE owner=? "
                            "AND session_id=? AND seq=?",
                            (owner, sid, int(suffix)),
                        ).fetchone()
                    if row:
                        original = public_event(json.loads(row[0]), sid, max_text=16000)
                        mapping[eid] = (
                            {**canonical[eid], "original_kind": original["kind"]}
                            if eid in canonical
                            else original
                        )
        if any(eid not in mapping for eid in ids):
            raise ServiceError(
                "review_evidence_not_found", "这条记录不在这一场里，请刷新复盘页再看。", 404
            )
        return dict(items=[mapping[eid] for eid in ids])

    def apply(self, owner, sid, request, kind):
        if self.replaced(owner, self.require(owner, sid).get("account_id")):
            raise ServiceError(
                "review_account_replaced",
                "这位主播已经换掉了，这场复盘只能看，不会再带进画像或播前准备。",
                409,
            )
        try:
            value, application = self.store.apply(owner, sid, request, kind=kind)
        except ValueError as error:
            code = str(error)
            if code == "review_action_already_applied":
                raise ServiceError(
                    code, "这项已应用；如需改写，请到当前播前准备或主播画像编辑并保存。", 409
                ) from None
            raise ServiceError(
                code, "版本或所选内容已变化，请刷新当前资料后重新确认。", 409
            ) from None
        if kind == "plan":
            value = project_plan(
                value, self.service.store.get(owner, "persona", application["account_id"])
            )
        return {kind: value, "application": application}

    async def shutdown(self):
        for (owner, sid, rid), task in list(self.tasks.items()):
            if not task.done():
                with shutdown_lease(self.service.store, owner) as can_write:
                    if can_write:
                        self.store.cancel(owner, sid, rid, "service_shutdown")
                task.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        self.tasks.clear()
