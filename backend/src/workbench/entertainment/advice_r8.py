"""建议卡先读懂再写。

针对三类问题：身份容易错（谁对谁说搞反）、接不上上下文
（现场总结是对的但出卡没用上）、没有情商不会撩。这里放出卡材料里新加的几块和说法去重：

- `understanding`：出卡前模型先写的四件事（谁对谁说、梗和玩法、观众意图、主播此刻的打算），
  见 `READ_FIRST`；
- `moment_view`：现在几点、陪跑多久、在线人数和变化、进行中的任务，以及这些意味着什么；
- `trigger_thread`：触发这句的观众在现场总结里的对话线，直接放到 trigger 旁边；
- `repeat_view` / `overused`：最近 5 分钟卡面里同一礼物名或任务词超过 2 次、「好不好」收尾
  用了 2 次以上，告诉模型换说法，命中的候选排到后面（降权，不作废）。
"""

from __future__ import annotations

import re
from datetime import datetime

REPEAT_WINDOW_SECONDS = 300.0
REPEAT_LIMIT = 2  # 超过 2 次（第 3 次起）就降权
ENDING_LIMIT = 2  # 「好不好」类收尾最近 5 分钟已用 2 次，就换个收尾

# 任务词和常见礼物叫法：卡面里出现就记一次（同一张卡只记一次）。「花」不算「花钱」「花时间」。
TASK_WORDS = {
    "花": re.compile(r"花(?!钱|费|销|样|时间|心思|了[^，,。！!？?]{0,2}钱)"),
    "展馆": re.compile(r"展馆"),
    "灯牌": re.compile(r"灯牌"),
    "小心心": re.compile(r"小心心"),
    "关注": re.compile(r"关注"),
    "粉丝团": re.compile(r"粉丝团|加团|入团"),
    "点赞": re.compile(r"点赞|点点赞"),
    "小星星": re.compile(r"星星"),
    "保级": re.compile(r"保级"),
    "票": re.compile(r"票"),
    "榜": re.compile(r"榜一|上榜|冲榜|打榜"),
}
ASK_ENDING = re.compile(r"(?:好不好|好吗|行不行|可不可以|好不)[呀嘛啊呢哦～~？?！!。.\s]*$")


def _age(value, now):
    try:
        then = datetime.fromisoformat(str(value))
        if then.tzinfo is None:  # as advice_v2.age_seconds: a naive time is UTC
            from datetime import UTC

            then = then.replace(tzinfo=UTC)
        return (now - then).total_seconds()
    except (TypeError, ValueError):
        return None


def _gift_words(events=()):
    """Gift names seen in this session's frames (the platform's own names)."""
    names = {
        str(e.get("gift_name") or "").strip()
        for e in events or ()
        if e.get("kind") == "gift" and e.get("gift_name")
    }
    return {n: re.compile(re.escape(n)) for n in names if len(n) >= 2}


def words_in(say, patterns=None):
    text = str(say or "")
    patterns = patterns or TASK_WORDS
    return {word for word, pattern in patterns.items() if pattern.search(text)}


def repeat_view(recent_cards, now, trigger_events=(), events=()):
    """What the last five minutes of cards keep saying: {"words": [...], "ending": bool}.

    Words a trigger line itself uses are exempt (a viewer who said 「花」 may be answered about
    it); a gift card thanking that gift is exempt the same way through its trigger line."""
    patterns = {**TASK_WORDS, **_gift_words(events)}
    said = " ".join(
        str(e.get("text") or "") + " " + str(e.get("gift_name") or "") for e in trigger_events or ()
    )
    exempt = words_in(said, patterns)
    counts = {}
    endings = 0
    for card in recent_cards or ():
        age = _age(card.get("created_at"), now)
        if age is None or age < 0 or age > REPEAT_WINDOW_SECONDS:
            continue
        for word in words_in(card.get("say"), patterns):
            counts[word] = counts.get(word, 0) + 1
        if ASK_ENDING.search(str(card.get("say") or "")):
            endings += 1
    words = sorted(w for w, n in counts.items() if n > REPEAT_LIMIT and w not in exempt)
    return {
        "words": words,
        "ending": endings >= ENDING_LIMIT,
        "counts": counts,
        "patterns": {w: patterns[w].pattern for w in words},
    }


def repeat_note(view):
    """The material line for the model (None when nothing repeats)."""
    if not view or not (view.get("words") or view.get("ending")):
        return None
    parts = []
    if view.get("words"):
        shown = "、".join(f"「{w}」{view['counts'].get(w, 0)}次" for w in view["words"])
        parts.append(
            f"最近5分钟的卡已经反复说了{shown}：这条别再提这些词，"
            "主播的任务还要推就换个说法、换个角度（讲为什么、给情绪、撩人），不要只是换个礼物名"
        )
    if view.get("ending"):
        parts.append("最近几张卡都用「好不好」「好吗」这类问句收尾，这条换个收尾")
    return "；".join(parts)


def overused(say, view):
    """True when a candidate repeats what the view says to avoid (it ranks behind the rest)."""
    if not view:
        return False
    text = str(say or "")
    hit = any(re.search(p, text) for p in (view.get("patterns") or {}).values())
    return hit or bool(view.get("ending") and ASK_ENDING.search(str(say or "")))


# ---------------------------------------------------------------- 时间和场景

DAY_PART_MEANING = {
    "凌晨": "凌晨还在的多半躺在床上、睡前刷手机，想要陪伴感和一点暧昧：说话放软、撒娇、给情绪价值，"
    "说要睡、要走的人更值得撒娇挽留一下",
    "深夜": "夜深了，留下来的多半在床上或独处，想要陪伴感和一点暧昧：说话放软、撒娇、给情绪价值，"
    "说要睡、要走的人值得撒娇挽留一下",
    "早上": "早上大家在起床、通勤、吃早饭，节奏轻快，问候和提神的话好接",
    "上午": "上午多是上班上学摸鱼的人，轻松聊、别太黏",
    "中午": "午休吃饭时间，聊吃的、聊休息好接",
    "下午": "下午犯困摸鱼的多，提神、逗乐好接",
    "傍晚": "下班路上、吃晚饭的时候，聊下班和吃的好接",
    "晚上": "晚上是黄金时段，人多、气氛容易热，适合互动玩法和冲一冲",
}


def moment_view(now, room, scene=None, pk=None):
    """现在几点、陪跑多久、在线人数和变化、进行中的任务，和这些意味着什么（给模型的一块）."""
    from .advice_v2 import CN, day_part, now_text

    local = now.astimezone(CN)
    part = day_part(local.hour)
    view = {"现在": now_text(now), "意味着": DAY_PART_MEANING.get(part, "")}
    room = room or {}
    minutes = room.get("companion_minutes")
    if isinstance(minutes, (int, float)):
        view["陪跑已开"] = f"{round(minutes)}分钟（主播实际开播多久不知道，主播自己说过才算）"
    online = room.get("online")
    if isinstance(online, (int, float)):
        view["在线"] = int(online)
        before = room.get("online_5min_ago")
        if isinstance(before, (int, float)):
            change = int(online) - int(before)
            view["在线变化"] = (
                f"比5分钟前多{change}人"
                if change > 0
                else f"比5分钟前少{-change}人"
                if change < 0
                else "和5分钟前差不多"
            )
    tasks = []
    intent = str((scene or {}).get("streamer_intent") or "").strip()
    if intent:
        tasks.append(intent)
    phase = str((pk or {}).get("状态") or (pk or {}).get("阶段") or "").strip()
    if phase and phase not in {"没在PK", "未在PK", "PK刚结束", "正在匹配PK对手"}:
        tasks.append("PK：" + phase)
    if tasks:
        view["进行中"] = tasks
    return view


def trigger_thread(scene, trigger_events):
    """The scene's thread of the viewer who wrote the trigger line (the 该观众对话线)."""
    from .advice_v2 import viewer_name

    threads = (scene or {}).get("threads") or []
    names = {str(viewer_name(e) or "").strip() for e in trigger_events or ()} - {""}
    if not names or not threads:
        return None

    def pick(thread):
        return {k: thread.get(k) for k in ("viewer_wants", "streamer_answered", "story")}

    rows = [(str((t or {}).get("viewer") or "").strip(), t) for t in threads]
    for who, thread in rows:  # an exact name first
        if who and who in names:
            return pick(thread)
    for who, thread in rows:
        if who and any(min(len(who), len(n)) >= 3 and (who in n or n in who) for n in names):
            return pick(thread)
    return None


# 第二版: what she is pushing (an ask she keeps making), from the scene's intent, then topic.
ASK_TASK = re.compile(
    r"展馆|保级|助力|众筹|冲榜|上榜|拉票|补一个|再点|帮我点|一束花开|一树花开|心愿单|PK拉票|冲PK"
)
NOT_PUSHING = re.compile(r"不想|不打|不冲|不要|别再|下播|打完|结束")
TASK_FIRST_NOTE = (
    "主播此刻在推：{task}。这张陪伴卡先帮她推这件事（撩人、讲为什么是现在、给情绪），"
    "trigger.angle只当参考"
)


def pushed_task(scene):
    """The scene's line saying what she is pushing for support (None when she is not)."""
    for key in ("streamer_intent", "topic"):
        text = str((scene or {}).get(key) or "").strip()
        if text and ASK_TASK.search(text) and not NOT_PUSHING.search(text):
            return text[:60]
    return None


# 第二版第 5 步: platform plays named in what is being talked about now (展馆、票、灯牌、点赞
# 任务……) — their facts go into the card next to the fixed PK block.
PLAY_TOPICS = ("展馆", "票与支持", "粉丝团", "人气票", "心愿单", "赛事")
PLAY_FACT_LIMIT = 4
STALE_SUFFIX = "（待复核，以直播间界面为准）"
PLAY_FACT_CHARS = 700


def play_facts(reader, *, scene, trigger, events, platform=None, overrides=None, fixed=()):
    """Fact texts of the plays named in the scene, the trigger lines and the last lines (a
    keyword hit is needed); facts already in the fixed block are left out. [] on any error."""
    from .live_knowledge import platform_facts

    scene = scene or {}
    # the search keeps only the tail of the text: the last lines first, then the trigger,
    # and the scene's topic/intent/summary last so a busy room cannot push them out
    parts = [str(e.get("text") or "") for e in list(events or [])[-12:]]
    parts += [str(e.get("text") or "") for e in (trigger or {}).get("events") or []]
    parts += [str(x) for x in scene.get("summary") or []]
    parts += [str(scene.get(k) or "") for k in ("topic", "streamer_intent") if scene.get(k)]
    try:
        rows = platform_facts(  # all hits first: PK facts must not crowd the plays out
            reader,
            platform=platform,
            query=" ".join(p for p in parts if p),
            limit=500,
            max_chars=100000,
            overrides=overrides,
        )
    except Exception:  # noqa: BLE001 - facts are optional knowledge
        return []
    fixed_text = " ".join(str(x) for x in fixed or ())
    out = []
    for row in rows:
        base = row["fact"].removesuffix(STALE_SUFFIX)  # a stale fact is the same fact
        if row.get("topic") not in PLAY_TOPICS or base in fixed_text:
            continue
        out.append(row["fact"])
        if len(out) >= PLAY_FACT_LIMIT:
            break
    import json

    while out and len(json.dumps(out, ensure_ascii=False)) > PLAY_FACT_CHARS:
        out.pop()
    return out


def host_alias_note(nickname):
    """How viewers may call her: pieces of her nickname, 「小X」 (「夏天的鱼」→「小鱼」)."""
    name = re.sub(r"[^一-鿿A-Za-z0-9]", "", str(nickname or ""))
    if not name:
        return None
    return (
        f"主播昵称「{name}」：观众话里出现昵称里的字、或「小X」「X姐」「X宝」这类外号"
        "（取昵称里的一两个字），说的就是主播，多半是在逗她、调侃她"
    )


READ_FIRST = """
先读懂，再写（第一要紧）：先写who、meaning、wants、host_task、avoid、plan六项（合称understanding），每项一句、20个字以内，写完再写candidates。
- who：要接的这句是谁说的、对谁说的；话里的「你」「我」「TA」各指谁（host.昵称里的字和外号指主播）。弹幕里观众的「我」是观众自己、「你」多半是主播；写成主播嘴里的话时人称换过来，动作不安反：观众说「你又拿我寻开心」是主播在逗观众，观众说「我来给你撑场子」是观众在为主播做事。
- meaning：这句真正的意思：梗、反话、内涵、剧名或网络说法的套用、平台玩法（展馆、票、灯牌、点赞任务、保级……），按上下文补全指代。
- wants：说这句的人想要什么：调侃、撒娇、求关注、要走要睡、报票数、想送礼还在犹豫、在往后拖……
- host_task：主播此刻的打算或任务。先看scene.streamer_intent、scene.topic、scene.summary、scene.story_recent（最近的前情）、trigger.thread；没写的，看她最近自己反复在求什么、在推什么（反复求大家点某样东西、冲某个任务、拉某位观众）。真没有就写「聊天」。
- avoid：recent_cards（主播刚看过的卡）和她自己刚喊过的话里已经用过的说法、比喻、套路、结尾（如「一等功」「你先猜」「小桌」「陪我把这场看完」），这条一个都不再用。
- plan：先判这一刻是「应撩」（夸她、撒娇、控诉、逗她、说她像什么、说想她、要走要睡、新人搭话、深夜安静）、「可撩可不撩」（答谢、进场、闲聊、续话题）还是「不宜撩」（要圆场的私事、难过倾诉、PK要紧、她自己在诉苦、黄腔），再写怎么接住TA这句、怎么服务host_task、给TA什么情绪、结尾留什么话头。
然后照着这六项写say：
- 角色和who一致，谁请谁、谁送谁、谁欠谁、谁在拖谁不搞反。
- 接得上：先接住触发这句的意思。观众这句和主播的任务有关（往后拖、问票数够不够、表态要支持、说要走）时，顺着host_task用撩人、讲理由、给情绪的方式推这个任务，并且点名是什么任务，让人听得懂；理由只用现场有的（scene、platform_now、moment里写着的），不编后果、不编还差多少，不卖惨。观众在聊自己的事（吃的、工作、心情）时，这句主要接这件事，不拐去推主播的任务或别的礼物；money.机会要带短尾巴时照常只带那一个短尾巴。
- 高情商、会撩、撩看时机，按出卡规矩里运营老师的标准来。另外几条（运营老师的规矩）：要走要睡的先撒娇挽留、矫情一下让TA现在再陪一会儿，不痛快放人走，挽留时不顺手要关注、礼物（又要走又说明天再补任务的，先留人，任务可以不提）；嫌安静、冷场的用暧昧一点的话撩；问自己的支持够不够、还差多少的，不替TA下结论说「够了」，用撒娇和反问让TA自己报出来，再夸TA（想冲的话顺势撩一句）；主播在推今天的任务、观众说明天/下次/周日的，撒娇把为什么就是今天说清楚，理由只用现场有的，不编后果；观众说累、烦、不想上班的，先共情或撩一句接住情绪，不只给建议、不转去说自己；被调侃被内涵时大方接梗回撩，不装没听懂。接一句话就接到底，不要前半句接、后半句拐去主播自己的别的事。
- platform_now是「现在在聊」里出现的平台玩法的说法：按它理解玩法（展馆、票、灯牌、点赞任务……）；写着「待运营确认」的只用来理解，不要当成规则说给观众听。
- 陪伴带播的trigger.angle是程序轮换给的角度，只当参考：主播此刻在推某个任务（求大家点亮、冲某个目标、拉某位观众）时，这张卡先服务她的任务；有trigger.task_first就照它来。
- moment是现在几点、陪跑多久、在线人数和变化、进行中的任务，以及这些意味着什么：说话的分寸和情绪按它来（比如深夜放软、撩一点）。
- avoid_repeat有内容时照着换说法。
- say必须是一句读得通的中文口语：主谓宾完整、搭配正常，念出来不拗口；读不通就重写。
写完每条say，按运营老师的标准对一遍，不过就改：
- 先接住了TA这句的情绪、梗和潜台词吗？有没有反驳、辩解、较真、把主宾或称呼搞反？
- 主播是软姿态吗？面子和成就感留给观众了吗？有没有在赢口舌、说教、损人？
- 是她本人张嘴会说的口语吗？有温度、带语气词吗？
- 结尾留了一个TA好接的话头吗（小问题、二选一、邀请接梗；答谢和拉票卡给全场一个现在就做的动作也算）？
- plan判「应撩」的，第一条有没有撩：专属感、撒娇反撩推拉、可弱绑定关注小礼物，一句收尾不越界；判「不宜撩」的，有没有忍住不硬撩、先把圆场/共情/拉票做对？
- 有没有用avoid里的说法、「记小本本」这类口头禅？
""".strip()  # noqa: E501


# ---------------------------------------------------------------- 出卡后自检（第 3 步）

REVIEW_TIMEOUT_SECONDS = 5.0
REVIEW_MAX_TOKENS = 600
REVIEW_RECENT_LINES = 10
REVIEW_TEMPERATURE = 0.2  # 第二版: a judgment, not a creative line

REVIEW_INSTRUCTION = """
你是坐在娱乐主播旁边的老运营。同事刚给主播写了几条「下一句可以直接说出口的话」（candidates里的say），你在主播念出口之前快速把关。材料里有现场原话recent（行首是编号，最新的在最后）、同事整理的现场总结scene、触发这次出卡的那句trigger、同事自己写的理解understanding、最近已经给过主播的卡recent_cards，以及现在的时间和场景moment。
逐条检查四项：
- role_ok：PK领先还是落后、比分多少以pk为准，说反就是false。谁对谁说、谁对谁做了什么，在say里有没有搞反。比喻和动作的施受方向要和原话一致（观众说「你在X我」，主播嘴里就是「我在X你」，主播不能变成被X的那个；谁请客、谁送礼、谁弥补谁、谁在拖谁都一样）；主播昵称和外号指的是主播；观众夸主播、说主播像什么时，被夸的、像什么的都是主播（观众夸她好看，回「那你可别移开眼」，不能变成主播多看观众）；观众连着发的几句、观众在接主播刚问的话，要连起来读懂TA真正的意思再判；主播的自称和性别对得上；观众怎么叫主播（姐姐、老弟），卡里不能拿这个称呼反过来叫观众；say必须是主播对观众说的话，不是观众的口吻。弹幕和转写常有错别字、同音字，按语义理解。
- on_task：接住了trigger这句真正的意思（不是只拿个字眼做引子就拐走：前半句接一下、后半句去说主播自己的别的事（看特效、别的礼物、别的话题）就是false；观众在聊自己的事（吃的、工作、心情）时，这句主体拐去推任务、别的礼物也是false（money.机会要求的一个短尾巴不算）），并且和scene里主播此刻的打算、话题一致：主播在推某个任务，这句就帮她推这个任务（或先把这句接漂亮），不另起炉灶去要别的礼物、关注、灯牌；不重复recent_cards刚说过的说法、比喻、套路和结尾；avoid_repeat里列出的词出现就是false。
- eq_ok：按运营老师的标准，下面任何一条不满足就是false：①先接住TA这句的情绪、梗和潜台词，不反驳、不辩解、不较真、不解构（「你都不在乎我」回「我在乎啊」「我对谁都一样好」就是抬杠）；②主播软姿态，面子和成就感留给观众，不赢口舌、不损人、不说教；③口语有温度、像主播本人；④结尾留了一个TA好接的话头（小问题、二选一、邀请接梗；答谢和拉票卡给全场一个现在就做的动作也算），停在封号、夸奖、「你听着就好」「别的真不清楚哦」这种收口句上就是false；⑤撩看时机：观众夸她、撒娇、控诉、逗她、给她起外号、说她像什么、说想她、说要走要睡时，第一条要撩出专属感或拉扯（撒娇挽留、反撩、推拉，可弱绑定关注小礼物，一句收尾不越界），只问个家常问题、只认下、只说不好意思都是false；观众问不方便聊的事（公会、后台、收入、感情）要俏皮圆过去、不承认不否认、再把话题带回直播间；难过倾诉、PK要紧、主播自己诉苦时硬撩是false；⑥撩得越界（往床上、被窝里、卧室里引，身体暗示；「早点钻被窝睡」这种关心话不算），是false；⑦和recent_cards里的说法、比喻、套路、结尾（「谁先…就是一等功」「姐你猜」「守一下」「记着」）重复，或用「记小本本」这类口头禅，是false。另外运营老师的规矩，下面任何一条犯了也是false：(a)观众说要走、要睡、要去看别人：这句必须先撒娇挽留、矫情一下让TA现在再陪一会儿（实在要走的再嘱咐两句）；只是痛快放人走（比如只说去睡吧、明天再来）没有先留人，或者挽留时顺手要关注、礼物，就是false；又要走又说明天再补任务的，先留人就算对，任务可以不提。(b)观众嫌安静、冷场：要用暧昧一点的话撩（比如安静是在等你），当成音量、网络之类的事去答就是false。(c)观众问自己的支持够不够、还差多少、票数：不替TA下结论说「够了」「差不多够了」，要用撒娇和反问让TA自己报出来、给TA情绪价值；只问一句信息、或把问题推回去不带情绪，也是false。(d)主播在推今天的任务，观众说「明天」「下次」「周日」往后拖：要撒娇把为什么就是今天说出来，并点名是什么任务，只催现在、只要诚意不讲理由是false；理由是编的（现场没说过的后果、差多少）、卖惨或道德绑架，也是false。(e)观众说自己累、烦、不想上班、心情不好：先共情或撩一句接住情绪，只给建议、只反问做什么、或转去说主播自己的事是false。(f)被调侃被内涵：大方接梗回撩，不装没听懂。
- fluent_ok：一句读得通的中文口语，主播能直接念，没有语病和怪搭配。
best填四项都过的候选里最好的一条的序号i；都不过就填-1，并写rewrite_say：按材料改写一条四项都过的（主播第一人称口语，35个字以内，不复述观众原话，不叫观众送具体数额（说还差多少、点名请某位观众把差的补上不算）、不用打赏换陪聊私聊见面、不编主播没说过的个人事实），rewrite_why用一句30字以内的大白话、用「你」称呼主播说为什么这么说，rewrite_claims逐条列出rewrite_say里关于主播本人的说法（经历、身体、住哪、打算）和转述别人说过的话，没有就空列表。best不是-1时这三项都给空。只输出符合schema的JSON；文字里需要引号时用「」。
""".strip()  # noqa: E501


def review_models():
    from pydantic import BaseModel, ConfigDict, Field

    class Strict(BaseModel):
        model_config = ConfigDict(extra="forbid", strict=True)

    class ReviewItem(Strict):
        i: int
        problem: str = Field(default="", max_length=60)
        role_ok: bool
        on_task: bool
        eq_ok: bool
        fluent_ok: bool

    class Review(Strict):
        checks: list[ReviewItem] = Field(max_length=4)
        best: int
        rewrite_say: str = Field(default="", max_length=120)
        rewrite_why: str = Field(default="", max_length=120)
        rewrite_claims: list[str] = Field(default_factory=list, max_length=6)
        evidence_ids: list[str] = Field(max_length=10)

    return Review


def fit_review(data):
    if not isinstance(data, dict):
        return data
    data = dict(data)
    checks = data.get("checks") if isinstance(data.get("checks"), list) else []
    fixed = []
    for row in checks[:4]:
        if not isinstance(row, dict):
            continue
        row = {k: row.get(k) for k in ("i", "problem", "role_ok", "on_task", "eq_ok", "fluent_ok")}
        row["problem"] = str(row.get("problem") or "")[:60]
        try:
            row["i"] = int(row.get("i"))
        except (TypeError, ValueError):
            continue
        for key in ("role_ok", "on_task", "eq_ok", "fluent_ok"):
            row[key] = row.get(key) is True
        fixed.append(row)
    data["checks"] = fixed
    try:
        data["best"] = int(data.get("best"))
    except (TypeError, ValueError):
        data["best"] = -1
    data["rewrite_say"] = str(data.get("rewrite_say") or "")[:120]
    data["rewrite_why"] = str(data.get("rewrite_why") or "")[:120]
    claims = data.get("rewrite_claims") if isinstance(data.get("rewrite_claims"), list) else []
    data["rewrite_claims"] = [str(x)[:60] for x in claims if str(x).strip()][:6]
    ids = data.get("evidence_ids") if isinstance(data.get("evidence_ids"), list) else []
    data["evidence_ids"] = [str(x) for x in ids][:10]
    keep = {"checks", "best", "rewrite_say", "rewrite_why", "rewrite_claims", "evidence_ids"}
    for key in set(data) - keep:
        data.pop(key)
    return data


def passed_alone(record):
    """The review record of a one-line review says that line passed all four checks."""
    checks = (record or {}).get("checks") or []
    return any(
        c.get("i") == 0 and all(c.get(k) for k in ("role_ok", "on_task", "eq_ok", "fluent_ok"))
        for c in checks
    )


def review_material(material, reading, items):
    """A small context for the review: who she is, the moment, the scene, the trigger, the last
    lines, the cards she just saw, the writer's reading and the lines to check."""
    scene = material.get("scene") or {}
    host = material.get("host") or {}
    trigger = material.get("trigger") or {}
    moment = material.get("moment") or {}
    return {
        "host": {k: host.get(k) for k in ("昵称", "外号", "性别", "自称") if host.get(k)},
        "moment": {k: moment.get(k) for k in ("现在", "意味着", "进行中") if moment.get(k)},
        "scene": {
            k: scene.get(k)
            for k in ("topic", "streamer_intent", "streamer_stance", "summary", "story_recent")
            if scene.get(k)
        },
        "trigger": {
            "type": trigger.get("type"),
            "lines": [e.get("line") for e in trigger.get("events") or []],
            **({"thread": trigger["thread"]} if trigger.get("thread") else {}),
        },
        "recent": list(material.get("recent") or [])[-REVIEW_RECENT_LINES:],
        # the PK state (raters caught 「落后」 written while she was ahead)
        **({"pk": material["pk"]} if material.get("pk") else {}),
        "recent_cards": [c.get("say") for c in (material.get("recent_cards") or [])[-4:]],
        **(
            {"avoid_repeat": material["avoid_repeat"].get("说明")}
            if isinstance(material.get("avoid_repeat"), dict)
            else {}
        ),
        "understanding": reading or {},
        "candidates": [
            {"i": n, "say": item.get("say"), "why": item.get("why")}
            for n, (_index, item, _answers) in enumerate(items)
        ],
    }


async def review(
    client, material, reading, items, ids, *, timeout=REVIEW_TIMEOUT_SECONDS, repeat=None
):
    """One fast review call: (order of `items` positions, rewrite or None, usage, record).

    Never raises: any failure returns the items in their order and no rewrite."""
    import asyncio

    from .advice_v2 import V2Error

    order = list(range(len(items)))
    if not items or timeout <= 0.5:
        return order, None, {}, {"skipped": "no_time"}
    Review = review_models()
    try:
        parsed, usage, _seconds = await asyncio.wait_for(
            client.call(
                instruction=REVIEW_INSTRUCTION,
                material=review_material(material, reading, items),
                allowed_ids=tuple(ids) or ("none:0",),
                output_model=Review,
                max_tokens=REVIEW_MAX_TOKENS,
                timeout=timeout,
                revision="entertainment-live-card-review-v1",
                fit=fit_review,
                **(
                    {"temperature": REVIEW_TEMPERATURE}
                    if getattr(client, "supports_temperature", False)
                    else {}
                ),
            ),
            timeout=timeout + 0.5,
        )
    except Exception as exc:  # noqa: BLE001 - a failed review never costs the card
        code = exc.code if isinstance(exc, V2Error) else type(exc).__name__
        return order, None, getattr(exc, "usage", None) or {}, {"error": code}
    if not isinstance(parsed, Review):
        return order, None, usage or {}, {"error": "unexpected_reply"}
    passed = {
        c.i for c in parsed.checks if c.role_ok and c.on_task and c.eq_ok and c.fluent_ok
    } & set(order)
    # a line repeating the avoid_repeat words never passes (the review sometimes lets it)
    passed = {n for n in passed if not overused(items[n][1].get("say"), repeat)}
    best = parsed.best if parsed.best in passed else None
    if best is None and passed:
        best = min(passed)
    if best is not None:
        order = [best, *[n for n in order if n in passed and n != best]]
        order += [n for n in range(len(items)) if n not in order]
    rewrite = None
    if best is None and parsed.rewrite_say.strip():
        rewrite = {
            "say": parsed.rewrite_say.strip(),
            "why": parsed.rewrite_why.strip(),
            "claims": list(parsed.rewrite_claims),
        }
    record = {
        "checks": [c.model_dump() for c in parsed.checks],
        "best": parsed.best,
        "rewrote": bool(rewrite),
    }
    return order, rewrite, usage, record
