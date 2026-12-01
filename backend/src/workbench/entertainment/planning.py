"""Structural program roles and exact input binding for generated preparation text."""

import hashlib
import json
from copy import deepcopy

ROLE_TITLES = {
    "welcome": "欢迎暖场",
    "chat": "聊天互动",
    "topic": "话题延展",
    "performance": "才艺展示",
    "closing": "感谢收尾",
}
PLAN_INPUTS = (
    "has_talent",
    "talents",
    "other_talent",
    "tonight",
    "boundaries",
    "tone",
    "topic_ids",
    "topics_snapshot",
    "segments",
    "review_focuses",
)


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


def plan_inputs(plan):
    result = {key: plan.get(key) for key in PLAN_INPUTS}
    if plan.get("prelive_context") is not None:
        result["prelive_context"] = deepcopy(plan["prelive_context"])
    if plan.get("tonight_provenance") is not None:
        result["tonight_provenance"] = plan["tonight_provenance"]
    # Legacy plans had no review field: preserve their existing opening fingerprint.
    if not result.get("review_focuses"):
        result.pop("review_focuses", None)
    if isinstance(result.get("topics_snapshot"), list):
        result["topics_snapshot"] = [
            {key: value for key, value in topic.items() if key != "evidence_snapshot_status"}
            for topic in result["topics_snapshot"]
        ]
    return result


def persona_inputs(persona):
    from .persona.projections import for_prelive

    return {
        "persona_revision": (persona or {}).get("persona_revision"),
        "persona_card": for_prelive(persona),
    }


def normalize_segments(items, *, has_talent):
    """Titles are derived from roles, never free text masquerading as a chat role.

    Legacy canonical titles can be mapped exactly. Unknown legacy titles require
    an explicit role selection; no word list tries to infer their semantics.
    """
    if not items:
        raise ValueError("segments_required")
    title_roles = {title: role for role, title in ROLE_TITLES.items()}
    result = []
    for item in items:
        role = item.get("role") or title_roles.get(item.get("title"))
        if role not in ROLE_TITLES:
            raise ValueError("segment_role_required")
        if role == "performance" and not has_talent:
            raise ValueError("performance_requires_talent")
        if item.get("title") not in (None, "", ROLE_TITLES[role]):
            raise ValueError("segment_title_role_mismatch")
        result.append({"role": role, "title": ROLE_TITLES[role], "minutes": item["minutes"]})
    return result


def opening_binding(profile, plan):
    return {
        "persona_revision": profile["revision"],
        "profile_fingerprint": fingerprint(persona_inputs(profile)),
        "plan_input_revision": plan["revision"],
        "plan_fingerprint": fingerprint(plan_inputs(plan)),
    }


def opening_valid(opening, profile, plan):
    if not opening or not profile:
        return False
    binding = opening.get("input_binding") or {}
    return (
        binding.get("persona_revision") == profile.get("revision")
        and binding.get("profile_fingerprint") == fingerprint(persona_inputs(profile))
        and binding.get("plan_fingerprint") == fingerprint(plan_inputs(plan))
    )


def project_plan(plan, profile):
    result = dict(plan)
    result["topics_snapshot"] = [
        {
            **topic,
            "evidence_snapshot_status": "available"
            if topic.get("evidence_snapshot_id")
            else "unavailable_legacy",
        }
        for topic in plan.get("topics_snapshot", [])
    ]
    try:
        result["segments"] = normalize_segments(
            plan.get("segments") or [], has_talent=plan.get("has_talent", False)
        )
        result["segments_valid"] = True
    except ValueError:
        result["segments_valid"] = False
    opening = plan.get("opening")
    result["opening_valid"] = opening_valid(opening, profile, result)
    if opening and not result["opening_valid"]:
        result["opening"] = None
        result["opening_state"] = "invalidated_inputs"
    elif opening:
        result["opening_state"] = "ready"
    else:
        result["opening_state"] = plan.get("opening_state", "not_generated")
    return result


def effective_prelive_context(plan):
    """Only current V2 field applicability is supplied to downstream models."""
    context = plan.get("prelive_context") or {}
    if not isinstance(context, dict):
        return None
    if context.get("version") != 2 or context.get("status") != "active":
        return None
    scope = context.get("preparation_scope_id")
    sources = context.get("origin_sources") or {}
    origins = context.get("field_origins") or {}
    if not isinstance(sources, dict) or not isinstance(origins, dict):
        return None
    fields = {}
    for name, entry in origins.items():
        if not isinstance(entry, dict):
            continue
        if name not in {
            "tonight",
            "boundaries",
            "has_talent",
            "talents",
            "other_talent",
            "tone",
            "segments",
            "topic_ids",
            "review_focuses",
        }:
            continue
        expected = hashlib.sha256(
            json.dumps(
                plan.get(name),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode()
        ).hexdigest()
        applicability = entry.get("applicability") or {}
        refs = entry.get("source_ids") or []
        if not isinstance(applicability, dict) or not isinstance(refs, list):
            continue
        if (
            not scope
            or entry.get("value_fingerprint") != expected
            or applicability.get("preparation_scope_id") != scope
            or not applicability.get("confirmed_at")
            or not refs
            or any(ref not in sources for ref in refs)
        ):
            continue
        fields[name] = {
            "value": deepcopy(plan.get(name)),
            "confirmed_at": applicability["confirmed_at"],
            "sources": [deepcopy(sources[ref]) for ref in refs],
        }
    return (
        {
            "version": 2,
            "preparation_scope_id": scope,
            "fields": fields,
            "notice": (
                "仅本次经用户确认的计划或自述，不证明现场已发生、平台身份或才艺能力；"
                "来源原始时间不因再次确认改变。"
            ),
        }
        if fields
        else None
    )


def model_plan(plan):
    result = dict(plan)
    result.pop("prelive_context", None)
    effective = effective_prelive_context(plan)
    if effective is not None:
        result["prelive_context"] = effective
    return result


SOOTHE_GUIDE_FACTOR = 2  # a tired streamer gets half as many follow/gift asks


def _clock_offset(clock, started_at):
    """Minutes after started_at of a "22:00"/"10点"/"10点半" clock (Asia/Shanghai), or None."""
    import re
    from datetime import datetime, timedelta, timezone

    if not clock or not started_at:
        return None
    match = re.search(r"(\d{1,2})\s*(?:[:：点])\s*(\d{1,2}|半)?", str(clock))
    if not match:
        return None
    hour = int(match.group(1))
    minute = 30 if match.group(2) == "半" else int(match.group(2) or 0)
    if hour > 23 or minute > 59:
        return None
    try:
        start = datetime.fromisoformat(started_at).astimezone(timezone(timedelta(hours=8)))
    except (TypeError, ValueError):
        return None
    best = None
    for candidate_hour in {hour, (hour + 12) % 24} if hour < 12 else {hour}:
        target = start.replace(hour=candidate_hour, minute=minute, second=0, microsecond=0)
        if target < start - timedelta(minutes=30):
            target += timedelta(days=1)
        offset = (target - start).total_seconds() / 60
        if best is None or offset < best:
            best = offset
    return best


def live_plan_view(plan_snapshot, elapsed_seconds, *, started_at=None):
    """What live advice needs from a confirmed prelive-ops plan right now; None without one."""
    session_plan = (plan_snapshot or {}).get("session_plan")
    if not isinstance(session_plan, dict) or session_plan.get("status") != "confirmed":
        return None
    plan = session_plan.get("plan")
    if not isinstance(plan, dict):
        return None
    minute = max(0.0, float(elapsed_seconds or 0) / 60)
    rhythm = plan.get("rhythm") or []
    current_index = next(
        (i for i, r in enumerate(rhythm) if r.get("start_min", 0) <= minute < r.get("end_min", 0)),
        None,
    )
    current = rhythm[current_index] if current_index is not None else None
    reminders = plan.get("reminders") or {}
    nodes = []
    for index, node in enumerate(reminders.get("nodes") or []):
        at = _clock_offset(node.get("clock"), started_at)
        at = node.get("at_min", 0) if at is None else at
        nodes.append(
            {
                **node,
                "id": f"node-{index}",
                "ref": f"reminders.nodes[{index}]",
                "at_min": round(at, 1),
            }
        )
    upcoming = sorted((n for n in nodes if n["at_min"] >= minute), key=lambda n: n["at_min"])
    following = next((r for r in rhythm if r.get("start_min", 0) > minute), None)
    return {
        "elapsed_minutes": round(minute, 1),
        "current_segment": {
            **{
                k: current.get(k)
                for k in ("title", "role", "goal", "actions", "start_min", "end_min")
            },
            "ref": f"rhythm[{current_index}]",
        }
        if current
        else None,
        "next_segment": {k: following.get(k) for k in ("title", "role", "start_min")}
        if following
        else None,
        "next_node": upcoming[0] if upcoming else None,
        "nodes": nodes,
        "goal": plan.get("goal") or (session_plan.get("slots") or {}).get("goal"),
        "mindset_mode": (plan.get("mindset") or {}).get("mode", "steady"),
        "mindset_advice": (plan.get("mindset") or {}).get("advice") or [],
        "taboos": list(reminders.get("taboos") or []),
        "key_users": [
            {**user, "ref": f"reminders.key_users[{i}]"}
            for i, user in enumerate(reminders.get("key_users") or [])
        ],
        "scripts": plan.get("scripts") or {},
    }


PLAN_REF_LABELS = {
    "rhythm": "节奏表",
    "reminders.nodes": "提醒节点",
    "reminders.key_users": "重点用户",
    "reminders.taboos": "禁聊话题",
    "mindset": "心态建议",
}


def plan_ref_label(ref, view=None):
    """'rhythm[1]' → '节奏表·PK'; used for "依据：方案的哪一块" on live cards."""
    if not ref:
        return None
    base = ref.split("[")[0]
    label = PLAN_REF_LABELS.get(base, "今晚方案")
    if view and base == "rhythm" and view.get("current_segment"):
        return f"{label}·{view['current_segment'].get('title')}"
    if view and base == "reminders.nodes":
        node = next((n for n in view.get("nodes", []) if n.get("ref") == ref), None)
        if node:
            return f"{label}·{node.get('text')}"
    return label


def model_plan_view(view):
    """The compact part of live_plan_view the advice model reads."""
    if not view:
        return None
    return {
        k: view[k]
        for k in (
            "elapsed_minutes",
            "current_segment",
            "next_segment",
            "next_node",
            "goal",
            "mindset_mode",
            "mindset_advice",
            "taboos",
        )
    } | {"key_users": [u.get("nickname") for u in view["key_users"]]}
