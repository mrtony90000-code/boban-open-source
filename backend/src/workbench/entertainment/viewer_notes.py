"""跨场观众记忆: 1–3 short notes per regular viewer, used next time.

After a companion session ends, the program picks the viewers who really talked (a real
platform viewer id, several messages with content) and one AI round per 20 viewers writes
at most three notes each — job, city, what is going on in their life, what they like, what
they talked about — every note citing that viewer's own messages, which the program checks.
The notes live in the streamer account's workspace only (documents kind ``audience-notes``,
id = account, viewers keyed by the same hash as the audience memory: no nickname, no raw
id), expire after 90 days and go with the workspace / account when it is deleted.

Identity is the platform viewer id, never the nickname: masked ids (anonymous capture gives
every viewer 111111) are never written or looked up, so two viewers sharing a nickname or a
masked 「圈***」 can never be mixed up. The next session gives the AI a viewer's notes only
when that same id shows up again, each labelled with the session it came from.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import UTC, datetime, timedelta, timezone
from functools import partial
from typing import Literal

from pydantic import Field

from .live_audience import MASKED_IDS, is_cheer, viewer_hash
from .persona.schema import Strict

log = logging.getLogger(__name__)

KIND = "audience-notes"
REVISION = "entertainment-viewer-notes-v1"
KEEP_DAYS = 90
MAX_NOTES = 3
NOTE_CHARS = 40
MAX_VIEWERS = 5000  # per account; least recently updated go first
MIN_SECONDS = 300
MIN_LINES = 3
MIN_CHARS = 15
MAX_CANDIDATES = 40
BATCH = 20
LINES_PER_VIEWER = 25
LINE_CHARS = 80
PROCESSED_KEEP = 200  # session ids remembered as already extracted
SWEEP_SECONDS = 24 * 3600
CST = timezone(timedelta(hours=8))
NOTE_KINDS = ("职业", "城市", "近况", "喜好", "话题")
REPLACE_KINDS = {"职业", "城市"}  # one each: a newer job / city replaces the older
SKIP_ROLES = {"insider", "greeter"}  # 自己人, 迎宾号; platform room admins (big fans) are kept
# (a nickname announcing 场控 / 迎宾 is skipped by name in candidates())
# Never kept as a note: contact details, money and gifts, health, love life, minors, looks.
PRIVATE = re.compile(
    r"身份证|手机|电话|微信|v信|vx|VX|QQ|抖音号|住址|门牌|小区|银行卡|\d{5,}|"
    r"工资|收入|存款|欠款|贷款|负债|零花钱|压岁钱|"
    r"刷(?:礼物|票|榜|等级|到\d|了\d|的|给)|充值|打赏|礼物|钻石|爱情票|灯牌|粉丝团|清团|\d+级|"
    r"病|抑郁|住院|手术|吃药|怀孕|结婚|离婚|离异|单身|出轨|分手|网恋|恋爱|对象|"
    r"男朋友|女朋友|男友|女友|老公|老婆|相亲|"
    r"未成年|初中|高中|小学|学生|上学|放学|作业|班主任|\d{1,2}岁|几岁|"
    r"胖了|太胖|很胖|变胖|瘦了|太瘦|丑|矮|秃|身高|体重|\d{3}\s*(?:cm|厘米)|才1\d\d"
)
# A viewer who sounds under age is not remembered at all (any of their own lines).
MINOR = re.compile(
    r"零花钱|压岁钱|未成年|初中|小学|高中|初[一二三]|高[一二三]|学生|班主任|作业|放学|"
    r"月考|期末考|期中考|开学|上课偷|家长收|我[妈爸]不让|(?<!\d)1[0-7]岁"
)
# A city note needs the viewer to place themselves; a job note needs work words.
CITY_CUE = re.compile(r"在|住|来自|老家|坐标|这边|我们这|本地|人$|\S人[，,。\s]|是\S{1,4}人")
JOB_CUE = re.compile(r"做|干|开|当|跑|上班|下班|工作|职业|店|厂|公司|单位|老板|司机|夜班|白班")
BACKED_SHARE = 0.5
_GRAM_STRIP = re.compile(r"[\W_]+")
_STOP_GRAMS = {"主播", "今天", "我们", "你们", "什么", "一个", "这个", "那个", "就是", "还是"}
# Grams made with these are wording glue, not content: 「说在某地住了几年」 is backed by 某地/几年.
# A 2-char run made only of these is wording glue (「说在」「的是」), not content; a run with one
# real character (「成都」「会计」「北京」) stays content.
_FUNCTION = set("说在了的是很也都和就要会还又着过一个吗呢吧啊呀我你他她它这那")
_STOP_GRAMS |= {"喜欢", "觉得", "说过", "以前", "之前", "上次"}
# City / job notes: what is left after the cue words must appear verbatim in the cited lines.
_NAME_SPLIT = re.compile(
    r"[\W_]+|住在|来自|老家是|老家|人在|现在|目前|从事|一名|一个|上班|工作|在做|"
    r"在|住|说|是|的|做|当|开|干|跑|了|过"
)


class ViewerNote(Strict):
    kind: Literal["职业", "城市", "近况", "喜好", "话题"]
    text: str = Field(min_length=2, max_length=60)
    evidence_ids: list[str] = Field(min_length=1, max_length=6)


class ViewerNotesItem(Strict):
    viewer: str = Field(max_length=8)
    notes: list[ViewerNote] = Field(max_length=MAX_NOTES)


class ViewerNotesOutput(Strict):
    viewers: list[ViewerNotesItem] = Field(max_length=BATCH)
    evidence_ids: list[str] = Field(max_length=200)


INSTRUCTION = """
你帮娱乐主播记住常来的观众。下面是刚结束的一场直播里几位观众自己发的弹幕，每位观众用代号（V1、V2…）表示，每行开头是弹幕编号。
请给每位观众记0到3条「下一场见面还用得上」的要点，让主播下次能自然地接一句「上次你说……」：
- kind只能是：职业（做什么工作、开什么店、下播去跑外卖这类）、城市（TA明确说自己在、住在、来自、老家是的地方）、近况（这几天到几周里一直在忙的事，比如在备考、在装修、刚换工作、下周要出远门）、喜好（喜欢的歌、歌手、游戏、吃的、爱好）、话题（和主播聊得比较多的具体话题，比如聊过学做菜）。
- text是一句大白话，30字以内，写这位观众本人的事，比如「在长沙做护士，常上夜班」「喜欢听周深的歌」「下个月要去成都旅游」。
- text只能复述原话里有的意思，不加推断、不加原话没有的细节：说「我想去海边」只能写「想去海边」，不能写成「在海边」；说「南方也降温了」只能写「说南方也降温了」，不能写成「在南方」；没说「常」「每天」就不写。
- 只记这位观众自己弹幕里说出来的事，evidence_ids填TA自己说这件事的弹幕编号（只能填TA名下的编号）。story_so_far和threads只帮你理解上下文，里面别人的事不要安到这位观众头上；拿不准是不是TA本人的事就不记。
- 不记一时的状态：刚醒、睡不着、困了、在吃饭、去点外卖、要走了、下次再来，这些下一场就过时了。
- 不记：打招呼、夸主播、刷屏、问主播的问题、玩笑和反话、主播的事、TA说别人的事（朋友、别的主播）、只有一个词看不出意思的话。
- 不记送礼和花钱：送礼、刷票、刷等级、灯牌、粉丝团、给谁刷了多少（这些程序另外记）。
- 不记隐私和敏感的事：电话、微信、住址、收入和零花钱、身体和疾病、身高体重和外貌、感情（对象、分手、网恋、婚姻）、年龄和上学的事。观众像是未成年（说零花钱、上学、作业、班主任）就这个人什么都不记。
- earlier是以前已经记过的要点：没变的不用重复写；有新的变化（比如换了工作）就写新的。
- 有符合上面条件的就记，没有就给空列表。宁可少记，不要猜，不要编。
只输出符合schema的JSON：viewers里每项是{viewer, notes}；顶层evidence_ids填你用到的所有弹幕编号。文字里需要引号时用「」。
""".strip()  # noqa: E501


def now_utc():
    return datetime.now(UTC)


def _parse(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def real_id(author_id):
    value = str(author_id or "").strip()
    return value if value and value not in MASKED_IDS and value.strip("0") else ""


def _grams(text):
    plain = _GRAM_STRIP.sub("", str(text or "")).lower()
    return {plain[i : i + 2] for i in range(len(plain) - 1)} - _STOP_GRAMS


def _content_grams(text):
    return {g for g in _grams(text) if not set(g) <= _FUNCTION}


def _names(text):
    return [f for f in _NAME_SPLIT.split(str(text or "")) if len(f) >= 2]


def _said(name, flat):
    """The name is in the lines verbatim, or pieced from verbatim parts of ≥2 characters
    (「某省某市」 from 「老家某省」 + 「某市」; never 「北京」 from 「南京」)."""
    if name in flat:
        return True
    n = len(name)
    ok = [False] * (n + 1)  # ok[i]: name[i:] can be pieced together
    ok[n] = True
    for i in range(n - 2, -1, -1):
        ok[i] = any(ok[j] and name[i:j] in flat for j in range(i + 2, n + 1) if j != n - 1)
    return ok[0]


def backed(note_text, lines, kind=None):
    """Most of the note's content wording (≥50% of its 2-char runs, at least two of them) is
    in the viewer's own cited lines. A city or job note also needs its place / job name
    verbatim in those lines and the viewer placing themselves / speaking of work."""
    if not lines:
        return False
    note = _content_grams(note_text)
    if len(note) < 2:
        return False
    own = set().union(*(_grams(t) for t in lines))
    if len(note & own) / len(note) < BACKED_SHARE:
        return False
    joined = " ".join(lines)
    if kind in {"城市", "职业"}:
        names = _names(note_text)
        flat = re.sub(r"\s", "", joined)
        if not names or not all(_said(n, flat) for n in names):
            return False
    if kind == "城市" and not CITY_CUE.search(joined):
        return False
    return not (kind == "职业" and not JOB_CUE.search(joined))


def session_label(started_at):
    """「下午那场」: the day and part of day (two sessions on one day stay apart)."""
    moment = _parse(started_at)
    if not moment:
        return "之前一场"
    local = moment.astimezone(CST)
    hour = local.hour
    part = "凌晨" if hour < 6 else "上午" if hour < 12 else "下午" if hour < 18 else "晚上"
    return f"{local:%m-%d} {part}那场"


def content_line(event):
    """A chat line worth reading for notes (not a cheer, sticker or one character)."""
    text = re.sub(r"\[[^\]]{1,8}\]", "", str(event.get("text") or "")).strip()
    if len(_GRAM_STRIP.sub("", text)) < 2 or is_cheer(text):
        return ""
    return text[:LINE_CHARS]


def candidates(events, *, limit=MAX_CANDIDATES):
    """Viewers who talked this session: real id, ≥3 content lines with ≥15 characters.

    Returns [{"author_id", "nickname", "lines": [{"id", "text"}]}], most talkative first.
    """
    from .live_staff import name_role

    rows, minors, names = {}, set(), {}
    for event in events:
        if event.get("kind") != "chat":
            continue
        aid = real_id(event.get("author_id"))
        if not aid or event.get("viewer_role") in SKIP_ROLES:
            continue
        nickname = str(event.get("nickname") or "")
        if name_role(nickname):
            continue
        if MINOR.search(str(event.get("text") or "")):
            minors.add(aid)
        if nickname:
            names.setdefault(aid, set()).add(nickname)
        text = content_line(event)
        if not text:
            continue
        row = rows.setdefault(aid, {"author_id": aid, "nickname": nickname, "lines": []})
        row["nickname"] = nickname or row["nickname"]
        if text not in (x["text"] for x in row["lines"][-5:]):  # one repeated line counts once
            row["lines"].append({"id": str(event.get("id") or ""), "text": text})
    picked = [
        r
        for r in rows.values()
        if len(r["lines"]) >= MIN_LINES
        and sum(len(x["text"]) for x in r["lines"]) >= MIN_CHARS
        and r["author_id"] not in minors
        # one id behind two or more names this session may be a placeholder shared by many
        and len(names.get(r["author_id"], ())) <= 1
    ]
    picked.sort(key=lambda r: -len(r["lines"]))
    for row in picked:
        if len(row["lines"]) > LINES_PER_VIEWER:  # keep the start and the most recent
            head = LINES_PER_VIEWER // 3
            row["lines"] = row["lines"][:head] + row["lines"][-(LINES_PER_VIEWER - head) :]
    return picked[:limit]


def nickname_owners(events):
    owners = {}
    for event in events:
        name = str(event.get("nickname") or "")
        if name:
            owners.setdefault(name, set()).add(str(event.get("author_id") or ""))
    return owners


def _active(note, at):
    moment = _parse(note.get("at"))
    return moment is not None and at - moment <= timedelta(days=KEEP_DAYS)


def prune(memory, at=None):
    """Drop notes older than 90 days and viewers left with none. Returns notes removed."""
    at = at or now_utc()
    removed = 0
    viewers = memory.setdefault("viewers", {})
    for key in list(viewers):
        notes = [n for n in viewers[key].get("notes") or [] if _active(n, at)]
        removed += len(viewers[key].get("notes") or []) - len(notes)
        if notes:
            viewers[key]["notes"] = notes
        else:
            viewers.pop(key)
    return removed


def _overlap(a, b):
    ga, gb = _grams(a), _grams(b)
    return len(ga & gb) / max(1, min(len(ga), len(gb)))


def merge_notes(old, new):
    """Newest first, one per job/city, near-duplicates dropped, at most three."""
    result = []
    for note in [*new, *old]:
        if note["kind"] in REPLACE_KINDS and any(n["kind"] == note["kind"] for n in result):
            continue
        if any(_overlap(note["text"], n["text"]) >= 0.6 for n in result):
            continue
        result.append(note)
    return result[:MAX_NOTES]


def validate(output, batch):
    """Keep notes whose every cited message is that viewer's own and whose wording is backed
    by those messages; drop private or sensitive ones. Returns {author_id: [note]}."""
    by_alias = {row["alias"]: row for row in batch}
    kept, dropped = {}, 0
    for item in output.get("viewers") or []:
        row = by_alias.get(item.get("viewer"))
        if not row:
            dropped += len(item.get("notes") or [])
            continue
        own = {x["id"]: x["text"] for x in row["lines"]}
        for note in item.get("notes") or []:
            ids = [str(i) for i in note.get("evidence_ids") or []]
            text = re.sub(r"\s+", " ", str(note.get("text") or "")).strip()[:NOTE_CHARS]
            if (
                not ids
                or any(i not in own for i in ids)
                or not backed(text, [own[i] for i in ids], note.get("kind"))
                or PRIVATE.search(text)
            ):
                dropped += 1
                continue
            notes = kept.setdefault(row["author_id"], [])
            if len(notes) < MAX_NOTES:
                notes.append({"kind": note["kind"], "text": text, "evidence_ids": ids[:3]})
    return kept, dropped


def build_batches(rows, events, scene, earlier):
    """Context for each AI round: aliased viewers, their own lines, earlier notes, and the
    session background. Threads are attached only for a nickname that is unmasked and
    belongs to exactly one viewer id this session."""
    owners = nickname_owners(events)
    threads = (scene or {}).get("threads") or []
    story = str((scene or {}).get("story_so_far") or "")[:1500]
    batches = []
    for start in range(0, len(rows), BATCH):
        batch = []
        for index, row in enumerate(rows[start : start + BATCH], 1):
            name = row["nickname"]
            unique = (
                name and "*" not in name and "＊" not in name and len(owners.get(name, ())) <= 1
            )
            batch.append(
                {
                    **row,
                    "alias": f"V{index}",
                    "threads": [
                        {k: t.get(k) for k in ("viewer_wants", "streamer_answered", "story")}
                        for t in threads
                        if unique and t.get("viewer") == name
                    ][:2],
                    "earlier": [n["text"] for n in earlier.get(row["author_id"], [])],
                }
            )
        batches.append(batch)
    return batches, story


def batch_context(batch, story):
    return {
        "story_so_far": story,
        "viewers": [
            {
                "viewer": row["alias"],
                "lines": [f"{x['id']} {x['text']}" for x in row["lines"]],
                "threads": row["threads"],
                "earlier": row["earlier"],
            }
            for row in batch
        ],
    }


async def extract(providers, owner, batches, story, *, max_calls=4):
    """One AI round per batch (one retry for an invalid answer, within ``max_calls``).

    Returns ({author_id: [note]}, stats)."""
    from .providers import ProviderError

    kept, stats = {}, {"calls": 0, "batches": len(batches), "dropped": 0, "failed": 0}
    for batch in batches:
        allowed = [x["id"] for row in batch for x in row["lines"]]
        output = None
        for _ in range(2):
            if stats["calls"] >= max_calls:
                break
            stats["calls"] += 1
            try:
                output = await providers.model_json(
                    owner,
                    ViewerNotesOutput,
                    instruction=INSTRUCTION,
                    context=batch_context(batch, story),
                    evidence_ids=allowed,
                    revision=REVISION,
                    max_tokens=2500,
                )
                break
            except ProviderError as error:
                if str(error) != "model_output_invalid":
                    break  # rate limit, network…: this batch fails, finished batches are kept
        if output is None:
            stats["failed"] += 1
            continue
        notes, dropped = await asyncio.to_thread(validate, output, batch)
        stats["dropped"] += dropped
        kept.update(notes)
    return kept, stats


# -- storage ---------------------------------------------------------------------------


def _load(db, owner, account_id):
    row = db.execute(
        "SELECT payload FROM documents WHERE owner=? AND kind=? AND id=?",
        (owner, KIND, account_id),
    ).fetchone()
    return json.loads(row[0]) if row else {"viewers": {}, "sessions": []}


def _save(db, owner, account_id, memory):
    from .store import encode, now

    memory["updated_at"] = now()
    if not memory.get("viewers"):
        db.execute(
            "DELETE FROM documents WHERE owner=? AND kind=? AND id=?", (owner, KIND, account_id)
        )
        return
    db.execute(
        "INSERT INTO documents VALUES(?,?,?,?) ON CONFLICT(owner,kind,id) "
        "DO UPDATE SET payload=excluded.payload",
        (owner, KIND, account_id, encode(memory)),
    )


def earlier_notes(store, owner, account_id, author_ids, at=None):
    """{author_id: [stored note]} for the given viewers (expired ones left out)."""
    at = at or now_utc()
    with store.connection() as db:
        memory = _load(db, owner, account_id)
    out = {}
    for aid in author_ids:
        record = memory["viewers"].get(viewer_hash(account_id, aid))
        notes = [n for n in (record or {}).get("notes") or [] if _active(n, at)]
        if notes:
            out[aid] = notes
    return out


def session_still_there(db, owner, account_id, sid):
    """Inside a write transaction: the account and this session of it still exist. False once
    「移除这个账号」 archived them (the background work may run in a live worker process, where
    the removal cannot see it, so the write itself checks)."""
    return bool(
        db.execute(
            "SELECT 1 FROM documents WHERE owner=? AND kind='account' AND id=?",
            (owner, account_id),
        ).fetchone()
        and db.execute(
            "SELECT 1 FROM live_sessions WHERE owner=? AND id=? AND account_id=?",
            (owner, sid, account_id),
        ).fetchone()
    )


def write(store, owner, account_id, sid, started_at, found, at=None, *, require_session=False):
    """Merge this session's notes into the account's memory. False when the account is gone
    (deleted while the extraction ran), the session is gone (``require_session``: archived by
    移除这个账号), or this session was already written."""
    at = at or now_utc()
    stamp = at.isoformat()
    with store.connection(True) as db:
        if not db.execute(
            "SELECT 1 FROM documents WHERE owner=? AND kind='account' AND id=?",
            (owner, account_id),
        ).fetchone():
            return False
        if require_session and not session_still_there(db, owner, account_id, sid):
            return False
        memory = _load(db, owner, account_id)
        if sid in (memory.get("sessions") or []):
            return False
        prune(memory, at)
        viewers = memory.setdefault("viewers", {})
        for aid, notes in found.items():
            if not real_id(aid):
                continue
            key = viewer_hash(account_id, aid)
            record = viewers.pop(key, None) or {}  # re-insert: most recent are evicted last
            fresh = [
                {"kind": n["kind"], "text": n["text"], "s": sid, "d": started_at, "at": stamp}
                for n in notes
            ]
            record["notes"] = merge_notes(record.get("notes") or [], fresh)
            record["u"] = stamp
            viewers[key] = record
        while len(viewers) > MAX_VIEWERS:
            viewers.pop(next(iter(viewers)))
        memory["sessions"] = ((memory.get("sessions") or []) + [sid])[-PROCESSED_KEEP:]
        _save(db, owner, account_id, memory)
    return True


def lookup(store, owner, account_id, sid, author_ids, at=None):
    """For the advice round: author id → [{"内容", "来自"}] from earlier sessions only.

    Masked ids are never looked up. Only the asked viewers' records are read (SQLite json_each,
    no whole-document parse in Python), straight from the database each time, so a reset or
    deletion is seen at once by every process. Never raises."""
    try:
        at = at or now_utc()
        keys = {}
        for aid in author_ids:
            aid = real_id(aid)
            if aid:
                keys.setdefault(viewer_hash(account_id, aid), aid)
        if not keys:
            return {}
        marks = ",".join("?" * len(keys))
        with store.connection() as db:
            rows = db.execute(
                "SELECT v.key, v.value FROM documents d, json_each(d.payload, '$.viewers') v "
                f"WHERE d.owner=? AND d.kind=? AND d.id=? AND v.key IN ({marks})",
                (owner, KIND, account_id, *keys),
            ).fetchall()
        out = {}
        for key, value in rows:
            try:  # one damaged record costs only that viewer
                record = json.loads(value) if isinstance(value, str) else {}
                notes = [
                    {"内容": str(n["text"]), "来自": session_label(n.get("d"))}
                    for n in record.get("notes") or []
                    if isinstance(n, dict) and n.get("s") != sid and _active(n, at)
                ]
            except Exception:
                continue
            if notes:
                out[keys[key]] = notes
        return out
    except Exception:
        return {}


def sweep(store, at=None):
    """Physically remove expired notes in every account (startup and once a day), and in the
    archives a 一键初始化 left behind.

    Each owner's documents are written under that owner's workspace lease (the write guard
    refuses anything else); an owner being reset or deleted right now is skipped. Archive
    mirrors have no workspace guard and are pruned without a lease."""
    from .workspace_reset import WorkspaceResetError, bind_lease, capture_lease

    at = at or now_utc()
    removed = 0
    with store.connection() as db:
        keys = db.execute("SELECT owner,id FROM documents WHERE kind=?", (KIND,)).fetchall()
    for owner, account_id in keys:
        try:
            with bind_lease(capture_lease(store, owner)), store.connection(True) as db:
                memory = _load(db, owner, account_id)
                count = prune(memory, at)
                if count or not memory.get("viewers"):
                    _save(db, owner, account_id, memory)
                removed += count
        except WorkspaceResetError:
            continue
        except Exception:
            log.warning("viewer notes sweep failed for one account", exc_info=True)
    try:  # 一键初始化归档里的要点同样 90 天到期
        from .workspace_archive import prune_archived_documents

        removed += prune_archived_documents(
            store, KIND, lambda memory: (prune(memory, at), not memory.get("viewers"))
        )
    except Exception:
        log.warning("viewer notes archive sweep failed", exc_info=True)
    return removed


async def sweep_loop(store):
    while True:
        try:
            await asyncio.to_thread(sweep, store)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("viewer notes sweep failed")
        await asyncio.sleep(SWEEP_SECONDS)


# -- the after-session job ---------------------------------------------------------------


def read_material(service, owner, sid):
    from .advice_store import AdviceStore
    from .live_store import LiveStore

    live = LiveStore(service.store)
    session = live.get(owner, sid)
    if not session:
        return None, [], None
    events, after = [], 0
    while True:
        page = live.page(owner, sid, after=after, limit=2000)
        if not page:
            break
        events.extend(e for e in page if e.get("kind") == "chat")
        after = page[-1]["seq"]
        if len(page) < 2000 or len(events) > 30_000:
            break
    try:
        scene = (AdviceStore(service.store).get(owner, sid) or {}).get("scene")
    except Exception:
        scene = None
    return session, events, scene


def session_seconds(session):
    start, end = _parse(session.get("started_at")), _parse(session.get("stopped_at"))
    return (end - start).total_seconds() if start and end else 0


async def run(service, owner, sid):
    """Background: extract and store one finished session's viewer notes. Never raises."""
    try:
        session, events, scene = await asyncio.to_thread(read_material, service, owner, sid)
        if not session:
            return None
        account_id = session.get("account_id")
        if not account_id:
            return None
        rows = candidates(events)
        if not rows:
            return {"viewers": 0, "calls": 0}
        earlier = await asyncio.to_thread(
            earlier_notes, service.store, owner, account_id, [r["author_id"] for r in rows]
        )
        batches, story = build_batches(rows, events, scene, earlier)
        found, stats = await extract(
            service.providers,
            owner,
            batches,
            story,
            max_calls=int(service.settings.get("viewer_notes_max_calls", 4)),
        )
        wrote = await asyncio.to_thread(
            partial(write, require_session=True),
            service.store,
            owner,
            account_id,
            sid,
            session.get("started_at"),
            found,
        )
        result = {"viewers": len(found), "wrote": wrote, **stats}
        log.info("viewer notes sid=%s %s", sid[:8], result)
        return result
    except asyncio.CancelledError:
        raise
    except Exception as error:
        log.warning("viewer notes failed: %s", type(error).__name__)
        return None


def schedule(service, owner, sid, session):
    """Called when a companion session finishes; the work runs in the background. Never
    raises: stopping a session must not depend on this."""
    try:
        settings = service.settings
        if not settings.get("viewer_notes_enabled", True) or not settings.get(
            "external_ai_enabled", False
        ):
            return None
        if session_seconds(session) < int(settings.get("viewer_notes_min_seconds", MIN_SECONDS)):
            return None
        # kind carries the session so 移除这个账号 can tell this account's work is still running.
        return service.spawn(run(service, owner, sid), kind=f"viewer_notes@{sid}")
    except Exception:
        return None
