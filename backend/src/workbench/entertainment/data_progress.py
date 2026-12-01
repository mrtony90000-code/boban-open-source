"""Pure, versioned view separating collection progress from a published analysis."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

_KINDS = {"work": "works", "comment": "comments", "reply": "replies"}
_ERRORS = {
    "model_envelope_invalid",
    "model_output_json_invalid",
    "model_output_schema_invalid",
    "model_references_invalid",
    "model_duplicate_topic_id",
    "model_output_invalid",
    "model_output_truncated",
    "model_unsupported_count_claim",
    "model_unavailable",
    "model_rejected",
    "model_credential_unavailable",
    "envelope_invalid",
    "output_json_invalid",
    "output_schema_invalid",
    "references_invalid",
    "duplicate_topic_id",
    "output_truncated",
    "public_unavailable",
    "public_timeout",
    "public_page_invalid",
    "empty_or_repeated_cursor",
    "processing_failed",
}


def _integer(value):
    return value if type(value) is int and value >= 0 else None


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC).isoformat() if parsed.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _index(items):
    if items is None or not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
        return None
    result = {}
    for item in items:
        if not isinstance(item, Mapping):
            return None
        key, kind = item.get("id"), item.get("kind")
        if not isinstance(key, str) or not key or not isinstance(kind, str) or kind not in _KINDS:
            return None
        if key in result:
            return None
        result[key] = item
    return result


def _counts(items):
    result = dict.fromkeys(_KINDS.values(), 0)
    for item in items:
        result[_KINDS[item["kind"]]] += 1
    return result


def _recorded_counts(analysis):
    manifest = analysis.get("input_manifest")
    if isinstance(manifest, Mapping) and manifest.get("version") == 1:
        coverage = manifest.get("provided_counts")
    else:
        coverage = analysis.get("input_coverage")
        if analysis.get("coverage_authority") != "program_evidence_ids":
            return None
    if not isinstance(coverage, Mapping):
        return None
    values = {plural: _integer(coverage.get(kind)) for kind, plural in _KINDS.items()}
    return values if all(value is not None for value in values.values()) else None


def _source_items(value):
    if isinstance(value, Mapping):
        if (
            value.get("version") != 1
            or value.get("complete") is not True
            or value.get("scope") != "visible_saved_collection"
        ):
            return None
        return value.get("items")
    return value


def _text_coverage(analysis):
    unknown = {
        "known": False,
        "truncated_fields": None,
        "provided_chars": None,
        "available_chars": None,
    }
    manifest = analysis.get("input_manifest")
    if (
        not isinstance(manifest, Mapping)
        or type(manifest.get("version")) is not int
        or manifest.get("version") != 1
    ):
        return unknown
    items = _index(manifest.get("items"))
    refs = analysis.get("read_evidence_ids")
    if not isinstance(refs, list) or any(not isinstance(ref, str) for ref in refs):
        return unknown
    if not items or len(refs) != len(set(refs)) or set(items) != set(refs):
        return unknown
    permitted = {"text", "transcript", "visual_observation", "expression_observation"}
    available = provided = truncated_count = 0
    for item in items.values():
        fields = item.get("fields")
        if not isinstance(fields, Mapping) or not fields or set(fields) - permitted:
            return unknown
        for details in fields.values():
            if not isinstance(details, Mapping):
                return unknown
            count_all = _integer(details.get("available_chars"))
            count_provided = _integer(details.get("provided_chars"))
            truncated = details.get("truncated")
            if count_all is None or count_provided is None or count_provided > count_all:
                return unknown
            if type(truncated) is not bool or truncated != (count_provided < count_all):
                return unknown
            available += count_all
            provided += count_provided
            truncated_count += int(truncated)
    return {
        "known": True,
        "truncated_fields": truncated_count,
        "provided_chars": provided,
        "available_chars": available,
    }


def _version(item):
    revision = _integer(item.get("revision"))
    if revision is not None:
        return ("revision", revision)
    fingerprint = item.get("content_fingerprint")
    if isinstance(fingerprint, str) and fingerprint:
        return ("fingerprint", fingerprint)
    return None


def _job(job):
    if not job:
        return None
    status = job.get("status")
    if not isinstance(status, str) or status not in {
        "running",
        "partial",
        "complete",
        "failed",
        "paused",
        "cancelled",
    }:
        status = "unknown"
    code = job.get("error")
    code = (
        code if isinstance(code, str) and code in _ERRORS else "processing_failed" if code else None
    )
    message = {
        "running": "正在更新；下方已发布画像仍是上次成功版本。",
        "partial": "本批已结束，仍有资料待补全。",
        "complete": "本次任务已结束；成功画像的范围以其冻结输入为准。",
        "failed": "本次更新未完成，仍展示上次成功画像。",
        "paused": "更新已暂停，已保存资料和上次成功画像保留。",
        "cancelled": "更新已取消，已保存资料和上次成功画像保留。",
        "unknown": "最新任务状态暂不可确认。",
    }[status]
    return {
        "status": status,
        "started_at": _time(job.get("started_at")),
        "finished_at": _time(job.get("finished_at")),
        "error": code,
        "message": message,
    }


def project(
    account: Mapping,
    collection: Mapping | None,
    current_evidence: Sequence,
    published_analysis: Mapping | None,
    frozen_evidence: Sequence | None,
    latest_job: Mapping | None,
    *,
    source_manifest: Sequence | Mapping | None = None,
):
    """Return UI data only; caller owns scope, snapshot loading and write fencing.

    source_manifest must be the complete candidate ID/version manifest at the
    successful analysis, not merely the selected input snapshot.
    """
    collection, analysis = collection or {}, published_analysis or {}
    current, frozen = _index(current_evidence), _index(frozen_evidence)
    refs = analysis.get("read_evidence_ids")
    valid_refs = isinstance(refs, list) and all(isinstance(ref, str) and ref for ref in refs)
    valid_refs = valid_refs and len(refs) == len(set(refs))
    verified = bool(analysis) and valid_refs and frozen is not None and set(refs) == set(frozen)
    input_counts = _counts(frozen.values()) if verified else _recorded_counts(analysis)
    published = None
    if analysis:
        read_count = (
            len(refs) if valid_refs else sum(input_counts.values()) if input_counts else None
        )
        published = {
            "revision": _integer(analysis.get("revision")),
            "created_at": _time(analysis.get("created_at")),
            "source_collection_revision": _integer(analysis.get("source_collection_revision")),
            "input_counts": input_counts,
            "read_count": read_count,
            "snapshot_id": analysis.get("evidence_snapshot_id")
            if isinstance(analysis.get("evidence_snapshot_id"), str)
            else None,
            "known": verified,
            "text_coverage": _text_coverage(analysis),
        }
    latest = _job(latest_job)
    stop = collection.get("index_stop_reason") or (collection.get("index_state") or {}).get(
        "stop_reason"
    )
    stop = (
        stop if isinstance(stop, str) and stop in _ERRORS else "processing_failed" if stop else None
    )
    complete = collection.get("index_complete")
    complete = complete if type(complete) is bool else None
    pages = _integer(collection.get("index_pages"))
    # Legacy 'pages' mixes index/comments/replies; never label it as index pages.
    if complete:
        index_status = "complete"
    elif stop:
        index_status = "failed"
    elif latest and latest["status"] == "running":
        index_status = "running"
    elif current or (collection.get("index_state") or {}).get("attempt_count"):
        index_status = "partial"
    else:
        index_status = "not_started"
    declared = _integer(account.get("declared_works"))
    output = {
        "version": 1,
        "collection": {
            "revision": _integer(collection.get("revision")),
            "updated_at": _time(collection.get("updated_at")),
            "declared_works": declared,
            "declared_works_source": "公开主页声明" if declared is not None else None,
            "declared_works_at": _time(account.get("checked_at")),
            "counts": _counts(current.values())
            if current is not None
            else dict.fromkeys(_KINDS.values()),
            "index": {
                "status": index_status,
                "complete": complete,
                "pages": pages,
                "stop_reason": stop,
            },
        },
        "published_analysis": published,
        "latest_attempt": latest,
        "gap": {"known": False, "unread_counts": None, "added_since_success_counts": None},
    }
    if not analysis and current is not None:
        output["gap"].update(known=True, unread_counts=_counts(current.values()))
        return output
    if current is None or not verified:
        return output
    unread = [item for key, item in current.items() if key not in frozen]
    comparable = True
    for key in set(current) & set(frozen):
        current_version, old_version = _version(current[key]), _version(frozen[key])
        if (
            current[key]["kind"] != frozen[key]["kind"]
            or current_version is None
            or old_version is None
            or current_version[0] != old_version[0]
        ):
            comparable = False
        elif current_version != old_version:
            unread.append(current[key])
    if comparable:
        output["gap"].update(known=True, unread_counts=_counts(unread))
    source = _index(
        _source_items(
            source_manifest if source_manifest is not None else analysis.get("source_manifest")
        )
    )
    if (
        source is not None
        and set(frozen) <= set(source)
        and all(source[key]["kind"] == frozen[key]["kind"] for key in frozen)
    ):
        output["gap"]["added_since_success_counts"] = _counts(
            item for key, item in current.items() if key not in source
        )
    return output
