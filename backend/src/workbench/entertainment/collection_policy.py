"""Pure collection scheduling. Ownership, attempts and persistence belong to the caller."""

from collections.abc import Mapping, Sequence
from fractions import Fraction

KINDS = ("index", "comment", "reply")


def _integer(value, code):
    if type(value) is not int or value < 0:
        raise ValueError(code)
    return value


def pick_next(chains: Sequence[Mapping], budget_state: Mapping, policy: Mapping | None = None):
    """Choose one chain without mutating inputs or consuming any real attempt.

    New chains should persist their discovery sequence. A zero sequence remains
    supported for legacy chains; callers must not assign zero to every new chain.
    """
    limit = _integer(budget_state.get("limit"), "collection_budget_invalid")
    attempted = _integer(budget_state.get("attempted", 0), "collection_budget_invalid")
    if attempted > limit:
        raise ValueError("collection_budget_invalid")
    by_kind = budget_state.get("attempted_by_kind", {})
    if not isinstance(by_kind, Mapping):
        raise ValueError("collection_budget_invalid")
    used = {kind: _integer(by_kind.get(kind, 0), "collection_budget_invalid") for kind in KINDS}
    if sum(used.values()) != attempted:
        raise ValueError("collection_budget_invalid")
    weights = None
    if policy is not None:
        if not isinstance(policy, Mapping) or set(policy) - {"kind_weights"}:
            raise ValueError("collection_policy_invalid")
        supplied = policy.get("kind_weights")
        if supplied is not None:
            if not isinstance(supplied, Mapping) or set(supplied) != set(KINDS):
                raise ValueError("collection_policy_invalid")
            weights = {
                kind: _integer(supplied[kind], "collection_policy_invalid") for kind in KINDS
            }
            if not any(weights.values()):
                raise ValueError("collection_policy_invalid")
    candidates = []
    seen = set()
    for chain in chains:
        if not isinstance(chain, Mapping):
            raise ValueError("collection_chain_invalid")
        kind, chain_id = chain.get("kind"), chain.get("id")
        if kind not in KINDS or not isinstance(chain_id, str) or (not chain_id and kind != "index"):
            raise ValueError("collection_chain_invalid")
        if (kind, chain_id) in seen:
            raise ValueError("collection_chain_duplicate")
        seen.add((kind, chain_id))
        last = _integer(chain.get("last_attempt_sequence", 0), "collection_chain_invalid")
        discovered = _integer(chain.get("discovered_sequence", 0), "collection_chain_invalid")
        rank = _integer(chain.get("rank", 0), "collection_chain_invalid")
        complete, blocked = chain.get("complete", False), chain.get("blocked_this_batch", False)
        if type(complete) is not bool or type(blocked) is not bool:
            raise ValueError("collection_chain_invalid")
        if complete or blocked:
            continue
        ready = last if last else discovered
        candidates.append((ready, KINDS.index(kind), rank, chain_id, kind))
    remaining = limit - attempted
    if not remaining:
        return {"chain": None, "reason": "budget_exhausted", "remaining": 0}
    if not candidates:
        return {"chain": None, "reason": "no_eligible_chain", "remaining": remaining}
    index = [entry for entry in candidates if entry[4] == "index"]
    if len(index) > 1:
        raise ValueError("collection_multiple_indexes")
    if not used["index"] and index:
        chosen, reason = min(index), "index_progress"
    else:
        eligible = candidates
        if weights:
            available = {entry[4] for entry in candidates if weights[entry[4]] > 0}
            if available:
                shares = {kind: Fraction(used[kind], weights[kind]) for kind in available}
                minimum = min(shares.values())
                eligible = [
                    entry
                    for entry in candidates
                    if entry[4] in shares and shares[entry[4]] == minimum
                ]
        chosen, reason = min(eligible), "fair_queue"
    return {"chain": {"kind": chosen[4], "id": chosen[3]}, "reason": reason, "remaining": remaining}
