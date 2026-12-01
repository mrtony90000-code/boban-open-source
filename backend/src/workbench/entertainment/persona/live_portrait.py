"""直播画像: after a companion session, write the persona from the streamer's own live (E2).

many customers only go live and never post works. After the first companion
session we use that session's own material — the streamer's transcribed speech, the chat, the
live scene understanding already written during the session and the program's counts — to
write or complete the persona: speaking style, talents, usual topics, live routines and who is
in the room. The next start uses it directly (projections.with_live_drafts / draft_snapshot);
on the page it stays labelled AI 草稿 until the streamer confirms, which makes it formal.

One deepseek-flash call per qualifying session. Entries are origin "live_session", status
"draft"; streamer-written or confirmed entries are never replaced; earlier live-portrait drafts
are replaced by the newest session's. Quoted speech must appear verbatim in a cited transcript.
Program counts are computed here, never by the model.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from datetime import UTC, datetime
from typing import Literal

from pydantic import Field

from ..brand import brand
from .schema import QUOTE_SLOTS, Entry, Strict, strip_hedges, unknown_placeholder

log = logging.getLogger(__name__)

REVISION = "entertainment-live-portrait-v1"
ID_PREFIX = "live-"
MIN_SECONDS = 600
MIN_SPEECH_CHARS = 200
SPEECH_BUDGET = 14_000
CHAT_LIMIT = 160
WRITABLE = {
    1: ("tone", "dialect_region"),
    2: (
        "speech_do",
        "speech_dont",
        "particles",
        "catchphrase",
        "sentence_pattern",
        "dialect_words",
        "memes",
    ),
    3: ("talent", "topic", "interaction_game"),
    4: ("demographics", "comment_keywords", "questions"),
    5: (
        "reply_preference",
        "live_opening",
        "live_closing",
        "gift_thanks",
        "follow_thanks",
        "welcome",
        "retention",
        "rescue",
    ),
}
PER_SLOT = 2
PRIVATE = re.compile(r"身份证|家庭住址|手机号|电话号码|真实姓名|月收入|年收入|婚姻|住在哪|哪个小区")
PROMISE = re.compile(r"保证|包赚|稳赚|一定能|必火")


class LiveEntry(Strict):
    module: int = Field(ge=1, le=5)
    slot: str = Field(max_length=40)
    value: str = Field(min_length=1, max_length=300)
    evidence_ids: list[str] = Field(max_length=8)
    strength: Literal["solid", "hint"]
    form: Literal["observed", "quote", "drafted"] = "observed"


class LivePortraitOutput(Strict):
    one_line: str = Field(default="", max_length=140)
    entries: list[LiveEntry] = Field(max_length=40)
    unknowns: list[str] = Field(default_factory=list, max_length=8)
    evidence_ids: list[str]


INSTRUCTION = brand("""你在为一位娱乐主播整理「直播画像」。材料来自播伴刚陪跑过的一场直播：
主播本人的直播转写（speech，语音识别可能有错字）、观众弹幕样本（chat，不含昵称）、
陪跑时写下的现场理解（scene）和程序统计（counts）。结果会交给直播陪跑AI，下次开播按主播
本人的说话方式和直播间的观众替她/他想话术，并展示给主播确认。

只写这场直播里真实出现过的东西，每条都要在 evidence_ids 里引用支持它的材料 id：
- 1/tone：人设（一到两句、共100字内，不写城市、省份；
  写主播在直播里呈现的样子：定位、风格和招牌内容；
  外貌只写中性描述，不写胖瘦、丑、显老这类负面词）；
  1/dialect_region：只在转写里明显有方言时写，只写省份或方言区（如“重庆话”“山东口音”），不写具体城市、区县、街道。
- 2/speech_do：说话风格要点（语气、节奏、怎么称呼观众、怎么要礼物等，写成可执行的要点）；
  2/speech_dont：她/他明显不会用的说法（没有把握就不写）。
- 2/particles、catchphrase、sentence_pattern、dialect_words、memes：必须是转写里的原话，
  form 写 quote，value 用「」逐条括起原话（每条 2–20 字），多条用、分隔。
- 3/talent：直播里真实展示的才艺（唱歌、跳舞、乐器、游戏、聊天控场等）；
  3/topic：常聊的话题；3/interaction_game：固定互动玩法（PK、点歌、连麦、抽奖等）。
- 4/demographics：直播间里的观众构成（熟客/新人/送礼的/连麦的主播等，只写看得出来的，
  不推断性别年龄）；4/comment_keywords：弹幕里常出现的词；4/questions：观众常问的问题。
- 5/live_opening、live_closing、gift_thanks、follow_thanks、welcome、retention、rescue：
  她/他这场实际怎么开场、收尾、谢礼物、谢关注、欢迎进场、留人、冷场救场；
  能引用原话就 form 写 quote 用「」括原话，否则 form 写 observed 概括做法；
  5/reply_preference：她/他更爱接哪类弹幕。
规则：
- 不写任何观众的昵称或称呼（写“榜一大哥”“熟客”这类身份即可），原话里带观众名字的用“××”代替。
- 不写隐私（真名、住址、联系方式、收入、感情细节），不写数字结论（人数、金额由程序给），
  不承诺收益，不写低俗内容。
- 只出现一次、看不准的写 strength=hint；有两处以上材料支持写 solid。
- 每个 slot 最多 2 条，宁缺毋滥。看不出来的放进 unknowns（例如“这场没唱歌，不知道会不会唱”）。
- one_line：用一到两句（共100字内）总结这场直播里的她/他：定位、风格和招牌内容，
  不写城市、不写观众名字。
- 顶层 evidence_ids 列出你引用过的所有材料 id。只输出 JSON。""")


def _parse_time(value):
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def session_minutes(session):
    start, end = _parse_time(session.get("started_at")), _parse_time(session.get("stopped_at"))
    if not start or not end:
        return 0
    return max(0, (end - start).total_seconds() / 60)


def _even(items, limit):
    if len(items) <= limit:
        return list(items)
    step = len(items) / limit
    return [items[int(i * step)] for i in range(limit)]


def build_material(session, transcripts, events, scene, stats_row=None):
    """Bounded model input plus program counts. Pure: callers read the stores."""
    speech = [
        {"id": str(t["id"]), "text": str(t.get("text") or "").strip()[:400]}
        for t in transcripts
        if t.get("kind", "asr_final") == "asr_final"
        and t.get("is_final", True)
        and str(t.get("text") or "").strip()
        and t.get("id")
    ]
    total = sum(len(s["text"]) for s in speech)
    chosen = speech
    if total > SPEECH_BUDGET:
        average = max(1, total // max(1, len(speech)))
        chosen = _even(speech, max(10, SPEECH_BUDGET // average))
    kinds = Counter(e.get("kind") for e in events)
    chat = [
        {"id": str(e["id"]), "text": str(e.get("text") or "").strip()[:80]}
        for e in events
        if e.get("kind") == "chat" and str(e.get("text") or "").strip() and e.get("id")
    ]
    words = Counter()
    for row in chat:
        for token in re.findall(r"[一-鿿]{2,4}", row["text"]):
            words[token] += 1
    counts = {
        "minutes": round(session_minutes(session)),
        "chat_messages": kinds.get("chat", 0),
        "enter_events": kinds.get("enter", 0),
        "gift_events": kinds.get("gift", 0),
        "like_events": kinds.get("like", 0),
        "follow_events": kinds.get("social", 0),
        "fanclub_events": kinds.get("fanclub", 0),
    }
    if stats_row:
        for field in ("avg_online", "peak_online"):
            if stats_row.get(field) is not None:
                counts[field] = stats_row[field]
    scene = scene or {}
    scene_text = {
        k: scene.get(k)
        for k in ("topic", "activity", "mood", "streamer_intent", "story_so_far")
        if scene.get(k)
    }
    if scene_text.get("story_so_far"):
        scene_text["story_so_far"] = str(scene_text["story_so_far"])[:3000]
    if scene.get("summary"):
        scene_text["summary"] = [str(x)[:200] for x in scene["summary"][:8]]
    scene_id = "scene:" + session["id"]
    nicknames = sorted(
        {str(e.get("nickname") or "").replace("*", "").strip() for e in events if e.get("nickname")}
        | {
            str(t.get("viewer") or "").replace("*", "").strip()
            for t in (scene.get("threads") or [])
            if isinstance(t, dict)
        },
        key=len,
        reverse=True,
    )
    return {
        "session_id": session["id"],
        "room_title": str((session.get("room") or {}).get("title") or "")[:60] or None,
        "speech": chosen,
        "speech_chars": total,
        "chat": _even(chat, CHAT_LIMIT),
        "scene": {"id": scene_id, **scene_text} if scene_text else None,
        "counts": counts,
        # Chat words that are (part of) a viewer's name are not interests.
        "chat_words": [
            w
            for w, n in words.most_common(30)
            if n >= 3 and not any(w in name or name in w for name in nicknames if len(name) >= 2)
        ][:12],
        # Viewers are never named in the persona (masked or not): redacted in validate().
        "nicknames": [n for n in nicknames if len(n) >= 2][:3000],
    }


def qualifies(session, material, *, min_seconds=MIN_SECONDS):
    return (
        session_minutes(session) * 60 >= min_seconds
        and material["speech_chars"] >= MIN_SPEECH_CHARS
    )


CONTACT = re.compile(
    r"(?:微信|vx|VX|v信|威信|QQ|qq|扣扣|电话|手机)\s*[:：号]?\s*[A-Za-z0-9_-]{3,}|\d{5,}"
)


def scrub(value, nicknames):
    """Viewer names and contact-like strings never reach the persona or its citations."""
    return CONTACT.sub("××", redact(str(value), nicknames))


def _quote_ok(value, texts):
    fragments = re.findall(r"「([^」]*)」", value)
    if not fragments or any(not 1 <= len(f.strip()) <= 30 for f in fragments):
        return False
    joined = "\n".join(texts)
    return all(f.strip() and f.strip() in joined for f in fragments)


def redact(value, nicknames):
    for name in nicknames:
        value = value.replace(name, "××")
    return value


def _negative_look(value):
    from .synthesis import NEGATIVE_LOOK

    return bool(NEGATIVE_LOOK.search(value))


def validate(output, material, confirmed_slots):
    """Keep entries that cite real material, quote verbatim and stay inside the rules."""
    texts = {s["id"]: s["text"] for s in material["speech"]}
    texts.update({c["id"]: c["text"] for c in material["chat"]})
    scene = material.get("scene")
    if scene:
        texts[scene["id"]] = " ".join(
            str(v) if not isinstance(v, list) else " ".join(v) for v in scene.values()
        )
    kept, dropped, per_slot = [], [], Counter()
    for raw in output.get("entries", []):
        slot, module = raw["slot"], raw["module"]
        reason = None
        refs = [r for r in dict.fromkeys(raw.get("evidence_ids", [])) if r in texts]
        value = strip_hedges(raw["value"]) or ""
        form = raw.get("form", "observed")
        if slot not in WRITABLE.get(module, ()):
            reason = "slot_not_writable"
        elif (module, slot) in confirmed_slots:
            reason = "streamer_owned"
        elif not refs:
            reason = "no_evidence"
        elif not value or unknown_placeholder(value):
            reason = "empty"
        elif PRIVATE.search(value) or PROMISE.search(value):
            reason = "unsafe"
        elif form != "quote" and _negative_look(re.sub(r"「[^」]*」", "", value)):
            # D10：直播画像也只禁负面体型外貌词；「」里引用的主播原话不算。
            reason = "negative_appearance"
        elif re.search(r"\d", value) and form != "quote":
            reason = "number_claim"
        elif per_slot[(module, slot)] >= PER_SLOT:
            reason = "slot_full"
        elif slot in QUOTE_SLOTS or form == "quote" or "「" in value:
            speech_refs = [r for r in refs if r in {s["id"] for s in material["speech"]}]
            if not speech_refs or not _quote_ok(value, [texts[r] for r in speech_refs]):
                reason = "quote_not_verbatim"
            form = "quote"
        if reason:
            dropped.append({"slot": slot, "reason": reason})
            continue
        per_slot[(module, slot)] += 1
        value = scrub(value, material.get("nicknames", ()))
        strength = raw["strength"] if len(refs) >= 2 or form == "quote" else "hint"
        kept.append(
            {
                "module": module,
                "slot": slot,
                "value": value[:300],
                "evidence_ids": refs[:8],
                "strength": strength,
                "form": form,
            }
        )
    return kept, dropped


def program_entries(material):
    """Room counts as written facts (the model never writes numbers)."""
    c = material["counts"]
    parts = [f"约{c['minutes']}分钟"]
    for field, label in (
        ("avg_online", "平均在线"),
        ("peak_online", "最高在线"),
    ):
        if c.get(field) is not None:
            parts.append(f"{label}{round(c[field])}人")
    for field, label in (
        ("chat_messages", "弹幕"),
        ("enter_events", "进场"),
        ("gift_events", "礼物事件"),
        ("follow_events", "关注/分享"),
        ("fanclub_events", "粉丝团相关"),
    ):
        parts.append(f"{label}{c[field]}条")
    title = material.get("room_title")
    text = "上次陪跑这场" + ("「" + title + "」" if title else "") + "：" + "，".join(parts)
    text += brand("（播伴AI陪跑记录，程序统计；礼物数量和价值未核验）")
    rows = [
        {
            "module": 4,
            "slot": "demographics",
            "value": text[:300],
            "evidence_ids": ["livecount:" + material["session_id"]],
            "strength": "solid",
            "form": "observed",
            "program": True,
        }
    ]
    if material["chat_words"]:
        rows.append(
            {
                "module": 4,
                "slot": "comment_keywords",
                "value": "弹幕常见词：" + "、".join(material["chat_words"][:8]) + "（程序统计）",
                "evidence_ids": ["livecount:" + material["session_id"]],
                "strength": "solid",
                "form": "observed",
                "program": True,
            }
        )
    return rows


def _clean_one_line(value, material):
    """直播画像人设（最多两句）：去模糊语、打码观众名；带负面体型外貌词的整句不用（D10）。"""
    text = scrub(strip_hedges(value or ""), material.get("nicknames", ()))[:100]
    return None if not text or _negative_look(text) else text


def merge(persona, material, kept, output, *, generated_at=None):
    """New live-portrait drafts replace older ones; everything else stays as it is."""
    generated_at = generated_at or datetime.now(UTC).isoformat()
    entries = list(persona.get("entries", []))
    # Only what the streamer wrote owns a slot; confirmed AI items keep their place and the live
    # drafts sit next to them until the streamer confirms or deletes.
    owned = {
        (e["module"], e["slot"])
        for e in entries
        if e.get("origin") == "streamer"
        and e.get("status") != "rejected"
        and not e["id"].startswith(ID_PREFIX)
    }
    previous_ids = {
        e["id"]
        for e in entries
        if e["id"].startswith(ID_PREFIX) and e.get("origin") == "live_session"
    }
    # Earlier program counts are replaced by this session's. Earlier live AI items (drafts, or
    # saved automatically since) are replaced only in the slots this session wrote: a
    # short session that says little must not erase what a long one found. What the streamer
    # edited or kept stays.
    produced = {(row["module"], row["slot"]) for row in program_entries(material) + kept}
    entries = [
        e
        for e in entries
        if not (
            e["id"].startswith(ID_PREFIX)
            and e.get("origin") == "live_session"
            and (
                e["id"].endswith("-p")
                or (
                    (e.get("status") == "draft" or e.get("auto"))
                    and (e["module"], e["slot"]) in produced
                )
            )
        )
    ]
    sid = material["session_id"]
    new = []
    for index, row in enumerate(program_entries(material) + kept):
        if (row["module"], row["slot"]) in owned and not row.get("program"):
            continue
        taken = {e["id"] for e in entries} | {e["id"] for e in new}
        entry_id = f"{ID_PREFIX}{sid[:8]}-{index}" + ("-p" if row.get("program") else "")
        while entry_id in taken:  # the same session merged again (D6): never reuse an id
            entry_id += "r"
        entry = Entry(
            id=entry_id,
            module=row["module"],
            slot=row["slot"],
            value=row["value"],
            evidence_ids=row["evidence_ids"],
            strength=row["strength"],
            origin="live_session",
            status="draft",
            form=row["form"],
        ).model_dump()
        new.append(entry)
    # Confirmed live items from earlier sessions: newest first, at most PER_SLOT per slot in
    # total with the new drafts, so repeated "live → confirm" cycles never grow without bound.
    per_slot = Counter((e["module"], e["slot"]) for e in new)
    kept_old = []
    for e in reversed(entries):
        # Slots this session did not touch keep all their items.
        if (
            e["id"] in previous_ids
            and e.get("status") == "confirmed"
            and (e["module"], e["slot"]) in produced
        ):
            key = (e["module"], e["slot"])
            if per_slot[key] >= PER_SLOT:
                continue
            per_slot[key] += 1
        kept_old.append(e)
    entries = list(reversed(kept_old))
    from .store import fit_budget

    merged_entries = fit_budget(entries + new)
    new = [e for e in new if e in merged_entries]
    citations = dict(persona.get("citations") or {})
    texts = {s["id"]: s["text"] for s in material["speech"]}
    texts.update({c["id"]: c["text"] for c in material["chat"]})
    for e in new:
        for ref in e["evidence_ids"]:
            if ref.startswith("livecount:"):
                citations[ref] = {
                    "kind": "fact",
                    "label": brand("播伴AI陪跑记录"),
                    "text": e["value"] if e["module"] == 4 else "",
                }
            elif ref.startswith("scene:"):
                citations[ref] = {"kind": "live_scene", "label": "现场理解", "text": ""}
            elif ref in texts:
                citations[ref] = {
                    "kind": "live_speech"
                    if ref in {s["id"] for s in material["speech"]}
                    else "live_chat",
                    "label": "直播转写"
                    if ref in {s["id"] for s in material["speech"]}
                    else "直播弹幕",
                    "text": scrub(texts[ref], material.get("nicknames", ()))[:300],
                    "session_id": sid,
                }
    unknowns = [
        scrub(u, material.get("nicknames", ()))[:80]
        for u in map(str, output.get("unknowns", []))
        if u.strip() and not re.search(r"\d", u) and not PRIVATE.search(u)
    ][:6]
    previous = persona.get("live_portrait") or {}
    sessions = list(dict.fromkeys([*previous.get("session_ids", []), sid]))[-10:]
    meta = {
        "status": "draft",
        "generated_at": generated_at,
        "session_id": sid,
        "session_ids": sessions,
        "room_title": material.get("room_title"),
        "minutes": material["counts"]["minutes"],
        "one_line": _clean_one_line(output.get("one_line"), material),
        "entry_ids": [e["id"] for e in new],
        "unknowns": unknowns,
        "model": "deepseek-flash",
    }
    persona_unknowns = [
        u for u in persona.get("unknowns", []) if not u.startswith("主页还没有公开作品")
    ]
    return {
        **persona,
        "entries": merged_entries,
        "citations": citations,
        "live_portrait": meta,
        "unknowns": persona_unknowns,
        "evidence_ids": sorted(
            {
                ref
                for e in entries + new
                if e.get("status") != "rejected"
                for ref in e.get("evidence_ids", [])
            }
        ),
    }


async def generate(providers, owner, persona, material):
    from ..providers import ProviderError

    confirmed_slots = {
        (e["module"], e["slot"])
        for e in persona.get("entries", [])
        if e.get("origin") == "streamer"
    }
    allowed = [s["id"] for s in material["speech"]] + [c["id"] for c in material["chat"]]
    if material.get("scene"):
        allowed.append(material["scene"]["id"])
    context = {
        "room_title": material.get("room_title"),
        "counts": material["counts"],
        "speech": material["speech"],
        "chat": material["chat"],
        "scene": material.get("scene"),
        "slot_catalog": {m: list(s) for m, s in WRITABLE.items()},
        "streamer_written_slots": sorted(f"{m}/{s}" for m, s in confirmed_slots),
        "account": {
            "nickname": next(
                (
                    e["value"]
                    for e in persona.get("entries", [])
                    if e.get("id") == "account-nickname"
                ),
                None,
            )
        },
    }
    last = None
    for _ in range(2):
        try:
            output = await providers.model_json(
                owner,
                LivePortraitOutput,
                instruction=INSTRUCTION,
                context=context,
                evidence_ids=list(dict.fromkeys(allowed)),
                revision=REVISION,
                max_tokens=4000,
            )
            break
        except ProviderError as error:
            last = error
            if str(error) != "model_output_invalid":
                raise
    else:
        raise last
    kept, dropped = validate(output, material, confirmed_slots)
    return output, kept, dropped


def read_material(service, owner, sid):
    from ..advice_store import AdviceStore
    from ..live_store import LiveStore

    live = LiveStore(service.store)
    session = live.get(owner, sid)
    if not session:
        return None, None
    events, after = [], 0
    while True:
        page = live.page(owner, sid, after=after, limit=2000)
        if not page:
            break
        events.extend(
            e
            for e in page
            if e.get("kind") in {"chat", "gift", "enter", "like", "social", "fanclub"}
        )
        after = page[-1]["seq"]
        if len(page) < 2000 or len(events) > 60_000:
            break
    try:
        scene = (AdviceStore(service.store).get(owner, sid) or {}).get("scene")
    except Exception:
        scene = None
    stats = service.store.get(owner, "live-stats", session["account_id"]) or {}
    row = next((s for s in stats.get("sessions", []) if s.get("session_id") == sid), None)
    material = build_material(session, live.transcripts(owner, sid), events, scene, row)
    return session, material


async def run(service, owner, sid):
    """Background: build the live portrait for one finished session. Never raises."""
    try:
        session, material = read_material(service, owner, sid)
        if not session or not qualifies(
            session,
            material,
            min_seconds=int(service.settings.get("live_portrait_min_seconds", MIN_SECONDS)),
        ):
            return None
        key = session["account_id"]
        persona = service.store.get(owner, "persona", key)
        if not persona or persona.get("schema_version") != 3:
            return None
        if sid in ((persona.get("live_portrait") or {}).get("session_ids") or []):
            return None  # this session was already written (finish() may run twice)
        output, kept, dropped = await generate(service.providers, owner, persona, material)
        from ..viewer_notes import session_still_there

        for attempt in range(4):
            persona = service.store.get(owner, "persona", key)
            if not persona:
                return None  # the account was removed (or its portrait cleared) meanwhile
            merged = merge(persona, material, kept, output)
            merged["live_portrait"]["dropped"] = len(dropped)
            # the live portrait is in effect at once, like the homepage portrait.
            from .store import auto_accept

            merged = auto_accept(persona, merged)
            try:
                # Written only while this session (and the account) are still there: after
                # 移除这个账号 + reconnecting, an old session must not land in the new portrait.
                return service.store.put(
                    owner,
                    "persona",
                    key,
                    merged,
                    expected=persona.get("revision", 0),
                    require=lambda db: session_still_there(db, owner, key, sid),
                )
            except ValueError as error:
                if str(error) != "revision_conflict" or attempt == 3:
                    raise
    except asyncio.CancelledError:
        raise
    except Exception as error:
        log.warning("live portrait failed: %s", type(error).__name__)
        return None


def schedule(service, owner, sid, session):
    """Called when a companion session finishes. Cheap checks first; the work runs in the
    background and cannot affect stopping the session."""
    settings = service.settings
    if not settings.get("live_portrait_enabled", True) or not settings.get(
        "external_ai_enabled", False
    ):
        return None
    if session_minutes(session) * 60 < int(settings.get("live_portrait_min_seconds", MIN_SECONDS)):
        return None
    try:
        # kind carries the session so 移除这个账号 can tell this account's work is still running.
        return service.spawn(run(service, owner, sid), kind=f"live_portrait@{sid}")
    except Exception:
        return None
