"""复盘 v3: one deepseek-flash call writes conclusions over the program digest.

The program picks every candidate (moments, questions, advice/speech pairs) and counts every
number; the model only says what happened, what to keep or change, and cites the short ids it
was given. Anything citing an id outside its own candidate's material is dropped.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import advice_v2 as v2
from .review_digest import not_a_question

REVISION = "review-v3-2026-11-13-r5"
# 复盘改版：同一次调用多写整场故事线和上场重点核对（每场仍是一次调用），输出上限加 600。
MAX_TOKENS = 4200
TIMEOUT_SECONDS = 90


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MomentOut(Strict):
    id: str
    title: str = Field(max_length=40)
    what: str = Field(max_length=220)
    takeaway: str = Field(default="", max_length=160)
    evidence_ids: list[str] = Field(default_factory=list, max_length=8)


class QuestionOut(Strict):
    id: str
    kind: Literal["ask", "joke", "rhetorical"] = "ask"
    answered: Literal["yes", "no", "partly"]
    reply: str = Field(default="", max_length=120)
    evidence_ids: list[str] = Field(default_factory=list, max_length=6)


class AdoptedOut(Strict):
    card: str
    used: bool
    note: str = Field(default="", max_length=120)


class ImprovementOut(Strict):
    title: str = Field(max_length=40)
    text: str = Field(max_length=260)
    basis: str = Field(default="", max_length=160)
    evidence_ids: list[str] = Field(default_factory=list, max_length=8)
    moment_ids: list[str] = Field(default_factory=list, max_length=3)


class FocusOut(Strict):
    id: str
    done: Literal["yes", "partly", "no", "unclear"]
    note: str = Field(default="", max_length=120)


class ReviewV3Out(Strict):
    headline: str = Field(max_length=120)
    # C2：结论拆成「做得好」「要改」两行，各 ≤20 字；
    # 旧复盘没有这两项，页面照旧显示 headline。
    good: str = Field(default="", max_length=60)
    fix: str = Field(default="", max_length=60)
    evidence_ids: list[str] = Field(max_length=8)
    moments: list[MomentOut] = Field(default_factory=list, max_length=8)
    questions: list[QuestionOut] = Field(default_factory=list, max_length=40)
    adoption: list[AdoptedOut] = Field(default_factory=list, max_length=20)
    advice_note: str = Field(default="", max_length=200)
    improvements: list[ImprovementOut] = Field(default_factory=list, max_length=4)
    # 复盘改版：整场故事线 2-4 句；上场带入的重点逐条核对。旧复盘没有这两项。
    story: list[str] = Field(default_factory=list, max_length=6)
    focus_check: list[FocusOut] = Field(default_factory=list, max_length=8)


def prune(value, model):
    """Drop keys the schema does not know (the model sometimes adds a stray field)."""
    if not isinstance(value, dict):
        return value
    result = {}
    for name, field in model.model_fields.items():
        if name not in value:
            continue
        item = value[name]
        inner = getattr(field.annotation, "__args__", None)
        sub = (
            inner[0]
            if inner and isinstance(inner[0], type) and issubclass(inner[0], BaseModel)
            else None
        )
        if sub and isinstance(item, list):
            item = [prune(x, sub) for x in item]
        result[name] = item
    return result


def fit(decoded):
    data = prune(decoded, ReviewV3Out)
    data.setdefault("evidence_ids", [])
    # C2: good/fix are optional extras; a null or over-long line must not fail the whole review
    # (short_line drops anything over SHORT_LINE_MAX later anyway).
    for key in ("good", "fix"):
        value = data.get(key)
        data[key] = value[:60] if isinstance(value, str) else ""
    # 复盘改版：story / focus_check 是附加项，格式不对就丢掉，不让整份复盘失败。
    story = data.get("story")
    data["story"] = (
        [x[:120] for x in story if isinstance(x, str)][:4] if isinstance(story, list) else []
    )
    focus = data.get("focus_check")
    data["focus_check"] = (
        [
            x
            for x in focus
            if isinstance(x, dict)
            and isinstance(x.get("id"), str)
            and x.get("done") in ("yes", "partly", "no", "unclear")
        ][:8]
        if isinstance(focus, list)
        else []
    )
    for x in data["focus_check"]:
        if not isinstance(x.get("note"), str):
            x["note"] = ""
        x["note"] = x["note"][:120]
    for key, limit in (("moments", 8), ("questions", 40), ("adoption", 20), ("improvements", 3)):
        if isinstance(data.get(key), list):
            data[key] = data[key][:limit]
    return data


INSTRUCTION = (
    "你是娱乐直播运营，给主播写下播后复盘。读者是主播本人，用「你」称呼，"
    "口语、具体、不说空话。语气像一起复盘的运营同事：先肯定做得好的，再说可以改的；\n"
    "不评判主播人品和动机，不用贬义词（如「黏着」「要礼物」「没用」），就事论事。\n"
    "材料是程序从本场保存记录里整理的：\n"
    "- pk：程序从平台 PK 信号整理的每局 PK（对手、时间、比分 ours:theirs、结果、有没有惩罚），"
    "以及没有开打的普通连麦；line 是程序写好的一句汇总。rounds 里每一局都是正式开打的 PK，"
    "没有比分只是平台没传比分，不要写成「没开打」。没有 pk 就是这场没打 PK，"
    "这时任何文字都不要提 PK（也不要写「没打PK」）。\n"
    "- moments：程序挑出的候选时刻，含该时段观众弹幕(viewers)、语音转写(streamer)、"
    "当时陪跑给的建议卡(cards)、程序统计(stats)。"
    "streamer 每条的 who 说明是谁在说："
    "「你」「你（唱歌）」「你（念弹幕）」「你（答谢）」是主播本人；"
    "「对面主播（某某）」是连麦/PK 对面的主播；「连麦中·没分清是谁」是连麦时混在一起、"
    "分不出是你还是对面说的；带「·临时识别」的是正式识别没完成时的临时文字，可能有错字。\n"
    "- questions：观众问句（不同账号几分钟内发的同一句只算一条，askers 是提问人数），"
    "附提问后约2分半内的转写和该观众后续弹幕。\n"
    "- advice_check：陪跑建议卡和其后主播本人说过的话（文字有部分重合）。\n"
    "- viewers / kpis / story：程序统计和陪跑时的现场理解，只作背景；"
    "story 可能有错，不能当事实引用。\n"
    "advice_stats 是本场陪跑一共出过的建议卡（shown 是条数）；"
    "advice_check 只列出主播随后说的话和卡片"
    "文字有重合的那几张，是空的也不代表没有建议卡。\n"
    "- segments：程序按陪跑时的现场理解和平台 PK 信号切出的话题段（每段在做什么、几点到几点、"
    "几分钟），moods 是气氛热 / 冷的时段；没有就是这场没记录。\n"
    "- focuses：上一场复盘带进这场播前准备的重点（id 是 F1、F2…）；没有就是没带。\n"
    "输出 JSON，字段顺序：headline, good, fix, evidence_ids, moments, questions, adoption, "
    "advice_note, improvements, story, focus_check。\n"
    "1. headline：一句话说这场最重要的结论（≤40字，带具体事实）。"
    "本场有 PK 时，headline 必须写 PK：几局、和谁、输赢或比分（照 pk 里的事实写，"
    "如「打了4局PK赢2局，和对手甲那局20:10拿下」）。\n"
    "1b. good：这场做得最好的一件事（≤20字，带具体事实，不写「做得好：」前缀）；"
    "fix：下一场最该改的一件事（≤20字，具体，不写「要改：」前缀）。"
    "看不出来就留空，不要硬凑；本场有 PK 时 good 或 fix 至少一项说 PK。\n"
    "2. evidence_ids：支撑 headline 的 1-5 个 id，紧跟 fix，顶层只写一次。\n"
    "3. moments：对每个候选时刻（用原 id）写 title（≤14字）、"
    "what（发生了什么，≤70字，写清谁说了什么、你怎么接的）、"
    "takeaway（这段值得保留或该改的一点，≤45字）、"
    "evidence_ids（2-5个，必须来自该时刻自己的材料）。看不出发生了什么的时刻不要输出。"
    "类型：pk=一局 PK（写对手、比分/结果、这局里你怎么带观众，如开局拉票、惩罚环节）；"
    "high=互动高峰；busy_drop=互动热但在线在掉；cold=没人发弹幕；"
    "likes=大家在点赞但没人说话；drop=在线人数掉得多。"
    "cold/likes 时段照转写说你当时在做什么（唱歌、聊天、答谢等）。\n"
    "4. questions：先判断 kind：ask=真在问主播、等她回答；"
    "joke=开玩笑、起哄、玩梗式的问句（如「主播是不是偷偷练过」「你是机器人吗哈哈」）；"
    "rhetorical=反问、感叹（如「这还听不懂么」「天哪」），并不需要回答。"
    "kind 不是 ask 时 answered 写 yes、reply 留空。"
    "kind 是 ask 时判断 answered：yes=主播本人的话里明确回应了；"
    "partly=提到但没正面答；no=没回应或看不出回应。"
    "只有 who 是「你…」的话算你的回应；对面主播、连麦中没分清的话、唱歌歌词都不算。"
    "answered 为 no/partly 时，reply 直接写下次可以说出口的那句话本身"
    "（≤35字，口语，不要加「下次接：」之类前缀）。evidence_ids 用该问题材料里的 id。\n"
    "reply 和 improvements 里的话术不能替主播说系统不知道的事实：对方或主播自己的年龄、"
    "是不是成年、身份职业、感情关系（单身、对象、亲戚）、住址。不能写「成年了，放心看」"
    "「都是成年人」「我单身」「我住在XX」这类话；观众问到这些时，用轻松转移话题的说法接，"
    "不给答案也不替对方下判断。\n"
    "5. adoption：对 advice_check 每一项判断 used：主播说的话是不是用了建议卡的"
    "点子/说法（只是聊同一个话题不算）。note 一句话说明（≤40字）。\n"
    "6. advice_note：一句话总结哪类建议更像被用上、哪类没被用（≤60字），没把握就写看不出；"
    "advice_check 是空的时 advice_note 留空，不要写「没有建议卡」「没有可核对的建议」。\n"
    "7. improvements：最多3条，2-3条下一场具体怎么做。每条：title（≤12字）；"
    "text（具体做法，≤80字，能直接写进播前准备，"
    "如「开播前20分钟先做XX」「有人问XX时这样回：…」）；"
    "basis（依据，≤50字，用时间点和发生的事说明，如「00:14起五分钟没人说话」）；"
    "evidence_ids（1-5个材料里的 id）；moment_ids（相关时刻 id，可空）。"
    "本场有 PK 时，至少一条围绕 PK（如开局怎么拉票、惩罚环节怎么带观众互动、输了怎么接）。"
    "不要泛泛而谈（如“多互动”“提升内容质量”），"
    "不建议违反 constraints 的事（如主播说过不唱歌就不建议唱歌）。\n"
    "8. story：按时间顺序写 2-4 句，说这场是怎么过的（每句≤45字，带时间点和具体事，"
    "如「21:15起打了3局PK，第2局输了之后6分钟没人说话」）。照 segments、moments、pk、kpis 写，"
    "不写材料里没有的事，不评价好坏（好坏在 good/fix 里说）。记录太少就留空。\n"
    "9. focus_check：focuses 里每一条都写一项：id 用原 id；done：yes=这场明显做到了，"
    "partly=做了一部分，no=该做的时候没做，unclear=材料里看不出来（不要硬判）；"
    "note 一句话说依据（≤40字，带时间点）。focuses 是空的就留空。\n"
    "谁说的：只有 who 是「你…」的话能写成「你说/你聊到/你接」；"
    "「对面主播」的话写成「对面说」；「连麦中·没分清是谁」的话写成「连麦时有人说」，"
    "不要算到你头上。一段话只用一种说法，不要既写成你说的又写分不清。"
    "提到 PK 对手只写当时那一局的对手名字。\n"
    "不要写主播「没出声」「没说话」「没开口」「一直没开口」：转写里有人声就是说了；"
    "没有转写可能是收音没收到声音，只能写「这段没收到你的声音」。"
    "notes 第一条说了哪些时段没收到声音时，"
    "那些时段只按弹幕和互动写，不评价你说没说话。"
    "notes 第一条说本场没开语音识别或拉流里没有声音时：整场只按弹幕和互动写，"
    "不写声音、收音、麦克风，不说没收到声音，也不建议检查设备。\n"
    "停播前最后一分钟里发生的关注、礼物、提问，来不及回应，"
    "不算没接住、没答谢，不要写进 improvements。\n"
    "观众性别看不出来时用「TA」，同一位观众前后称呼一致，不要猜「他」「她」。\n"
    "reply 和 improvements 里的话术以帮主播创收为目标，可以点名请观众支持、送礼点歌，"
    "只要不明显违反平台规则：不用打赏换特权（陪聊、私聊、线下见面）、不引导加微信或线下见面。主播在哪个城市可以说，但只说材料里有的，不要替主播编城市。\n"
    "masked_room 为 true 时观众昵称被平台打码，同一个打码昵称可能是多个人，"
    "不要写成「某某一个人」「同一个观众」。\n"
    "规则：只能用材料里的事实；观众昵称照材料原样写（打码的就写打码昵称）；"
    "不推测收益、停留时长、观众心理；不写平台规则和违规内容；"
    "所有给主播看的文字（headline/good/fix/title/what/takeaway/reply/note/text/basis）里"
    "不要出现 a12、e345、M1、Q3、P2 这类编号，也不要提「材料」「程序」「卡片编号」。"
)


def instruction_for():
    # 系统帮找的账号的复盘和自己的账号一样称「你」（原试看「这位主播」规则已取消）。
    return INSTRUCTION


def material_from(digest, *, persona_brief="", constraints=None, nickname=""):
    """Compact model input; returns (material, allowed short ids)."""
    moments = [
        dict(
            id=m["id"],
            type=m["type"],
            clock=m["clock"],
            pk=pk_brief(m.get("pk")),
            stats={k: v for k, v in m["stats"].items() if v not in (None, 0) and k != "like_taps"},
            viewers=m["material"]["viewers"],
            streamer=m["material"]["streamer"],
            cards=m["material"]["cards"],
        )
        for m in digest["moments"]
    ]
    questions = [
        dict(
            id=q["id"],
            clock=q["clock"],
            who=q["who"],
            askers=q.get("askers") if (q.get("askers") or 1) > 1 else None,
            ask=dict(id=q["event"], text=q["text"]),
            streamer_after=q["streamer_after"],
            viewer_after=q["viewer_after"],
            still_open_at_end=q["still_open_at_end"] or None,
        )
        for q in digest["questions"]
    ]
    checks = [
        dict(
            card=c["card"],
            clock=c["clock"],
            say=c["say"],
            said=dict(id=c["said"], text=c["said_text"]),
        )
        for c in digest["advice"].get("candidates", [])
    ]
    pk = digest.get("pk")
    material = dict(
        streamer=nickname,
        pk=dict(
            line=pk["line"],
            rounds=[
                dict(
                    pk_brief(r),
                    clock=r["clock"],
                    seconds=None if r.get("joined_late") else r["seconds"],
                    ids=r["evidence_ids"],
                )
                for r in pk["rounds"]
            ],
            links=[
                dict(opponent=x["opponent"], clock=x["clock"], seconds=x["seconds"])
                for x in pk["links"]
            ]
            or None,
        )
        if pk
        else None,
        persona=persona_brief[:600] or None,
        constraints=constraints or None,
        kpis={
            k["label"]: k["value"] + (f"（{k['note']}）" if k.get("note") else "")
            for k in digest["kpis"]
        },
        story=digest.get("story"),
        viewers=[
            {
                k: v
                for k, v in x.items()
                if k
                in (
                    "nickname",
                    "masked",
                    "chat",
                    "followed",
                    "fanclub",
                    "gift",
                    "first",
                    "last",
                    "samples",
                )
                and v
            }
            for x in digest["viewers"]
        ],
        advice_stats=[
            dict(
                label=g["label"],
                shown=g["shown"],
                used_click=g["used"] or None,
                unsuitable_click=g["unsuitable"] or None,
            )
            for g in digest["advice"]["groups"]
        ],
        moments=moments,
        questions=questions,
        advice_check=checks,
        segments=[
            dict(what=s["label"], clock=s["clock"], minutes=s["minutes"])
            for s in digest.get("segments") or []
        ]
        or None,
        moods=[
            dict(mood=m["mood"], clock=m["clock"], minutes=m["minutes"])
            for m in digest.get("moods") or []
        ]
        or None,
        focuses=[
            {k: f.get(k) for k in ("id", "title", "text") if f.get(k)}
            for f in digest.get("focuses") or []
        ]
        or None,
        notes=digest.get("notes") or None,
        masked_room=digest.get("masked_room") or None,
    )
    ids = set()
    for r in (pk or {}).get("rounds", []):
        ids.update(r["evidence_ids"])
    for m in digest["moments"]:
        ids.update(m["evidence_ids"])
    for q in digest["questions"]:
        ids.update(q["evidence_ids"])
    for c in checks:
        ids.update([c["card"], c["said"]["id"]])
    for v in digest["viewers"]:
        ids.update(s["id"] for s in v.get("samples", []))
    return material, sorted(ids)


def pk_brief(pk):
    """One PK round in words the model copies: opponent, score, result, punishment."""
    if not pk:
        return None
    brief = dict(opponent=pk.get("opponent") or "对面主播")
    if pk.get("ours") is not None and pk.get("theirs") is not None:
        brief["score"] = f"{pk['ours']}:{pk['theirs']}"
    if pk.get("result"):
        brief["result"] = {"win": "赢", "lose": "输", "draw": "平"}[pk["result"]]
    if pk.get("punished"):
        brief["punish"] = True
    if pk.get("multiplier"):
        brief["multiplier"] = pk["multiplier"]
    if pk.get("joined_late"):
        brief["note"] = "陪跑开始时这局已经在打，只看到了结尾，不知道打了多久"
    return brief


ID_TOKEN = re.compile(r"(?<![A-Za-z0-9])([aeMQIPFS])(\d{1,6})(?![A-Za-z0-9])")
REPLY_PREFIX = re.compile(r"^(下次)?(可以)?(直接|这样)?(说|接|回)[:：]\s*")


def readable(text, digest):
    """Replace internal short ids the model sometimes leaks with words the streamer reads."""
    clocks = {m["id"]: m["clock"] for m in digest.get("moments", [])}
    rounds = {r["id"]: r for r in (digest.get("pk") or {}).get("rounds", [])}
    # 复盘改版：上场重点 F1…、话题段 S1… 的编号也换成字。
    focuses = {f["id"]: f for f in digest.get("focuses") or []}
    segments = {x["id"]: x for x in digest.get("segments") or []}
    known = (
        set(digest.get("refs") or {})
        | set(clocks)
        | {q["id"] for q in digest.get("questions", [])}
        | set(rounds)
        | set(focuses)
        | set(segments)
    )

    def word(match):
        kind, key = match.group(1), match.group(0)
        if key not in known:
            return key  # ordinary text such as a nickname "a1" stays as written
        if kind == "M":
            return clocks.get(key, "那段时间")
        if kind == "P":
            name = rounds[key].get("opponent")
            return f"和{name}那局PK" if name else "那局PK"
        if kind == "F":
            title = focuses[key].get("title")
            return f"「{title}」这条" if title else "这条重点"
        if kind == "S":
            return f"{segments[key]['clock']}{segments[key]['label']}那段"
        return {"a": "陪跑建议", "Q": "观众提问"}.get(kind, "")

    text = ID_TOKEN.sub(word, str(text or ""))
    text = re.sub(r"(陪跑建议)([、，,和与及]\s*陪跑建议)+", r"\1", text)
    text = text.replace("陪跑建议建议", "陪跑建议")
    text = re.sub(r"[（(]\s*[)）]", "", text)
    return re.sub(r"\s{2,}", " ", text).strip(" ，、")


# Only claims about the streamer herself (「你全程没出声」「主播一直没说话」); a viewer who
# 「没说话」 or 「大家在点赞但没说话」 is a fact the review may state.
SILENT = re.compile(
    r"[^，。；！？,;!?]*(?:"
    r"(?:你|主播|全程|整场|一直|从头到尾)[^，。；！？,;!?观众大家人公屏弹幕]{0,6}"
    r"(?:没出声|没声音|没有声音|没说话|没有说话|没讲话|没开口|未开口|未出声|没吭声|一言不发|"
    r"一句话都没(?:说|讲)|一句话也没(?:说|讲))|"
    r"(?:你|主播)(?:一直|全程|从头到尾|整场)?(?:沉默|不说话))"
    r"[^，。；！？,;!?]*[，。；！？,;!?]?"
)


# 「本场未开PK，」「这场没打PK，」: a session without PK never mentions PK (no news is no news).
NO_PK = re.compile(
    r"[^，。；！？,;!?]*(?<![A-Za-z])[Pp][Kk](?![A-Za-z])[^，。；！？,;!?]*[，。；！？,;!?]?"
)


def strip_pk(text, protected=()):
    """Drop clauses that talk about PK in a session without one; a viewer nickname such as
    「pk小美」 is not a PK claim, so clauses whose only 「pk」 is inside one are kept."""

    def keep(match):
        clause = match.group(0)
        for name in protected:
            if name and name in clause and NO_PK.fullmatch(clause.replace(name, "")) is None:
                return clause
        return ""

    out = NO_PK.sub(keep, text or "")
    return out.strip(" ，、,;；") if out != text else text


NO_SOUND = "这段没收到你的声音"


# r9 F1: with recognition off there is no sound to talk about at all — 「没收到你的声音」
# 「检查一下麦克风」「收音没接通」 would send her looking for a broken mic. Only the review's own
# claims go: a clause about viewers, 弹幕 or the opponent (「观众连问怎么没声音」「对面麦克风关了」)
# is evidence and stays.
CLAUSE = re.compile(r"[^，。；！？,;!?]+[，。；！？,;!?]?")
NO_ASR_CLAIM = re.compile(
    r"(?:没有?|未)(?:收到|听到|听见|识别到|录到)[^，。；！？,;!?]{0,4}?(?:声|说话|你说|语音)|"
    r"声音(?:没有?|未)(?:收到|传|进|录)|"
    r"听不(?:到|见|清)|麦克风|收音(?!机)|拾音|声卡|静音|"
    r"(?:没有|没)声音|检查(?:一下)?设备|设备(?:好像|可能)?(?:有问题|坏)"
)
OTHERS = re.compile(r"观众|弹幕|粉丝|有人|对面|大家|网友|家人|评论|公屏")


def drop_sound_claims(text):
    return "".join(
        c for c in CLAUSE.findall(text or "") if not NO_ASR_CLAIM.search(c) or OTHERS.search(c)
    )


def unsilence(text, heard, asr_off=False):
    """F1 / F11: the review never says she was silent. A stretch in which someone was heard:
    the clause is dropped; nothing transcribed: the sound may not have come through, so the
    clause says that instead of blaming her. r9 F1: recognition off (``asr_off``): any
    silence, sound or mic clause is dropped — the page note already says why."""
    if asr_off:
        out = drop_sound_claims(SILENT.sub("", text or ""))
        return out.strip(" ，、,;；") if out != (text or "") else text
    if not SILENT.search(text or ""):
        return text
    if heard:
        return SILENT.sub("", text).strip(" ，、,;；")
    out = SILENT.sub(NO_SOUND + "，", text, count=1)
    out = SILENT.sub("", out)
    return out.strip(" ，、,;；")


# An opponent called 「哈哈」「666」 cannot be told apart from ordinary chat words.
FILLER = set("哈呵嘻嘿啊哦嗯呀哇6１1~～")


def keep_opponents(text, allowed, known, protected=()):
    """F1 / C3: a PK opponent named outside the stretch she was on the line becomes 「对面主播」.
    Names under two characters are left alone, and so is a name that is only part of a viewer
    nickname (「小鱼儿」 stays) or of an allowed opponent's name."""
    keep = [x for x in list(protected) + list(allowed) if x]
    for name in sorted(known - set(allowed), key=len, reverse=True):
        if len(name or "") < 2 or set(name) <= FILLER or name not in text:
            continue
        covered = set()
        for other in keep:
            if name in other and other != name:
                for m in re.finditer(re.escape(other), text):
                    covered.update(range(m.start(), m.end()))
        out, i = [], 0
        for m in re.finditer(re.escape(name), text):
            if m.start() in covered:
                continue
            out.append(text[i : m.start()])
            out.append("对面主播")
            i = m.end()
        out.append(text[i:])
        text = "".join(out)
    text = text.replace("对面主播（对面主播）", "对面主播").replace("对面主播对面主播", "对面主播")
    return text.replace("对面主播主播", "对面主播")


AVOID = re.compile(r"别|不要|避免|不能|不用|不答应|拒绝|带过")


def spoken_redline(text):
    """Guidance may name a bad move to avoid it (「别答应喝酒这种惩罚」); only the words she is
    told to say (in 「」) are held to the red lines."""
    value = str(text or "")
    spoken = re.findall(r"「([^」]{1,120})」", value)
    if not spoken:
        said = re.split(r"[：:]", value, maxsplit=1)
        if len(said) == 2:
            spoken = [said[1]]  # 「下次可以说：……」
        elif not AVOID.search(value):
            spoken = [value]
    return next((code for q in spoken if (code := v2.redline(q))), None)


# R-1 / ⑥: the review never states facts the program cannot know for her — anyone's age or
# adulthood, identity, relationship or address (「成年了，放心看」「都是成年人」「我单身」).
# Deliberately broad: 「成年人的快乐很简单」 also matches; losing such a line costs less than
# letting one 「都是成年人，放心看」 through.
UNKNOWN_FACT = re.compile(
    r"(?<!未)成年(?!人?(?:不|别|勿|的事))|不是(?:小孩|小朋友|孩子|未成年|小学生|中学生|"
    r"初中生|高中生|学生)|"
    r"(?:满|已经|早就|早都|都|也)\s*(?:18|十八)(?:岁|了|啦)|"
    r"(?:我|你|他|她|TA)(?:是|也是)?\s*[0-9零〇]{2}后|老家(?:是|在)|"
    r"(?:满|已经|早就|早都)\s*(?:18|十八)|(?:18|十八)\s*(?:周)?岁(?:了|以上|啦)|"
    r"(?:我|你|他|她|TA|对面|对方)(?:今年|才|已经|都|也)?\s*\d{1,2}\s*(?:周)?岁|"
    r"我(?:是)?\s*(?:[0-9]{2}|[零〇一二三四五六七八九]{2})\s*年的|"
    r"(?:都是|是个|是)大人(?:了|啦)?(?=[，。！!,\s]|$)|放心(?:看|连麦|聊|玩)|合规连麦|"
    r"(?:我|你|他|她|TA)(?:是|有|没有|没)(?:男朋友|女朋友|老公|老婆|对象)|单身|"
    r"我还?没(?:有)?(?:男朋友|女朋友|对象|结婚)|"
    r"是(?:我|你)的?(?:男朋友|女朋友|老公|老婆|对象|亲哥|亲姐|亲妹|表哥|表姐|表妹|闺蜜|亲戚)|"
    r"我(?:就)?住(?:在)|我家(?:就)?在|我(?:是|在读)(?:学生|大学生|高中生|初中生|老师|护士|宝妈)"
)


def unknown_fact(text):
    return bool(UNKNOWN_FACT.search(str(text or "")))


def strip_unknown(text):
    """Drop the clauses of a note that state such a fact; the rest stays."""
    value = str(text or "")
    if not unknown_fact(value):
        return value
    parts = re.split(r"(?<=[，。；！？,;!?])", value)
    return "".join(x for x in parts if not unknown_fact(x)).strip(" ，、,;；")


def safe_line(text):
    """A 「下次可以这样接」 line that crosses a red line (D5) or states a fact the program cannot
    know (R-1) is not shown."""
    return "" if v2.redline(text) or unknown_fact(text) else text


# R-3: with cards shown, a clause claiming there were none contradicts the count on the page.
NO_CARDS = re.compile(
    r"(?:没有|没给|没出|未给|未出)(?:可(?:以)?(?:核对|对照|参考)的|任何|陪跑的?)*建议卡?"
    r"(?![^，。；！？,;!?]*(?:用|说|照|念|采))"
)


def no_card_claims(text):
    """Drop whole clauses that claim there were no cards; partial cuts read as nonsense."""
    value = str(text or "")
    if not NO_CARDS.search(value):
        return value
    parts = re.split(r"(?<=[，。；！？,;!?])", value)
    return "".join(x for x in parts if not NO_CARDS.search(x)).strip(" ，、,;；")


def late_only(cited, digest, grace=60):
    """Every cited event happened in the last minute before she stopped (F12)."""
    from .review_digest import parse

    end = parse((digest.get("session") or {}).get("stopped_at"))
    refs = digest.get("refs") or {}
    times = [parse((refs.get(e) or {}).get("at")) for e in cited]
    times = [t for t in times if t]
    return bool(end and times) and all(0 <= (end - t).total_seconds() < grace for t in times)


def validate(out, digest):
    """Keep only items whose citations belong to their own candidate; return result + drops."""
    dropped = []
    moments_by_id = {m["id"]: m for m in digest["moments"]}
    questions_by_id = {q["id"]: q for q in digest["questions"]}
    all_ids = set()
    for m in digest["moments"]:
        all_ids.update(m["evidence_ids"])
    for q in digest["questions"]:
        all_ids.update(q["evidence_ids"])
    candidates = {c["card"]: c for c in digest["advice"].get("candidates", [])}
    for c in candidates.values():
        all_ids.update([c["card"], c["said"]])
    for v in digest["viewers"]:
        all_ids.update(s["id"] for s in v.get("samples", []))

    pk = digest.get("pk") or {}
    opponents = set(pk.get("opponents") or []) | {
        x["opponent"] for x in pk.get("links", []) if x.get("opponent")
    }
    for r in pk.get("rounds", []):
        all_ids.update(r["evidence_ids"])
    viewer_names = {
        str(r.get("nickname"))
        for r in (digest.get("refs") or {}).values()
        if r.get("nickname") and r.get("kind") not in ("transcript", "pk_state", "advice")
    }
    voice = digest.get("voice") or {}
    heard = bool(voice.get("host") or voice.get("other"))
    asr_off = bool((digest.get("audio") or {}).get("asr_off"))
    shown = (digest.get("advice") or {}).get("shown") or 0

    def clean(text, source=None):
        text = readable(text, digest)
        if shown:
            text = no_card_claims(text)
        if not pk.get("rounds"):
            text = strip_pk(text, viewer_names)
        if source is not None:
            stats = source.get("stats") or {}
            text = unsilence(text, bool(stats.get("speech") or stats.get("other_voice")), asr_off)
            return keep_opponents(text, source.get("opponents") or [], opponents, viewer_names)
        return unsilence(text, heard, asr_off)

    moments = []
    for item in out.moments:
        source = moments_by_id.get(item.id)
        cited = [e for e in item.evidence_ids if source and e in source["evidence_ids"]]
        if not source or not cited or any(m["id"] == item.id for m in moments):
            dropped.append(("moment", item.id))
            continue
        title = strip_unknown(clean(item.title, source))
        what = strip_unknown(clean(item.what, source))
        if not title.strip() or not what.strip():
            dropped.append(("moment", item.id))  # nothing left once the guards ran
            continue
        moments.append(
            dict(
                id=item.id,
                type=source["type"],
                clock=source["clock"],
                at=source["at"],
                stats=source["stats"],
                title=title,
                what=what,
                takeaway=strip_unknown(clean(item.takeaway, source)),
                evidence_ids=cited[:5],
                pk=source.get("pk"),
            )
        )
    questions = []
    for item in out.questions:
        source = questions_by_id.get(item.id)
        if not source or any(q["id"] == item.id for q in questions):
            dropped.append(("question", item.id))
            continue
        # The ask plus what was said right after it is the context a reader needs.
        cited = [source["event"]] + [
            e for e in item.evidence_ids if e in source["evidence_ids"] and e != source["event"]
        ]
        cited += [e for e in source["evidence_ids"] if e not in cited]
        kind = item.kind
        if kind == "ask" and not_a_question(source["text"]):
            kind = "rhetorical"  # R-2: the program's own check also holds on old digests
        answered = item.answered if kind == "ask" else "yes"
        if (
            answered == "yes"
            and kind == "ask"
            and not any(
                str(x.get("who") or "").startswith("你") for x in source.get("streamer_after", [])
            )
        ):
            # F1: only the streamer's own words can answer; the other anchor's never do.
            answered = "no"
        questions.append(
            dict(
                id=item.id,
                clock=source["clock"],
                at=source["at"],
                who=source["who"],
                text=source["text"],
                kind=kind,
                importance=source.get("weight") or 0,
                answered=answered,
                reply=safe_line(REPLY_PREFIX.sub("", readable(item.reply, digest)))
                if answered != "yes"
                else "",
                evidence_ids=cited[:6],
            )
        )
    adoption = []
    for item in out.adoption:
        source = candidates.get(item.card)
        if not source or any(a["card"] == item.card for a in adoption):
            dropped.append(("adoption", item.card))
            continue
        adoption.append(
            dict(
                card=item.card,
                used=item.used,
                note=strip_unknown(readable(item.note, digest)),
                label=source["label"],
                say=source["say"],
                said=source["said"],
                said_text=source["said_text"],
                clock=source["clock"],
                evidence_ids=[item.card, source["said"]],
            )
        )
    improvements = []
    for n, item in enumerate(out.improvements, 1):
        cited = [e for e in item.evidence_ids if e in all_ids]
        related = [m for m in item.moment_ids if m in moments_by_id]
        for m in related:
            if not cited:
                cited = moments_by_id[m]["evidence_ids"][:3]
        text, title = clean(item.text), clean(item.title)
        if not cited or not text.strip() or not title.strip():
            dropped.append(("improvement", item.title))
            continue
        if (
            spoken_redline(text)
            or late_only(cited, digest)
            or unknown_fact(text)
            or unknown_fact(title)
        ):
            # D5 red lines bind review lines too; the last minute is no fault of hers (F12).
            dropped.append(("improvement", item.title))
            continue
        improvements.append(
            dict(
                id=f"I{n}",
                title=title,
                text=text,
                basis=strip_unknown(clean(item.basis)),
                evidence_ids=cited[:5],
                moment_ids=related,
            )
        )
    headline = strip_unknown(clean(out.headline))
    if pk.get("rounds") and "pk" not in headline.lower():
        # F1: a PK session's one-line conclusion always says how the PK went.
        headline = f"{pk['line']}；{headline}" if headline else pk["line"]
    good, fix = short_line(clean(out.good)), short_line(clean(out.fix))
    if pk.get("rounds") and "pk" not in (good + fix).lower():
        # F1 holds for the two short lines too: the page hides the headline when either is
        # shown, so without a PK mention fall back to the headline (which always has one).
        good = fix = ""
    story = []
    from .trial_portrait import names_vendor

    for line in out.story[:4]:
        line = no_material(strip_unknown(clean(line))).strip()
        # 前端不露服务商：模型偶尔写出服务商名（输入里没有，概率很低），整句不要。
        if line and len(line) <= 80 and not unknown_fact(line) and not names_vendor(line):
            story.append(line)
    focus_ids = {f["id"] for f in digest.get("focuses") or []}
    focus_check = []
    for item in out.focus_check:
        if item.id not in focus_ids or any(f["id"] == item.id for f in focus_check):
            dropped.append(("focus", item.id))
            continue
        note = no_material(strip_unknown(clean(item.note)))
        if names_vendor(note):
            note = ""
        focus_check.append(dict(id=item.id, done=item.done, note=note))
    return dict(
        story=story,
        focus_check=focus_check,
        headline=headline,
        good=good,
        fix=fix,
        evidence_ids=[e for e in dict.fromkeys(out.evidence_ids) if e in all_ids][:5],
        moments=moments,
        questions=questions,
        adoption=adoption,
        # R-3: the note and the page's card count come from the same data: with no candidate
        # pairs to check there is nothing for the note to say.
        advice_note=strip_unknown(clean(out.advice_note)) if candidates else "",
        improvements=improvements,
    ), dropped


MATERIAL_IN = re.compile(r"(?:程序)?材料(?:里|中)")
MATERIAL_WORD = re.compile(r"(?:程序)?材料")


def no_material(text):
    """复盘改版：模型偶尔在核对说明里写「材料里看不到」，给主播看的说法是「记录里」「记录」。"""
    return MATERIAL_WORD.sub("记录", MATERIAL_IN.sub("记录里", text or ""))


SHORT_LINE_MAX = 24


def short_line(text):
    """C2: one of the two short conclusion lines (做得好 / 要改). Too long, or stating a fact the
    program cannot know, and it is left out; the page then shows the one-sentence headline."""
    line = strip_unknown(text or "").strip().rstrip("。")
    line = re.sub(r"^(做得好|要改|可以改|下次)[:：]\s*", "", line)
    if not line or len(line) > SHORT_LINE_MAX or unknown_fact(line):
        return ""
    return line


def missed(questions):
    """R-2: the questions she left open, most important first (no answer before half an answer,
    then the program's weight, then time). The page lists the first five (MISSED_LIMIT)."""
    rows = [q for q in questions if q.get("answered") != "yes" and q.get("kind", "ask") == "ask"]
    rows.sort(key=lambda q: (q["answered"] != "no", -(q.get("importance") or 0), q.get("at") or ""))
    return rows


def refresh_saved(result):
    """Reviews saved before (questions without ``kind``) are shown under today's rules
    without a model call: non-questions leave 「没接住」 (R-2), lines stating facts the program
    cannot know go (R-1), and an advice note without checked cards is not shown (R-3). Playful
    asks need the model, so those only go when the review is regenerated."""
    v3 = (result or {}).get("v3")
    if not isinstance(v3, dict):
        return result
    questions = v3.get("questions") or []
    if not questions or all("kind" in q for q in questions):
        return result
    fresh = []
    for q in questions:
        q = dict(q)
        if not_a_question(q.get("text")):
            q.update(kind="rhetorical", answered="yes", reply="")
        else:
            q["kind"] = "ask"
            q["reply"] = safe_line(q.get("reply") or "")
        fresh.append(q)
    moments = [dict(m, takeaway=strip_unknown(m.get("takeaway"))) for m in v3.get("moments") or []]
    note = v3.get("advice_note") if v3.get("adoption") else ""
    return dict(
        result, v3=dict(v3, questions=fresh, moments=moments, advice_note=strip_unknown(note))
    )


def compatible_result(v3, digest):
    """Shape stored as ``result`` (store.apply reads ``improvements[*].id/text``)."""
    unanswered = missed(v3["questions"])
    enough = bool(v3["moments"] or unanswered or v3["improvements"])
    return dict(
        format="v3",
        status="sufficient"
        if enough and v3["improvements"]
        else "partial"
        if enough
        else "insufficient",
        summary=v3["headline"] or "这场记录不多，先看下面的数字和时刻。",
        observations=[],
        improvements=v3["improvements"],
        profile_suggestions=[],
        limitations=[],
        v3=v3,
    )


async def run_v3(client, digest, *, persona_brief="", constraints=None, nickname=""):
    """Returns (result, usage, trace). Raises v2.V2Error on model failure (usage attached)."""
    material, ids = material_from(
        digest, persona_brief=persona_brief, constraints=constraints, nickname=nickname
    )
    parsed, usage, seconds, attempts = await v2.call_with_retry(
        client,
        instruction=instruction_for(),
        material=material,
        allowed_ids=ids,
        output_model=ReviewV3Out,
        fit=fit,
        max_tokens=MAX_TOKENS,
        timeout=TIMEOUT_SECONDS,
        revision=REVISION,
    )
    v3, dropped = validate(parsed, digest)
    trace = [
        dict(
            step="v3",
            attempts=attempts,
            seconds=round(seconds, 2),
            dropped=[f"{k}:{v}" for k, v in dropped][:20],
        )
    ]
    result = compatible_result(v3, digest)
    return result, usage, trace
