"""Read-only adapter for unchanged Kuaishou v1 collection/synthesis."""

import hashlib

from .store import empty


def adapt(analysis, account_id):
    result = empty(account_id)
    mapping = {
        "定位": (1, "tone"),
        "表达风格": (2, "speech_do"),
        "观众兴趣": (3, "topic"),
        "常用话题": (3, "topic"),
    }
    for trait in (analysis or {}).get("traits", []):
        module, slot = mapping.get(trait.get("category"), (3, "topic"))
        text = str(trait.get("text") or "").strip()
        if not text:
            continue
        result["entries"].append(
            {
                "id": "legacy-" + hashlib.sha256(text.encode()).hexdigest()[:16],
                "module": module,
                "slot": slot,
                "value": text[:600],
                "evidence_ids": trait.get("evidence_ids", []),
                "strength": "hint",
                "origin": "model",
                "status": "draft",
            }
        )
    return {
        **result,
        "stage": "deep",
        "analysis_job_id": (analysis or {}).get("analysis_job_id"),
        "evidence_snapshot_id": (analysis or {}).get("evidence_snapshot_id"),
        "read_evidence_ids": (analysis or {}).get("read_evidence_ids", []),
        "citations": (analysis or {}).get("citations", {}),
    }
