"""Program statistics over creator-authored material only; no audience ventriloquism."""

import re
from collections import Counter


def creator_material(evidence):
    for item in evidence:
        if item.get("kind") == "work":
            for field in ("text", "transcript"):
                if isinstance(item.get(field), str) and item[field].strip():
                    yield item["id"], item[field]
        elif item.get("by_author") and item.get("kind") in {"comment", "reply"}:
            if isinstance(item.get("text"), str) and item["text"].strip():
                yield item["id"], item["text"]


def compute(evidence):
    material = list(creator_material(evidence))
    text = "\n".join(t for _, t in material)
    counters = {
        "particles": Counter(re.findall(r"[呀呢哇啊哦啦嘛呗哎唉嗯诶嗨哈]", text)),
        "punctuation": Counter(c for c in text if c in "！!？?～~…。，,."),
        "emoji": Counter(re.findall(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", text)),
        "english": Counter(re.findall(r"\b[A-Za-z]+\b", text)),
    }
    facts = []
    for kind, counts in counters.items():
        if counts:
            facts.append(
                {
                    "id": "m:lexicon-" + kind,
                    "dimension": 4,
                    "label": "主播文本" + kind,
                    "text": "；".join(
                        f"{word}：{count}次" for word, count in counts.most_common(12)
                    ),
                    "refs": sorted({i for i, _ in material}),
                    "top": [word for word, _ in counts.most_common(8)],
                }
            )
    return facts


def interaction_facts(evidence):
    replies = [
        e
        for e in evidence
        if e.get("kind") == "reply" and e.get("by_author") and isinstance(e.get("text"), str)
    ]
    comments = [e for e in evidence if e.get("kind") == "comment"]
    facts = []
    if replies:
        refs = [e["id"] for e in replies]
        facts.append(
            {
                "id": "m:reply-length",
                "dimension": 15,
                "label": "已读主播回复长度",
                "text": (
                    f"已读主播回复{len(replies)}条，"
                    f"平均{sum(len(e['text']) for e in replies) / len(replies):.1f}字；仅本次样本。"
                ),
                "refs": refs,
                "value": round(sum(len(e["text"]) for e in replies) / len(replies), 1),
                "count": len(replies),
            }
        )
        facts.append(
            {
                "id": "m:reply-question",
                "dimension": 15,
                "label": "已读主播回复问句",
                "text": (
                    "含问号的主播回复"
                    f"{sum('?' in e['text'] or '？' in e['text'] for e in replies)}条；"
                    "问号仅文字统计，不等于语义反问。"
                ),
                "refs": refs,
            }
        )
    roots = {str(e.get("root_comment_id")) for e in replies if e.get("root_comment_id")}
    comment_ids = {str(e.get("comment_id") or e["id"].removeprefix("c-")) for e in comments}
    if comment_ids:
        matched = len(roots & comment_ids)
        facts.append(
            {
                "id": "m:reply-rate",
                "dimension": 15,
                "label": "样本主评论已见作者回复比例",
                "text": (
                    f"已读{len(comment_ids)}条主评论中{matched}条见作者回复，"
                    f"样本比例{matched / len(comment_ids):.1%}；"
                    "回复链优先采样，不代表账号全量回复率。"
                ),
                "refs": [],
            }
        )
    return facts
