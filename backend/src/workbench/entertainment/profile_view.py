"""Coverage comes from supplied evidence IDs, never a model's prose arithmetic."""

import re

# Unsupported dataset-count claims are not copied into current profile prose.
_COUNT = re.compile(
    r"\d+\s*(?:条|个|份|段|篇|张)|"
    r"(?:[零〇一二三四五六七八九十百千万两]+)\s*"
    r"(?:条|个|份|段|篇|张)\s*(?:可见|公开|真实|主|本次|已读|提供的|相关|该)*"
    r"(?:作品|视频|评论|回复|素材|样本|证据|画面|转写|内容)|\d+(?:\.\d+)?\s*[%％]"
)


def count_coverage(items):
    return {
        kind: sum(item.get("kind") == kind for item in items)
        for kind in ("work", "comment", "reply")
    }


def has_count_claim(value):
    if isinstance(value, str):
        return bool(_COUNT.search(value))
    if isinstance(value, list):
        return any(has_count_claim(item) for item in value)
    if isinstance(value, dict):
        return any(
            has_count_claim(item)
            for key, item in value.items()
            if key not in ("id", "evidence_ids")
        )
    return False


def current_analysis(analysis, items):
    if not analysis:
        return None
    if analysis.get("schema_version") == 2:
        # v2 portraits are program-validated at synthesis time (citations, numbers).
        result = dict(analysis)
        result["topics"] = [
            {
                **t,
                "evidence_snapshot_status": "available"
                if t.get("evidence_snapshot_id")
                else "unavailable_legacy",
            }
            for t in result.get("topics", [])
        ]
        return result
    ids = set(analysis.get("read_evidence_ids", []))
    coverage = analysis.get("input_coverage") or count_coverage(
        [e for e in items if e["id"] in ids]
    )
    result = dict(analysis)
    result["summary"] = (
        f"本版输入包含 {coverage.get('work', 0)} 条作品材料、"
        f"{coverage.get('comment', 0)} 条主评论、{coverage.get('reply', 0)} 条回复。"
        "以下仅为所提供样本内的观察，不代表全量内容或全部粉丝。"
    )
    result["input_coverage"] = coverage
    result["coverage_authority"] = "program_evidence_ids"
    result["coverage_corrected"] = analysis.get("coverage_authority") != "program_evidence_ids"
    result["traits"] = [t for t in result.get("traits", []) if not has_count_claim(t)]
    result["topics"] = [
        {
            **t,
            "evidence_snapshot_status": "available"
            if t.get("evidence_snapshot_id")
            else "unavailable_legacy",
        }
        for t in result.get("topics", [])
        if not has_count_claim(t)
    ]
    result["unknowns"] = [x for x in result.get("unknowns", []) if not has_count_claim(x)]
    notice = "样本覆盖量以程序统计为准；评论不代表全部粉丝。"
    if notice not in result["unknowns"]:
        result["unknowns"].append(notice)
    return result


def analysis_state(account_id, job, analysis):
    """Only this job's real, displayable evidence-backed output may unlock navigation."""
    job = job or {}
    analysis = analysis or {}
    bound = bool(job.get("id")) and (
        job.get("account_id") == account_id
        and analysis.get("account_id") == account_id
        and analysis.get("analysis_job_id") == job["id"]
    )

    def visible_text(value):
        return isinstance(value, str) and bool(value.strip())

    content = any(visible_text(item.get("text")) for item in analysis.get("traits", [])) or any(
        visible_text(item.get("title")) for item in analysis.get("topics", [])
    )
    v2 = analysis.get("schema_version") == 3
    if v2:
        content = any(
            visible_text(e.get("value")) and not e.get("id", "").startswith("system-")
            for e in analysis.get("entries", [])
        )
    ready = bool(
        job.get("status") in {"running", "partial", "complete"}
        and bound
        and content
        and (v2 or analysis.get("read_evidence_ids"))
        and analysis.get("evidence_snapshot_id")
    )
    return {
        "account_id": account_id,
        "job_id": job.get("id"),
        "status": job.get("status", "not_started"),
        "phase": job.get("phase"),
        "stage": job.get("stage"),
        "portrait_stage": analysis.get("stage") if v2 else None,
        "ready": ready,
        "no_content": job.get("status") in {"complete", "partial"} and not ready,
    }
