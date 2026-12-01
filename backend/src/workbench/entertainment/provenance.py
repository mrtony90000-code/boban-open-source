"""Read-only provenance for current input and pre-unification stored documents."""

from .brand import brand


def input_provenance(*records):
    markers = set()
    simulated = False
    pending, visited = list(records), set()
    while pending:
        record = pending.pop()
        if not isinstance(record, dict):
            continue
        if id(record) in visited:
            continue
        visited.add(id(record))
        # Only schema-owned provenance nodes count; arbitrary user/evidence objects do not.
        pending.extend(
            record.get(key) for key in ("profile_snapshot", "plan_snapshot", "session", "coverage")
        )
        for key in ("source", "binding_kind", "mode", "account_mode", "input_mode", "source_mode"):
            value = record.get(key)
            if isinstance(value, str):
                markers.add(value)
        prior = record.get("input_provenance")
        if isinstance(prior, dict):
            if isinstance(prior.get("source"), str):
                markers.add(prior["source"])
            simulated = simulated or prior.get("legacy_simulated") is True
    simulated = simulated or bool(
        markers & {"public_trial", "public_trial_confirmed", "legacy_simulated"}
    )
    if markers & {"user_confirmation", "user_confirmed"}:
        source = "user_confirmed"
    elif simulated:
        source = "legacy_simulated"
    elif markers & {"self", "self_declaration", "self_confirmed", "legacy_self_declared"}:
        source = "legacy_self_declared"
    else:
        source = "legacy_unspecified"
    notice = brand("资料由使用播伴AI的用户提供和确认，不代表平台身份认证、主播本人意见或创作者授权。")
    if source == "legacy_unspecified":
        notice = "历史资料未完整记录确认来源，不能据此认定主播身份、本人意见或创作者授权。"
    if simulated:
        notice += "历史资料含模拟确认内容，不可当作主播本人的真实经历或意愿。"
    return {
        "source": source,
        "legacy_simulated": simulated,
        "creator_authorized": False,
        "notice": notice,
    }


def account_view(account):
    """Old mode fields stay in storage; they are not a current account API contract."""
    from .account_origin import marker

    # a system-pick account says so with ``account_source`` only (old rows: ``trial``).
    return {
        **{
            k: v
            for k, v in account.items()
            if k not in {"mode", "declared_self", "binding_kind", "trial"}
        },
        **marker(account),
        "input_provenance": input_provenance(account),
    }
