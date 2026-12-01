"""Pure parameterized material manifests, with no production policy defaults."""

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

_KINDS = {"work": "works", "comment": "comments", "reply": "replies"}
_FIELDS = {
    "id",
    "kind",
    "revision",
    "work_id",
    "comment_id",
    "root_comment_id",
    "parent_comment_id",
    "text",
    "transcript",
    "visual_observation",
    "expression_observation",
    "content_topics",
    "media_limitations",
    "media_status",
    "asr_status",
    "audio_complete",
    "audio_covered_seconds",
    "duration_seconds",
    "visual_status",
    "created_at",
    "likes",
    "likes_status",
    "likes_missing_reason",
    "likes_source_field",
    "metadata_version",
    "platform_created_at",
    "created_at_status",
    "created_at_source_field",
    "created_at_unit",
    "transcript_merge_note",
    "context_incomplete",
    "context_limitations",
}
_POLICY_FIELDS = {
    "approved",
    "version",
    "max_bytes",
    "measurement",
    "selection_scope",
    "thread_mode",
    "reallocate_unused",
    "strata",
}


def _canonical(value):
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    except (TypeError, ValueError, UnicodeError):
        raise ValueError("sampling_material_not_serializable") from None


def _sequence(value):
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes))


def _ids(value, code):
    if not _sequence(value) or any(not isinstance(x, str) or not x for x in value):
        raise ValueError(code)
    return list(dict.fromkeys(value))


def _counts(items):
    result = dict.fromkeys(_KINDS.values(), 0)
    for item in items:
        result[_KINDS[item["kind"]]] += 1
    return result


def _version(item):
    value = item.get("revision")
    if type(value) is int and value >= 0:
        return ("revision", value)
    value = item.get("content_fingerprint")
    return ("fingerprint", value) if isinstance(value, str) and value else None


def _policy(value):
    if not isinstance(value, Mapping) or value.get("approved") is not True:
        raise ValueError("sampling_policy_required")
    if not _POLICY_FIELDS <= set(value) or set(value) - _POLICY_FIELDS - {"construction"}:
        raise ValueError("sampling_policy_required")
    if not isinstance(value["version"], str) or not value["version"]:
        raise ValueError("sampling_policy_invalid")
    if type(value["max_bytes"]) is not int or value["max_bytes"] < 2:
        raise ValueError("sampling_policy_invalid")
    measurement = value["measurement"]
    if not isinstance(measurement, Mapping) or set(measurement) != {"format", "fields"}:
        raise ValueError("sampling_policy_required")
    if measurement["format"] != "canonical_json_utf8":
        raise ValueError("sampling_measurement_invalid")
    fields = _ids(measurement["fields"], "sampling_measurement_invalid")
    if not {"id", "kind"} <= set(fields) or not set(fields) <= _FIELDS:
        raise ValueError("sampling_measurement_invalid")
    if value["selection_scope"] not in ("all", "unread"):
        raise ValueError("sampling_policy_invalid")
    if value["thread_mode"] not in ("require_context", "available_context", "independent"):
        raise ValueError("sampling_policy_invalid")
    if type(value["reallocate_unused"]) is not bool or not _sequence(value["strata"]):
        raise ValueError("sampling_policy_invalid")
    strata, names = [], set()
    for entry in value["strata"]:
        if not isinstance(entry, Mapping) or set(entry) != {
            "name",
            "kind",
            "ids",
            "budget_bytes",
            "basis_ids",
        }:
            raise ValueError("sampling_policy_required")
        name = entry["name"]
        if not isinstance(name, str) or not name or name in names:
            raise ValueError("sampling_stratum_invalid")
        names.add(name)
        if entry["kind"] not in ("hot", "recent", "time", "change_candidate", "other"):
            raise ValueError("sampling_stratum_invalid")
        if type(entry["budget_bytes"]) is not int or entry["budget_bytes"] < 0:
            raise ValueError("sampling_stratum_invalid")
        ids = _ids(entry["ids"], "sampling_stratum_invalid")
        basis = _ids(entry["basis_ids"], "sampling_stratum_invalid")
        if entry["kind"] == "change_candidate" and not basis:
            raise ValueError("sampling_change_basis_required")
        strata.append({**entry, "ids": ids, "basis_ids": basis})
    if not strata:
        raise ValueError("sampling_policy_required")
    if "construction" in value:
        _construction(value["construction"], names)
    return fields, strata


def _construction(value, names):
    fields = {
        "version",
        "built_at",
        "missing_layers",
        "unknown_time_ids",
        "unknown_likes_ids",
        "unavailable_change_candidate_ids",
        "unavailable_change_basis_ids",
        "parameters",
    }
    if not isinstance(value, Mapping) or set(value) != fields or value.get("version") != 1:
        raise ValueError("sampling_construction_invalid")
    if _date(value["built_at"]) is None:
        raise ValueError("sampling_construction_invalid")
    for key in fields - {"version", "built_at", "parameters"}:
        _ids(value[key], "sampling_construction_invalid")
    if not set(value["missing_layers"]) <= names:
        raise ValueError("sampling_construction_invalid")
    params = value["parameters"]
    if not isinstance(params, Mapping) or set(params) != {
        "recent_days",
        "time_bins",
        "work_budget_bytes",
        "discussion_budget_bytes",
    }:
        raise ValueError("sampling_construction_invalid")
    if any(type(number) is not int or number < 0 for number in params.values()):
        raise ValueError("sampling_construction_invalid")


def _date(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _allocation(total, weights, order):
    if type(total) is not int or total < 0 or not isinstance(weights, Mapping):
        raise ValueError("sampling_budget_invalid")
    if (
        not _sequence(order)
        or any(not isinstance(key, str) for key in order)
        or len(order) != len(set(order))
        or set(order) != set(weights)
    ):
        raise ValueError("sampling_order_invalid")
    if any(type(value) is not int or value < 0 for value in weights.values()) or not sum(
        weights.values()
    ):
        raise ValueError("sampling_weights_invalid")
    denominator = sum(weights.values())
    allocated = {key: total * weights[key] // denominator for key in order}
    remainder_order = sorted(
        order, key=lambda key: (-(total * weights[key] % denominator), order.index(key))
    )
    for key in remainder_order[: total - sum(allocated.values())]:
        allocated[key] += 1
    return allocated


def _round_robin(groups):
    output, position = [], 0
    while any(position < len(group) for group in groups):
        output.extend(group[position] for group in groups if position < len(group))
        position += 1
    return output


def build_policy(
    evidence,
    *,
    approved,
    version,
    max_bytes,
    now_iso,
    measurement_fields,
    selection_scope,
    thread_mode,
    reallocate_unused,
    work_budget_bytes,
    discussion_budget_bytes,
    work_weights,
    work_order,
    discussion_weights,
    discussion_order,
    category_order,
    recent_days,
    time_bins,
    change_candidates,
):
    """Construct an explicit policy; does not read time or grant authorization.

    Every budget, ratio, order and time setting is provided by the caller.
    Discussion candidates rotate across works and roots before taking more of
    the same thread. Change candidates come only from external evidence IDs.
    """
    if approved is not True:
        raise ValueError("sampling_policy_required")
    if type(max_bytes) is not int or max_bytes < 2:
        raise ValueError("sampling_budget_invalid")
    if any(
        type(value) is not int or value < 0
        for value in (work_budget_bytes, discussion_budget_bytes)
    ):
        raise ValueError("sampling_budget_invalid")
    if work_budget_bytes + discussion_budget_bytes > max_bytes:
        raise ValueError("sampling_budget_invalid")
    if (
        type(recent_days) is not int
        or recent_days < 0
        or type(time_bins) is not int
        or time_bins < 1
    ):
        raise ValueError("sampling_time_policy_invalid")
    now = _date(now_iso)
    if now is None:
        raise ValueError("sampling_time_policy_invalid")
    try:
        recent_window = timedelta(days=recent_days)
    except OverflowError:
        raise ValueError("sampling_time_policy_invalid") from None
    if not isinstance(work_weights, Mapping) or set(work_weights) != {
        "hot",
        "recent",
        "time",
        "change_candidate",
    }:
        raise ValueError("sampling_weights_invalid")
    if not isinstance(discussion_weights, Mapping) or set(discussion_weights) != {
        "reply_threads",
        "cross_work_comments",
    }:
        raise ValueError("sampling_weights_invalid")
    if (
        not _sequence(category_order)
        or len(category_order) != 2
        or set(category_order) != {"works", "discussion"}
    ):
        raise ValueError("sampling_order_invalid")
    work_caps = _allocation(work_budget_bytes, work_weights, work_order)
    discussion_caps = _allocation(discussion_budget_bytes, discussion_weights, discussion_order)
    if not _sequence(evidence) or not _sequence(change_candidates):
        raise ValueError("sampling_material_invalid")
    items = {}
    for item in evidence:
        if not isinstance(item, Mapping) or not isinstance(item.get("id"), str) or not item["id"]:
            raise ValueError("sampling_material_invalid")
        if not isinstance(item.get("kind"), str) or item["kind"] not in _KINDS:
            raise ValueError("sampling_material_invalid")
        if item["id"] in items:
            raise ValueError("sampling_duplicate_id")
        items[item["id"]] = item

    def likes_key(key):
        item = items[key]
        value = item.get("likes")
        known = (
            type(value) is int
            and value >= 0
            and item.get("likes_status") not in ("unavailable", "legacy_unverified")
        )
        return (0 if known else 1, -value if known else 0, key)

    works = [key for key, item in items.items() if item["kind"] == "work"]
    dates = {
        key: _date(items[key].get("created_at"))
        if items[key].get("created_at_status") not in ("unavailable", "legacy_unverified")
        else None
        for key in works
    }
    dates = {key: date for key, date in dates.items() if date is not None and date <= now}
    unknown_times = [key for key in works if key not in dates]
    known_likes = [key for key in works if likes_key(key)[0] == 0]
    recent = [key for key in dates if now - dates[key] <= recent_window]
    recent.sort(key=lambda key: (-dates[key].timestamp(), key))
    buckets = {}
    if dates:
        first, last = min(dates.values()), max(dates.values())
        span = (last - first).total_seconds()
        for key, date in dates.items():
            slot = (
                min(time_bins - 1, int((date - first).total_seconds() * time_bins / span))
                if span
                else 0
            )
            buckets.setdefault(slot, []).append(key)
        for bucket in buckets.values():
            bucket.sort(key=lambda key: (dates[key], key))
    across_time = _round_robin([buckets[slot] for slot in sorted(buckets)])
    change_ids, basis_ids, absent_change, absent_basis = [], [], [], []
    for group in change_candidates:
        if not isinstance(group, Mapping) or set(group) != {"ids", "basis_ids"}:
            raise ValueError("sampling_change_basis_required")
        ids = _ids(group["ids"], "sampling_change_basis_required")
        basis = _ids(group["basis_ids"], "sampling_change_basis_required")
        if not ids or not basis:
            raise ValueError("sampling_change_basis_required")
        missing_ids = [key for key in ids if key not in items or items[key]["kind"] != "work"]
        missing_basis = [key for key in basis if key not in items]
        absent_change.extend(missing_ids)
        absent_basis.extend(missing_basis)
        if not missing_basis:
            change_ids.extend(key for key in ids if key not in missing_ids)
            if any(key not in missing_ids for key in ids):
                basis_ids.extend(basis)

    def work_bucket(key):
        value = items[key].get("work_id")
        return value if isinstance(value, str) and value else ""

    reply_works, comment_works = {}, {}
    for key, item in items.items():
        if item["kind"] == "reply":
            root = item.get("root_comment_id")
            root = root if isinstance(root, str) else ""
            reply_works.setdefault(work_bucket(key), {}).setdefault(root, []).append(key)
        elif item["kind"] == "comment":
            comment_works.setdefault(work_bucket(key), []).append(key)
    reply_groups = []
    for work in sorted(reply_works, key=lambda value: (not bool(value), value)):
        roots = reply_works[work]
        reply_groups.append(
            _round_robin([sorted(roots[root], key=likes_key) for root in sorted(roots)])
        )
    reply_ids = _round_robin(reply_groups)
    comment_ids = _round_robin(
        [
            sorted(comment_works[work], key=likes_key)
            for work in sorted(comment_works, key=lambda value: (not bool(value), value))
        ]
    )
    work_layers = {
        "hot": sorted(known_likes, key=likes_key),
        "recent": recent,
        "time": across_time,
        "change_candidate": list(dict.fromkeys(change_ids)),
    }
    discussion_layers = {"reply_threads": reply_ids, "cross_work_comments": comment_ids}
    strata = []
    for category in category_order:
        if category == "works":
            for name in work_order:
                change = name == "change_candidate"
                strata.append(
                    {
                        "name": "work_" + name,
                        "kind": name if not change or work_layers[name] else "other",
                        "ids": work_layers[name],
                        "budget_bytes": work_caps[name],
                        "basis_ids": list(dict.fromkeys(basis_ids)) if change else [],
                    }
                )
        else:
            for name in discussion_order:
                strata.append(
                    {
                        "name": "discussion_" + name,
                        "kind": "other",
                        "ids": discussion_layers[name],
                        "budget_bytes": discussion_caps[name],
                        "basis_ids": [],
                    }
                )
    result = {
        "approved": approved,
        "version": version,
        "max_bytes": max_bytes,
        "measurement": {"format": "canonical_json_utf8", "fields": list(measurement_fields)},
        "selection_scope": selection_scope,
        "thread_mode": thread_mode,
        "reallocate_unused": reallocate_unused,
        "strata": strata,
        "construction": {
            "version": 1,
            "built_at": now.isoformat(),
            "missing_layers": [entry["name"] for entry in strata if not entry["ids"]],
            "unknown_time_ids": unknown_times,
            "unknown_likes_ids": [key for key in works if key not in known_likes],
            "unavailable_change_candidate_ids": list(dict.fromkeys(absent_change)),
            "unavailable_change_basis_ids": list(dict.fromkeys(absent_basis)),
            "parameters": {
                "recent_days": recent_days,
                "time_bins": time_bins,
                "work_budget_bytes": work_budget_bytes,
                "discussion_budget_bytes": discussion_budget_bytes,
            },
        },
    }
    _policy(result)
    return result


def plan(evidence, already_read, policy, source_version):
    """Return selected IDs and audit metadata, never payload text or side effects.

    Byte counts measure only the canonical array of requested material fields.
    The provider must independently serialize and validate its complete request.
    """
    fields, strata = _policy(policy)
    construction = json.loads(_canonical(policy.get("construction", {})))
    if not isinstance(source_version, str) or not source_version:
        raise ValueError("sampling_source_version_required")
    if not _sequence(evidence) or not _sequence(already_read):
        raise ValueError("sampling_material_invalid")
    items, projected, sizes = {}, {}, {}
    for item in evidence:
        if not isinstance(item, Mapping):
            raise ValueError("sampling_material_invalid")
        key, kind = item.get("id"), item.get("kind")
        if not isinstance(key, str) or not key or not isinstance(kind, str) or kind not in _KINDS:
            raise ValueError("sampling_material_invalid")
        if key in items:
            raise ValueError("sampling_duplicate_id")
        items[key] = item
        projected[key] = {field: item[field] for field in fields if field in item}
        sizes[key] = len(_canonical(projected[key]))
    history = {}
    for item in already_read:
        if not isinstance(item, Mapping) or not isinstance(item.get("id"), str) or not item["id"]:
            raise ValueError("sampling_history_invalid")
        if item["id"] in history:
            raise ValueError("sampling_history_invalid")
        history[item["id"]] = _version(item)
    unversioned = [
        key
        for key in items
        if key in history and (_version(items[key]) is None or history[key] is None)
    ]
    read = {
        key
        for key in items
        if key in history
        and _version(items[key]) is not None
        and _version(items[key]) == history[key]
    }
    eligible = [key for key in items if policy["selection_scope"] == "all" or key not in read]
    eligible_set = set(eligible)
    by_comment = {}
    for key, item in items.items():
        value = item.get("comment_id")
        if isinstance(value, str) and value:
            by_comment.setdefault(value, []).append(key)

    def resolve(reference):
        if not isinstance(reference, str) or not reference:
            return None
        if reference in items:
            return reference
        matches = by_comment.get(reference, [])
        return matches[0] if len(matches) == 1 else None

    def context_group(key):
        if items[key]["kind"] != "reply":
            return [key], None, []
        if policy["thread_mode"] == "independent":
            return [key], None, ["independent_material"]
        available = policy["thread_mode"] == "available_context"
        work, expected_root = items[key].get("work_id"), None
        chain, roots, visiting, current, flags = [], [], set(), key, []
        while True:
            if current in visiting:
                return None, "thread_cycle", []
            visiting.add(current)
            item = items[current]
            root_reference = item.get("root_comment_id")
            parent_reference = item.get("parent_comment_id")
            has_references = root_reference is not None or parent_reference is not None
            if not isinstance(work, str) or not work:
                if not available or has_references:
                    return None, "thread_work_unknown", []
                flags.append("work_not_recorded")
            elif item.get("work_id") != work:
                return None, "thread_scope_mismatch", []
            if root_reference is None:
                if not available:
                    return None, "thread_root_unavailable", []
                flags.append("root_not_recorded")
            else:
                root = resolve(root_reference)
                if root is None or items[root]["kind"] != "comment":
                    return None, "thread_root_unavailable", []
                if items[root].get("work_id") != work or (
                    expected_root is not None and root != expected_root
                ):
                    return None, "thread_scope_mismatch", []
                expected_root = root
                roots.append(root)
            chain.append(current)
            if parent_reference is None:
                if available:
                    flags.append("direct_parent_not_recorded")
                break
            parent = resolve(parent_reference)
            if parent is None:
                return None, "thread_parent_unavailable", []
            if items[parent].get("work_id") != work:
                return None, "thread_scope_mismatch", []
            if items[parent]["kind"] == "comment":
                if expected_root is not None and parent != expected_root:
                    return None, "thread_scope_mismatch", []
                roots.append(parent)
                break
            if items[parent]["kind"] != "reply":
                return None, "thread_scope_mismatch", []
            current = parent
        if items[key].get("context_incomplete") is True:
            flags.append("input_context_incomplete")
        return list(dict.fromkeys(roots + list(reversed(chain)))), None, list(dict.fromkeys(flags))

    groups, omissions, contexts, annotations = {}, {}, {}, {}
    for key in items:
        group, error, flags = context_group(key)
        contexts[key] = (group, error, flags)
        if items[key]["kind"] == "reply":
            annotations[key] = {
                "context_incomplete": bool(flags) or bool(error),
                "context_limitations": flags or ([error] if error else []),
            }
            for field, value in annotations[key].items():
                if field in fields:
                    projected[key][field] = value
            sizes[key] = len(_canonical(projected[key]))
        if key not in eligible_set:
            continue
        if error:
            omissions[key] = error
        else:
            groups[key] = group
    if policy["selection_scope"] == "unread":
        omissions.update({key: "already_read" for key in read})

    def byte_count(keys):
        return 2 + sum(sizes[key] for key in keys) + max(0, len(keys) - 1)

    complete_order = list(dict.fromkeys(key for group in groups.values() for key in group))
    all_fit = byte_count(complete_order) <= policy["max_bytes"]
    selected, selected_set, selection_reasons = [], set(), {}
    layer_usage = dict.fromkeys((entry["name"] for entry in strata), 0)
    unknown_candidates, unknown_basis = set(), set()
    disabled = set()
    for entry in strata:
        unknown_candidates.update(key for key in entry["ids"] if key not in items)
        missing_basis = [key for key in entry["basis_ids"] if key not in items]
        unknown_basis.update(missing_basis)
        if entry["kind"] == "change_candidate" and missing_basis:
            disabled.add(entry["name"])

    def add(group, *, candidate, reason, layer=None):
        before = byte_count(selected)
        for key in group:
            if key not in selected_set:
                selected.append(key)
                selected_set.add(key)
                omissions.pop(key, None)
            detail = {
                "reason": reason if key == candidate else "required_thread_context",
                "layer": layer,
                "selected_for": candidate,
            }
            if detail not in selection_reasons.setdefault(key, []):
                selection_reasons[key].append(detail)
        return byte_count(selected) - before

    assigned = {key for entry in strata for key in entry["ids"]}
    if all_fit:
        for key, group in groups.items():
            add(group, candidate=key, reason="all_eligible_fit")
    else:
        for key in eligible_set - assigned:
            omissions.setdefault(key, "no_stratum")

        def visit_layers(*, refill):
            for entry in strata:
                if entry["name"] in disabled:
                    for key in entry["ids"]:
                        if key in groups and key not in selected_set:
                            omissions[key] = "change_basis_unavailable"
                    continue
                for key in entry["ids"]:
                    if key not in groups or key in selected_set:
                        continue
                    group = groups[key]
                    combined = list(dict.fromkeys(selected + group))
                    increment = byte_count(combined) - byte_count(selected)
                    if byte_count(combined) > policy["max_bytes"]:
                        omissions[key] = "request_material_budget"
                    elif (
                        not refill
                        and layer_usage[entry["name"]] + increment > entry["budget_bytes"]
                    ):
                        omissions[key] = "stratum_budget"
                    else:
                        layer_usage[entry["name"]] += add(
                            group,
                            candidate=key,
                            reason="ordered_refill" if refill else "stratum_selection",
                            layer=entry["name"],
                        )

        visit_layers(refill=False)
        if policy["reallocate_unused"]:
            # Builder policies reserve independent work/discussion pools. Fill
            # holes caused by missing dates or duplicate strata inside that
            # same pool before allowing the other category to borrow them.
            # Generic manually supplied policies retain their original refill.
            if construction:
                category_limits = {
                    "works": construction["parameters"]["work_budget_bytes"],
                    "discussion": construction["parameters"]["discussion_budget_bytes"],
                }

                def category(key):
                    return "works" if items[key]["kind"] == "work" else "discussion"

                category_order = list(
                    dict.fromkeys(
                        "works" if entry["name"].startswith("work_") else "discussion"
                        for entry in strata
                    )
                )
                ordered = list(
                    dict.fromkeys(
                        [
                            key
                            for entry in strata
                            if entry["name"] not in disabled
                            for key in entry["ids"]
                        ]
                        + list(groups)
                    )
                )
                for group_name in category_order:
                    for key in ordered:
                        if key not in groups or key in selected_set or category(key) != group_name:
                            continue
                        group = groups[key]
                        combined = list(dict.fromkeys(selected + group))
                        usage = sum(
                            sizes[value] + 1 for value in combined if category(value) == group_name
                        )
                        if (
                            usage <= category_limits[group_name]
                            and byte_count(combined) <= policy["max_bytes"]
                        ):
                            add(group, candidate=key, reason="category_refill")
            visit_layers(refill=True)
            if construction:
                # A category whose remaining groups are too large or invalid
                # may lend the actual remaining space, including to otherwise
                # unranked but still valid material with unknown metadata.
                for key in ordered:
                    if key in groups and key not in selected_set:
                        combined = list(dict.fromkeys(selected + groups[key]))
                        if byte_count(combined) <= policy["max_bytes"]:
                            add(groups[key], candidate=key, reason="cross_category_refill")
    for key in items:
        if key not in selected_set:
            omissions.setdefault(key, "not_selected")
    coverage = []
    for entry in strata:
        available = [key for key in entry["ids"] if key in items]
        coverage.append(
            {
                "name": entry["name"],
                "kind": entry["kind"],
                "basis_ids": entry["basis_ids"],
                "status": "basis_unavailable"
                if entry["name"] in disabled
                else "missing_input"
                if entry["name"] in construction.get("missing_layers", [])
                else "available",
                "candidate_count": len(available),
                "selected_count": sum(key in selected_set for key in available),
                "missing_candidate_ids": [key for key in entry["ids"] if key not in items],
                "allocated_bytes": entry["budget_bytes"],
                "incremental_bytes_used": layer_usage[entry["name"]],
            }
        )
    thread_status = []
    for key in selected:
        if items[key]["kind"] != "reply":
            continue
        if policy["thread_mode"] == "independent":
            status = "independent_material_not_complete_thread"
        elif (
            policy["thread_mode"] == "available_context" and annotations[key]["context_incomplete"]
        ):
            status = "context_incomplete"
        elif items[key].get("parent_comment_id") is None:
            status = "root_context_direct_parent_unknown"
        else:
            status = "declared_context_included"
        thread_status.append(
            {
                "id": key,
                "status": status,
                "missing_reasons": annotations[key]["context_limitations"],
                "provided_context_ids": [
                    ref for ref in contexts[key][0] if ref != key and ref in selected_set
                ],
            }
        )
    policy_hash = hashlib.sha256(_canonical(dict(policy))).hexdigest()
    input_hash = hashlib.sha256(
        _canonical(
            {
                "source_version": source_version,
                "materials": list(projected.values()),
                "selection_metadata": [
                    {
                        field: item.get(field)
                        for field in (
                            "id",
                            "kind",
                            "revision",
                            "content_fingerprint",
                            "work_id",
                            "comment_id",
                            "root_comment_id",
                            "parent_comment_id",
                            "context_incomplete",
                        )
                    }
                    for item in items.values()
                ],
                "already_read_versions": history,
            }
        )
    ).hexdigest()
    return {
        "version": 1,
        "policy_version": policy["version"],
        "source_version": source_version,
        "policy_fingerprint": policy_hash,
        "input_fingerprint": input_hash,
        "mode": "all_admissible_groups_fit" if all_fit else "stratified",
        "all_scope_materials_selected": eligible_set <= selected_set,
        "selected_ids": selected,
        "counts": {
            "available": _counts(items.values()),
            "eligible": _counts(items[key] for key in eligible),
            "selected": _counts(items[key] for key in selected),
            "omitted": _counts(items[key] for key in items if key not in selected_set),
        },
        "selections": [{"id": key, "reasons": selection_reasons[key]} for key in selected],
        "omitted": [
            {"id": key, "reason": omissions[key]} for key in items if key not in selected_set
        ],
        "strata": coverage,
        "reply_context": thread_status,
        "item_annotations": {key: annotations[key] for key in selected if key in annotations},
        "policy_construction": construction,
        "unknown": {
            "candidate_ids": sorted(unknown_candidates),
            "change_basis_ids": sorted(
                unknown_basis | set(construction.get("unavailable_change_basis_ids", []))
            ),
            "history_version_ids": sorted(unversioned),
            "unassigned_ids": [key for key in eligible if key not in assigned],
            "time_ids": construction.get("unknown_time_ids", []),
            "likes_ids": construction.get("unknown_likes_ids", []),
            "missing_layers": construction.get("missing_layers", []),
            "change_candidate_ids": construction.get("unavailable_change_candidate_ids", []),
        },
        "measurement": {
            "format": "canonical_json_utf8_material_array",
            "fields": fields,
            "selected_bytes": byte_count(selected),
            "all_admissible_groups_bytes": byte_count(complete_order),
            "max_bytes": policy["max_bytes"],
            "payload_truncated": False,
            "is_complete_provider_request": False,
            "is_token_or_cost_measurement": False,
            "provider_serialization_check_required": True,
        },
    }
