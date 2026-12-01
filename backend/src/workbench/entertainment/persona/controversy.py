"""Evidence-bound risk hypotheses; only a separate manual action makes a taboo."""

import hashlib
import json
from collections import Counter

from .schema import NUMBER_CLAIM, unknown_placeholder


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def prepare(proposals, context, account, evidence, private_pattern):
    provided = {e["id"]: e for e in context["materials"]}
    original = {e["id"]: e for e in evidence}
    result, dropped = [], []
    for proposal in proposals:
        topic, boundary = proposal.get("topic", "").strip(), proposal.get("boundary", "").strip()
        supports, seen, reason = [], set(), None
        if (
            not topic
            or not boundary
            or NUMBER_CLAIM.search(topic + boundary)
            or private_pattern.search(topic + boundary)
            or unknown_placeholder(boundary)
        ):
            reason = "controversy_invalid_claim"
        for item in proposal.get("supports", []):
            ref, quote = item.get("evidence_id"), item.get("quote", "")
            material, source = provided.get(ref, {}), original.get(ref, {})
            if ref in seen or not quote.strip():
                reason = reason or "controversy_duplicate_or_empty_quote"
            if (
                material.get("kind") not in {"comment", "reply"}
                or material.get("by_author") is not False
                or not source.get("commenter")
            ):
                reason = reason or "controversy_not_verified_audience"
            if quote not in material.get("text", ""):
                reason = reason or "controversy_quote_not_provided"
            seen.add(ref)
            supports.append(
                {
                    "evidence_id": ref,
                    "source_evidence_id": ref,
                    "quote": quote,
                    "source_revision": source.get("revision"),
                    "commenter": source.get("commenter"),
                }
            )
        if len(seen) < 2:
            reason = reason or "controversy_insufficient_comments"
        if reason:
            dropped.append({"slot": "controversy_candidate", "reason": reason})
            continue
        fingerprint = digest(
            {
                "account_id": account.get("id"),
                "topic": topic,
                "boundary": boundary,
                "supports": supports,
            }
        )
        candidate = {
            "id": "risk-" + fingerprint[:24],
            "topic": topic,
            "boundary": boundary,
            "supports": supports,
            "evidence_ids": [x["evidence_id"] for x in supports],
            "evidence_fingerprint": fingerprint,
            "origin": "model",
            "strength": "hint",
            "status": "draft",
        }
        if candidate["id"] not in {c["id"] for c in result}:
            result.append(candidate)
    return result, dropped


def audited(candidates, audits, private_pattern):
    known = {c["id"]: c for c in candidates}
    seen, results, dropped = set(), [], []
    counts = Counter(a.get("candidate_id") for a in audits)
    for audit in audits:
        key = audit.get("candidate_id")
        candidate = known.get(key)
        if (
            counts[key] != 1
            or key in seen
            or not candidate
            or audit.get("evidence_fingerprint") != candidate["evidence_fingerprint"]
        ):
            dropped.append(
                {"slot": "controversy_candidate", "reason": "controversy_audit_binding_invalid"}
            )
            continue
        seen.add(key)
        reason = audit.get("reason", "").strip()
        if (
            audit.get("verdict") != "supported"
            or not reason
            or NUMBER_CLAIM.search(reason)
            or private_pattern.search(reason)
        ):
            dropped.append({"slot": "controversy_candidate", "reason": "controversy_not_supported"})
            continue
        results.append({**candidate, "assessment": {"verdict": "supported", "reason": reason}})
    return results, dropped


def accept(persona, entries, accepted_ids):
    """Read candidate content only from the current scoped document, never the request."""
    candidates = [{**candidate} for candidate in persona.get("controversy_candidates", [])]
    byid = {c["id"]: c for c in candidates}
    for key in dict.fromkeys(accepted_ids):
        candidate = byid.get(key)
        if not candidate:
            raise ValueError("persona_controversy_candidate_not_found")
        source = candidate.get("source") or {}
        expected = {
            "account_id": persona.get("account_id"),
            "analysis_job_id": persona.get("analysis_job_id"),
            "evidence_snapshot_id": persona.get("evidence_snapshot_id"),
            "source_collection_revision": persona.get("source_collection_revision"),
            "input_fingerprint": (persona.get("input_manifest") or {}).get("input_fingerprint"),
        }
        if source != expected or not expected["account_id"] or not expected["evidence_snapshot_id"]:
            raise ValueError("persona_controversy_candidate_stale")
        if (candidate.get("assessment") or {}).get("verdict") != "supported":
            raise ValueError("persona_controversy_candidate_unverified")
        supports = candidate.get("supports") or []
        if len({s.get("source_evidence_id") for s in supports}) < 2:
            raise ValueError("persona_controversy_candidate_unverified")
        fingerprint = digest(
            {
                "account_id": persona["account_id"],
                "topic": candidate["topic"],
                "boundary": candidate["boundary"],
                "supports": [
                    {**support, "evidence_id": support["source_evidence_id"]}
                    for support in supports
                ],
            }
        )
        if (
            fingerprint != candidate.get("evidence_fingerprint")
            or key != "risk-" + fingerprint[:24]
        ):
            raise ValueError("persona_controversy_candidate_unverified")
        for support in supports:
            cited = (persona.get("citations") or {}).get(support["evidence_id"], {})
            if (
                cited.get("kind") not in {"comment", "reply"}
                or cited.get("by_author") is not False
                or not support.get("commenter")
                or not support.get("quote")
                or support["quote"] not in cited.get("text", "")
            ):
                raise ValueError("persona_controversy_candidate_unverified")
        entry_id = "accepted-" + key
        existing = next((e for e in entries if e["id"] == entry_id), None)
        if candidate.get("status") == "accepted":
            if not existing or existing.get("origin") != "streamer":
                raise ValueError("persona_controversy_candidate_unverified")
            continue
        if existing:
            raise ValueError("persona_controversy_candidate_conflict")
        entries.append(
            {
                "id": entry_id,
                "module": 3,
                "slot": "controversy_boundary",
                "value": candidate["boundary"],
                "evidence_ids": candidate["evidence_ids"],
                "origin": "streamer",
                "strength": "hint",
                "status": "confirmed",
            }
        )
        candidate["status"] = "accepted"
    return candidates
