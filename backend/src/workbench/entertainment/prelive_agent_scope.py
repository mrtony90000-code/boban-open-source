"""Shared account ownership and preparation scope for the V2 assistant.

Every method uses the caller's fixed lease and SQLite transaction. Read paths
never allocate a cycle; saved preparations continue through the existing
ready/live cycle consumers.
"""

import json
from copy import deepcopy

from .planning import opening_valid
from .prelive_agent import PLAN_FIELDS, AgentError, digest
from .prelive_agent_controller import SESSION_KIND, read_document, write_document
from .prelive_dialogue_controller import (
    CONTROL_KIND,
    CYCLE_KIND,
    claim_assistance,
    release_assistance,
)
from .store import now
from .workspace_reset import check_lease

ACTIVE_LIVE = {"starting", "connecting", "running", "reconnecting", "stopping"}
HISTORICAL = {"used", "superseded"}


class PreliveAgentScope:
    def __init__(self, store, settings):
        self.store, self.settings = store, settings
        self.retire_stale_idle = None

    def _check(self, owner, lease):
        check_lease(self.store, lease)
        if lease.owner != owner:
            raise AgentError("agent_scope_changed")

    def _state(self, db, owner, key, lease):
        self._check(owner, lease)
        account = read_document(db, owner, "account", key)
        if not account:
            raise AgentError("account_not_found", status=404)
        plan = read_document(db, owner, "plan", key)
        raw_context = (plan or {}).get("prelive_context")
        context = raw_context if isinstance(raw_context, dict) else {}
        scope_id = context.get("preparation_scope_id")
        cycle = read_document(db, owner, CYCLE_KIND, scope_id) if scope_id else None
        valid = (raw_context is None or raw_context == {}) or bool(
            context.get("version") == 2
            and cycle
            and (cycle.get("account_id"), cycle.get("owner_epoch")) == (key, lease.epoch)
        )
        if (
            valid
            and cycle
            and context.get("status") == "superseded"
            and cycle.get("status") in {"draft", "confirmed", "ready"}
            and not cycle.get("used_live_session_id")
            and not context.get("used_live_session_id")
        ):
            # Manual plan saves invalidate the context, while its audit cycle stays
            # immutable. Project that invalidation without mutating on GET.
            cycle = {**cycle, "status": "superseded", "manual_reconfirmation_required": True}
        table = db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='live_sessions'"
        ).fetchone()
        active = []
        if table:
            for row in db.execute(
                "SELECT payload FROM live_sessions WHERE owner=? AND account_id=?",
                (owner, key),
            ):
                value = json.loads(row[0])
                if value.get("status") in ACTIVE_LIVE:
                    active.append(value)
        return plan, context, cycle, valid, active, bool(table)

    def state_loader(self, db, owner, key, lease):
        plan, context, cycle, valid, active, known_live = self._state(db, owner, key, lease)
        profile = read_document(db, owner, "persona", key)
        live = {
            "state": "active" if active else "inactive" if known_live else "unknown",
            "session_id": active[-1]["id"] if active else None,
            "scope_id": (
                ((active[-1].get("plan_snapshot") or {}).get("prelive_context") or {}).get(
                    "preparation_scope_id"
                )
                if active
                else None
            ),
            "read_only": True if active else False if known_live else None,
        }
        _state, prepared = self.store.preparation_in_transaction(db, owner, key)
        missing = []
        if not profile or not profile.get("persona_revision"):
            missing.append("profile_not_confirmed")
        if not plan or not plan.get("revision") or not str(plan.get("tonight", "")).strip():
            missing.append("plan_not_saved")
        if plan and (
            str(plan.get("opening_state", "")).startswith("invalidated")
            or (plan.get("opening") and not opening_valid(plan["opening"], profile, plan))
        ):
            missing.append("opening_inputs_changed")
        if not valid:
            missing.append("prelive_scope_unknown")
        scope_status = (
            cycle.get("status", "unknown")
            if cycle and valid
            else ("draft" if valid and known_live and not active else "unknown")
        )
        if scope_status in HISTORICAL:
            missing.append("prelive_scope_consumed")
        if cycle and cycle.get("manual_reconfirmation_required") and not active:
            missing.append("prelive_manual_reconfirmation_required")
        ready = bool(prepared and not missing and not active)
        return {
            "cycle": deepcopy(cycle)
            if cycle and valid
            else {
                "id": None,
                "status": scope_status,
                "account_id": key,
                "owner_epoch": lease.epoch,
            },
            "preparation": {
                "state": "ready"
                if ready
                else "unknown"
                if not valid or not known_live
                else "stale"
                if scope_status in HISTORICAL
                else "missing"
                if missing
                else "waiting",
                "missing": missing,
                "profile_revision": (profile or {}).get("revision"),
                "plan_revision": (plan or {}).get("revision"),
                "ready_session_id": prepared["id"] if ready else None,
                "scope_id": context.get("preparation_scope_id"),
                "scope_status": scope_status,
            },
            "live": live,
        }

    def scope_guard(self, db, owner, key, lease, session, stage, bundle=None):
        plan, context, current, valid, active, known_live = self._state(db, owner, key, lease)
        if stage in {"create", "message", "resume", "reserve"} and not (
            self.settings.get("external_ai_enabled", False)
            and self.settings.get("prelive_agent_enabled", False)
        ):
            raise AgentError("agent_disabled")
        if not known_live or not valid:
            raise AgentError("agent_scope_changed")
        scope = deepcopy(session["scope"])
        mode = session.get("mode")
        manual_current = bool(current and current.get("manual_reconfirmation_required"))
        if mode == "reconfirm" and (
            active or (current and current.get("status") in HISTORICAL and not manual_current)
        ):
            raise AgentError("agent_readonly_scope", "请明确选择准备下一场。")
        if stage == "create":
            if mode == "current":
                if manual_current:
                    raise AgentError(
                        "agent_manual_reconfirmation_required",
                        "今晚方案已手动修改，请再确认一遍。",
                    )
                if active or (current and current.get("status") in HISTORICAL):
                    raise AgentError("agent_readonly_scope", "请明确选择准备新一场。")
                if current:
                    scope.update(
                        preparation_scope_id=current["id"],
                        anchored_at=context.get("anchored_at") or scope["anchored_at"],
                        timezone=context.get("timezone") or scope.get("timezone"),
                    )
                scope["requires_reconfirmation"] = bool(
                    current and current.get("status") == "draft"
                )
            elif mode in {"next", "reconfirm"}:
                scope["requires_reconfirmation"] = True
            else:
                raise AgentError("agent_scope_changed")
            return scope
        selected = read_document(db, owner, CYCLE_KIND, scope["preparation_scope_id"])
        if selected:
            if (selected.get("account_id"), selected.get("owner_epoch")) != (key, lease.epoch):
                raise AgentError("agent_scope_changed")
            if (
                selected.get("status") in HISTORICAL
                or (current and current.get("id") != selected.get("id"))
                or (
                    current
                    and current.get("id") == selected.get("id")
                    and current.get("status") in HISTORICAL
                )
            ):
                raise AgentError("agent_scope_historical")
        elif mode == "current" and current:
            raise AgentError("agent_scope_changed")
        if active and mode != "next":
            raise AgentError("agent_readonly_scope")
        if (
            bundle
            and scope.get("requires_reconfirmation")
            and (bundle.get("plan_patch") or bundle.get("opening") is not None)
            and not set(PLAN_FIELDS).issubset(bundle.get("plan_patch", {}))
        ):
            raise AgentError("agent_full_plan_confirmation_required", status=422)
        return scope

    def claim(self, db, owner, key, lease, session_id, plan_id):
        self._check(owner, lease)
        if self.retire_stale_idle is not None:
            self.retire_stale_idle(db, owner, key, lease)
        return claim_assistance(db, owner, key, lease.epoch, plan_id, "agent_v2", session_id)

    def release(self, db, owner, key, lease, session_id):
        self._check(owner, lease)
        return release_assistance(db, owner, key, lease.epoch, "agent_v2", session_id)

    def cycle_committer(self, db, owner, key, lease, *, bundle, saved_profile, saved_plan):
        self._check(owner, lease)
        if not bundle.get("plan_patch") and bundle.get("opening") is None:
            return self.state_loader(db, owner, key, lease)["preparation"]
        control = read_document(db, owner, CONTROL_KIND, key) or {}
        if (control.get("owner_epoch"), control.get("holder_kind")) != (lease.epoch, "agent_v2"):
            raise AgentError("preparation_assistance_busy")
        session = read_document(db, owner, SESSION_KIND, control.get("holder_id"))
        if not session or session.get("scope") != bundle["scope"]:
            raise AgentError("agent_scope_changed")
        # The controller already checked scope before the business adapter wrote.
        # Here the selected plan has changed but the old context is still intact.
        plan = read_document(db, owner, "plan", key)
        if not plan:
            raise AgentError("agent_commit_adapter_invalid")
        scope, old = bundle["scope"], plan.get("prelive_context") or {}
        if not isinstance(old, dict):
            raise AgentError("agent_scope_changed")
        fields, origins = {}, {}
        for field, item in (old.get("field_origins") or {}).items():
            if (
                isinstance(item, dict)
                and field in PLAN_FIELDS
                and item.get("value_fingerprint") == digest(plan.get(field))
            ):
                refs = item.get("source_ids") or []
                if all(ref in (old.get("origin_sources") or {}) for ref in refs):
                    fields[field] = deepcopy(item)
                    origins.update({ref: deepcopy(old["origin_sources"][ref]) for ref in refs})
        for item in bundle["items"]:
            if item["target"] != "plan":
                continue
            refs = []
            for ref in item["source_ids"]:
                source = deepcopy(bundle["sources"][ref])
                identifier = "origin-" + digest(source)
                origins[identifier] = source
                refs.append(identifier)
            fields[item["field"]] = {
                "value_fingerprint": digest(item["value"]),
                "source_ids": refs,
                "applicability": {
                    "preparation_scope_id": scope["preparation_scope_id"],
                    "confirmed_at": now(),
                },
            }
        metadata = {
            "version": 2,
            "status": "active",
            "source": "prelive_agent_v2",
            "agent_session_id": session["id"],
            **deepcopy(scope),
            "confirmed_at": now(),
            "used_live_session_id": None,
            "field_origins": fields,
            "origin_sources": origins,
            "notice": "仅本场经明确确认的计划与自述，不代表已经发生。",
        }
        plan = {**plan, "prelive_context": metadata}
        if "tonight" in bundle.get("plan_patch", {}):
            plan["tonight_intent"] = (
                "user_edit" if plan.get("tonight", "").strip() else "user_clear"
            )
            plan["tonight_provenance"] = {
                "source": "user_confirmed_prelive_agent",
                "preparation_scope_id": scope["preparation_scope_id"],
                "agent_session_id": session["id"],
                "notice": "用户确认的本场意图，不证明现场已发生。",
            }
        saved_plan = write_document(db, owner, "plan", key, plan)
        previous_id = old.get("preparation_scope_id")
        if previous_id and previous_id != scope["preparation_scope_id"]:
            previous = read_document(db, owner, CYCLE_KIND, previous_id)
            if previous and previous.get("status") not in HISTORICAL:
                write_document(
                    db, owner, CYCLE_KIND, previous_id, {**previous, "status": "superseded"}
                )
        cycle = read_document(db, owner, CYCLE_KIND, scope["preparation_scope_id"]) or {}
        write_document(
            db,
            owner,
            CYCLE_KIND,
            scope["preparation_scope_id"],
            {
                **cycle,
                "id": scope["preparation_scope_id"],
                "account_id": key,
                "owner_epoch": lease.epoch,
                "plan_id": saved_plan.get("id"),
                "agent_session_id": session["id"],
                "status": "confirmed",
                "saved_plan_revision": saved_plan["revision"],
                "ready_session_id": None,
                "used_live_session_id": None,
            },
        )
        return self.state_loader(db, owner, key, lease)["preparation"]

    def finalize_commit(self, db, owner, key, lease, bundle, result):
        """The adapter may write opening after provenance; record its final version."""
        self._check(owner, lease)
        scope_id = bundle["scope"]["preparation_scope_id"]
        cycle = read_document(db, owner, CYCLE_KIND, scope_id)
        plan = read_document(db, owner, "plan", key)
        explicit_plan = bool(bundle.get("plan_patch")) or bundle.get("opening") is not None
        # A profile edit can invalidate an existing opening and advance the plan
        # revision. Synchronize its existing cycle without inventing a new one.
        if explicit_plan or (cycle and plan):
            if not cycle or not plan or cycle.get("account_id") != key:
                raise AgentError("agent_commit_adapter_invalid")
            if (
                cycle.get("owner_epoch") != lease.epoch
                or cycle.get("plan_id") != plan.get("id")
                or cycle.get("status") in HISTORICAL
            ):
                raise AgentError("agent_scope_changed")
            if cycle.get("saved_plan_revision") != plan["revision"]:
                write_document(
                    db,
                    owner,
                    CYCLE_KIND,
                    scope_id,
                    {
                        **cycle,
                        "saved_plan_revision": plan["revision"],
                    },
                )
        return {
            **result,
            "preparation_state": self.state_loader(db, owner, key, lease)["preparation"],
        }
