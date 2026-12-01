"""What may reach a user: the vendor word list and response scrubbing.

Long-term product rule: nothing shown to a user may name
an external vendor, model, endpoint or vendor host.  Raw vendor text belongs in logs only.

This module is the single place the vendor list lives.  The source-literal scan, the
response scan in the test suite and ``public_message`` all read it from here.
"""

from __future__ import annotations

import re
from typing import Any

from ..brand import brand

# List A: small and precise.  English words are bounded by "not a letter" instead of
# ``\b`` because Python counts CJK characters as word characters (「由Flash阅读」).
_LETTER_BOUNDED = (
    "deepseek",
    "flash",
    "doubao",
    "seed",
    "volc",
    "volcengine",
    "ark",
    "bytedance",
    "tikhub",
    "douyincdn",
    "snssdk",
    "amemv",
    "byteimg",
    "openspeech",
    "asr",
)
_PLAIN = ("豆包", "火山", "方舟", "字节跳动")
VENDOR_PATTERN = re.compile(
    "|".join(
        [rf"(?<![A-Za-z]){word}(?![A-Za-z])" for word in _LETTER_BOUNDED]
        + list(_PLAIN)
        + [r"(?<![A-Za-z])ep-\d", r"外部 ?AI"]
    ),
    re.IGNORECASE,
)

# Program codes may legitimately carry generic tokens such as ``asr`` (``asr_status``)
# or ``seed``; in machine identifiers only the unambiguous vendor names are checked.
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:/-]+")
_IDENTIFIER_VENDOR = re.compile(
    r"deepseek|doubao|volcengine|volc(?![a-z])|tikhub|douyincdn|snssdk|amemv|byteimg|"
    r"openspeech|bytedance|(?<![a-z])flash(?![a-z])|(?<![A-Za-z])ep-\d",
    re.IGNORECASE,
)


def vendor_terms(text: str) -> list[str]:
    """Vendor words found in ``text`` (empty when clean)."""
    if not isinstance(text, str) or not text:
        return []
    if _IDENTIFIER.fullmatch(text):
        return [m.group(0) for m in _IDENTIFIER_VENDOR.finditer(text)]
    return [m.group(0) for m in VENDOR_PATTERN.finditer(text)]


def public_message(template: str | None, fallback: str) -> str:
    """Return ``template`` when it names no vendor, else the neutral ``fallback``."""
    if isinstance(template, str) and template.strip() and not VENDOR_PATTERN.search(template):
        return template
    return fallback


# --- stored values rewritten on the way out (M1「读出时改写库里旧值」) -----------------

# Evidence/account/candidate/live-event ``source`` labels.  New code writes the neutral
# value; rows written before still hold the old label and are rewritten here.
SOURCE_ALIASES = {
    "TikHub 公开作品文字": "public_work_text",
    "TikHub 公开评论样本": "public_comment_sample",
    "TikHub 公开评论回复": "public_comment_reply",
    "TikHub 公开主页独立回查": "public_profile",
    "TikHubAppV3公开主页独立回查": "public_profile",
    "TikHubWebV4公开主页独立回查": "public_profile",
    "TikHub搜索摘要，待主页核对": "public_search_summary",
    "tikhub": "public",
    "doubao_stream": "speech_stream",
    "doubao_file": "speech_file",
}
# Evidence labels that mean "read from the public platform page" (old and new spelling).
PUBLIC_EVIDENCE_SOURCES = frozenset(
    {
        "public_work_text",
        "public_comment_sample",
        "public_comment_reply",
        "TikHub 公开作品文字",
        "TikHub 公开评论样本",
        "TikHub 公开评论回复",
    }
)


def public_source(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    if value in SOURCE_ALIASES:
        return SOURCE_ALIASES[value]
    if vendor_terms(value):
        return "public"
    return value


# Program-written strings stored by older code, rewritten only in the field that held them
# (never anywhere else: a viewer's chat line 「星图」 must stay 「星图」).
_AI_DOWN = "AI 分析暂时不可用，稍后自动恢复"
_OLD_SKIP = {
    "模型这次回得太慢，自动重试后仍超时": "AI 分析这次回得太慢，下一条会自动再试",
    "模型服务暂时连不上，自动重试后仍失败": _AI_DOWN,
    "模型服务限流，稍后自动再试": _AI_DOWN,
    "模型服务额度或计费受限": _AI_DOWN,
    "模型服务拒绝了这次请求": "AI 分析这次没完成，下一条会自动再试",
    "模型这次的回答格式不对，重试后仍不对": "AI 分析这次的结果不完整，下一条会自动再试",
    "模型密钥不可用": _AI_DOWN,
    "外部 AI 未开启": "AI 分析未开启",
    "本次评测调用额度已用完": "本场 AI 分析次数已用完",
}
# Douyin's own data products (D2): tag / portrait / persona-fact labels.
_DOUYIN_LABELS = {
    "星图分类": "抖音公开数据·内容分类",
    "抖音指数": "抖音公开数据",
    "巨量榜单": "抖音公开数据",
    "星图": "抖音公开数据",
    "抖音热榜粉丝画像": "抖音公开数据·粉丝画像",
    "抖音指数达人粉丝分析": "抖音公开数据·粉丝画像",
    "星图粉丝画像": "抖音公开数据·粉丝画像",
    "星图公开城市": "抖音公开数据·城市",
    "星图内容分类": "抖音公开数据·内容分类",
    "星图逐日观测": "抖音公开数据·逐日观测",
}
_MESSAGES = {
    "豆包云端转写": "语音识别已连接",  # live connections.asr.message (D18)
    "正在下载公开媒体、豆包转写并由 Flash 阅读抽帧。": (  # profile job.message (D7)
        "正在读公开作品的声音和画面。"
    ),
    **{"上一条没出：" + old: "上一条没出：" + new for old, new in _OLD_SKIP.items()},  # D20
    # 旧代码存下的进度句、跳过原因（已存的任务和场次里还会读到）。
    "正在下载公开媒体，做语音识别并由 AI 分析抽帧。": "正在读公开作品的声音和画面。",
    "正在依据已收到的作品和评论归纳，尚未读到的材料不会计作模型已读。": (
        "正在根据已经读到的作品和评论整理，还没读到的不算在内。"
    ),
    "采集窗口轮转，继续接收同一场直播。": "直播片段自动续接中，这一场照常陪跑。",
    "上一条没出：知识库（含违禁词表）暂时读不到，为安全先不出建议": (
        "上一条没出：建议暂时出不来，我们会尽快处理；弹幕和语音照常记录"
    ),
    # F1 换词前存下的画像任务提示句。
    "完整画像已整理好，已自动保存。": "画像已全部完成，已自动保存。",
    "主页还没有公开作品，已用主页资料和直播信息整理出基础画像；"
    "首次陪跑结束后会用直播内容自动补全。": (
        "主页还没有公开作品，已用主页资料和直播信息整理出基础版画像；"
        "首次陪跑结束后会用直播内容自动补全。"
    ),
}
# field name -> {old exact value: new value}
FIELD_ALIASES = {
    "asr": {"cloud_doubao": "cloud"},  # live capabilities (D16)
    "advice": {"flash_text_context": "ai_text_context"},  # live capabilities (D17)
    "phase": {  # profile job (D8); F1 换词前存下的阶段名
        "Flash 归纳画像": "AI 归纳画像",
        "整理完整画像": "补全画像",
        "基础画像已生成": "基础版画像已生成",
    },
    "message": _MESSAGES,
    "warning": {  # advice warning (D21)
        "模型服务暂时限流，本轮未完成；新内容到达后会再试。": _AI_DOWN + "；现场仍在接收。",
        "模型服务报告额度或计费限制，本轮未完成。": _AI_DOWN + "；现场仍在接收。",
    },
    "limitations": {  # review limitation sentence (list items)
        "无连续视觉理解；混音和ASR不等同于可确认的主播本人讲话。": (
            "无连续视觉理解；混音和语音识别不等同于可确认的主播本人讲话。"
        ),
    },
    "label": {**_DOUYIN_LABELS, "播伴陪跑记录": brand("播伴AI陪跑记录")},  # F4 旧画像来源名
    "source_label": _DOUYIN_LABELS,
    "source_labels": _DOUYIN_LABELS,  # list items, de-duplicated after rewriting
}
# Persona facts store a program-written sentence in ``text`` next to their ``label``; only
# such facts (old label present) get their sentence prefix rewritten.
FACT_PREFIXES = {
    "星图公开城市": ("星图公开城市：", "抖音公开数据显示的城市："),
    "星图内容分类": ("星图内容分类：", "抖音公开数据的内容分类："),
}
# Keys whose value is metadata about which vendor model produced something.
_DROPPED_KEYS = frozenset({"model"})


def _rewrite_field(key: str, item: Any) -> Any:
    table = FIELD_ALIASES[key]
    if isinstance(item, str):
        return table.get(item, item)
    if isinstance(item, list) and any(isinstance(x, str) and x in table for x in item):
        rewritten = [table.get(x, x) if isinstance(x, str) else x for x in item]
        if key == "source_labels":
            rewritten = list(dict.fromkeys(rewritten))
        return rewritten
    return scrub_public(item)


def scrub_public(value: Any) -> Any:
    """Rewrite vendor labels in a JSON-ready payload before it is sent to a browser.

    Touched: a ``source`` string that is a known or vendor-named label; a retired
    program-written string in the one field that held it (``FIELD_ALIASES``); the sentence of
    an old persona fact; a ``model`` key, which is dropped.  Everything else, including any
    viewer, streamer or platform text, is returned unchanged.  Returns the same object when
    nothing changed, to keep hot polling paths cheap.
    """
    if isinstance(value, dict):
        out = None
        for key, item in value.items():
            if key in _DROPPED_KEYS and (item is None or isinstance(item, str)):
                if out is None:
                    out = dict(value)
                out.pop(key, None)
                continue
            if key == "source" and isinstance(item, str):
                new = public_source(item)
            elif key in FIELD_ALIASES:
                new = _rewrite_field(key, item)
            else:
                new = scrub_public(item)
            if new is not item:
                if out is None:
                    out = dict(value)
                out[key] = new
        label = value.get("label")
        text = value.get("text")
        if label in FACT_PREFIXES and isinstance(text, str):
            old, new_prefix = FACT_PREFIXES[label]
            if text.startswith(old):
                if out is None:
                    out = dict(value)
                out["text"] = new_prefix + text[len(old) :]
        return value if out is None else out
    if isinstance(value, list):
        out = None
        for index, item in enumerate(value):
            new = scrub_public(item)
            if new is not item:
                if out is None:
                    out = list(value)
                out[index] = new
        return value if out is None else out
    return value
