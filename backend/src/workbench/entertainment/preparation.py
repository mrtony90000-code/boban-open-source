"""Read-only readiness of an explicitly confirmed, account-bound preparation."""

MESSAGES = {
    "ready": "今晚方案已确认，可以开始陪跑。",
    "profile_not_confirmed": "请先在主播画像保存确认，再确认今晚方案。",
    "plan_not_saved": "请先填写并保存今晚方案，再确认。",
    "not_confirmed": "今晚方案已保存，还需在播前准备页确认。",
    "version_changed": "画像或今晚方案已更新，请重新确认。",
    "selection_missing": "没找到当前账号的这份今晚方案，请重新确认。",
}


def preparation_state(account_id, profile, plan, sessions, selected_id=None):
    profile_revision = (
        (profile or {}).get("revision") if (profile or {}).get("persona_revision") else None
    )
    plan_revision = (plan or {}).get("revision")
    state = {
        "account_id": account_id,
        "status": "missing",
        "reason": "not_confirmed",
        "ready_session_id": None,
        "profile_revision": profile_revision,
        "plan_revision": plan_revision,
    }
    scoped = [s for s in sessions if s.get("account_id") == account_id]
    selected = [s for s in scoped if not selected_id or s.get("id") == selected_id]
    matching = [
        s
        for s in selected
        if profile_revision
        and plan_revision
        and isinstance(s.get("profile_snapshot"), dict)
        and isinstance(s.get("plan_snapshot"), dict)
        and s["profile_snapshot"].get("revision") == profile_revision
        and s["plan_snapshot"].get("revision") == plan_revision
    ]
    prepared = matching[-1] if matching else None
    if not profile_revision:
        state["reason"] = "profile_not_confirmed"
    elif not plan_revision or not str((plan or {}).get("tonight") or "").strip():
        state["reason"] = "plan_not_saved"
        prepared = None
    elif prepared:
        state.update(status="ready", reason="ready", ready_session_id=prepared["id"])
    elif selected:
        state.update(status="stale", reason="version_changed")
    elif selected_id:
        state["reason"] = "selection_missing"
    state["message"] = MESSAGES[state["reason"]]
    return state, prepared
