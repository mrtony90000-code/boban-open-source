"""Bounded structural failure evidence, never provider text or arbitrary schema/input names."""

from pydantic import ValidationError

from workbench.execution.models import canonical
from workbench.execution.results import reject_sensitive

MAX_ERRORS = 12
MAX_NUMBER = 1_000_000
MAX_BYTES = 4096
UNPARSED = object()
STAGES = frozenset(
    {
        "json_parse",
        "schema_root",
        "references_before_schema",
        "schema_validation",
        "schema_serialization",
        "references_after_schema",
    }
)
# These are code-owned paths, not names read from untrusted output or a model's
# arbitrary extra keys. Future schema fields deliberately become other_field.
PATHS = {
    (): "root",
    ("evidence_ids",): "evidence_ids",
    ("evidence_ids", "*"): "evidence_ids.item",
    ("summary",): "summary",
    ("summary", "body"): "summary.body",
    ("summary", "evidence_ids"): "summary.evidence_ids",
    ("summary", "evidence_ids", "*"): "summary.evidence_ids.item",
    ("suggestion",): "suggestion",
    ("suggestion", "body"): "suggestion.body",
    ("suggestion", "evidence_ids"): "suggestion.evidence_ids",
    ("suggestion", "evidence_ids", "*"): "suggestion.evidence_ids.item",
    ("suggestion", "anchor_quote"): "suggestion.anchor_quote",
    ("suggestion", "opportunity"): "suggestion.opportunity",
    ("suggestion", "action_kind"): "suggestion.action_kind",
    ("no_suggestion_reason",): "no_suggestion_reason",
}
ERROR_TYPES = frozenset(
    {
        "missing",
        "extra_forbidden",
        "string_type",
        "string_too_short",
        "string_too_long",
        "list_type",
        "dict_type",
        "model_type",
        "model_attributes_type",
        "literal_error",
        "too_short",
        "too_long",
        "value_error",
        "int_type",
        "float_type",
        "bool_type",
        "finite_number",
        "greater_than",
        "greater_than_equal",
        "less_than",
        "less_than_equal",
    }
)
PROBLEMS = frozenset(
    {
        "invalid_json",
        "object_required",
        "invalid_references",
        "validator_value_error",
        "validator_type_error",
        "validator_recursion_error",
    }
)
TYPES = {
    dict: "object",
    list: "array",
    str: "string",
    bool: "boolean",
    int: "integer",
    float: "number",
    type(None): "null",
}


REVIEW_GUARD_POSITIONS = {
    "review_wire_input_changed": frozenset({"input_hash"}),
    "review_wire_choice_out_of_range": frozenset(
        {
            "claim_segment",
            "claim_span",
            "source_catalog",
            "source_span",
            "comparison",
            "comparison_claim",
        }
    ),
    "review_wire_duplicate_claim_choice": frozenset({"claim_pairs"}),
    "review_wire_duplicate_source_choice": frozenset({"source_pairs"}),
    "review_wire_duplicate_comparison_choice": frozenset({"comparison_choices"}),
}


class ReviewWireGuard(ValueError):
    """Code-owned review rejection; carries no output, index or source data."""

    def __init__(self, code, position):
        if (
            type(code) is not str
            or type(position) is not str
            or position not in REVIEW_GUARD_POSITIONS.get(code, ())
        ):
            raise ValueError("review_wire_guard_invalid")
        self.code, self.position = code, position
        super().__init__(code)


def _review_guard_leaf(error):
    # A matching message/name/subclass is not a trusted product guard. Neither
    # arbitrary ctx nor __str__ is used, even for an altered real instance.
    if type(error) is not ReviewWireGuard:
        return None
    code, position, args = error.code, error.position, error.args
    if (
        type(code) is str
        and type(position) is str
        and type(args) is tuple
        and len(args) == 1
        and type(args[0]) is str
        and args[0] == code
        and position in REVIEW_GUARD_POSITIONS.get(code, ())
    ):
        return {"kind": code.removeprefix("review_wire_"), "position": position}
    return None


def reference_failure_kind(output, allowed):
    """Describe an already rejected answer without retaining any model value.

    This helper never grants validity. The decoder's existing reference gate
    remains authoritative, including its before/after-schema checks. Bounded
    traversal and a static fallback make this optional diagnostic finite.
    """
    try:
        visited = 1  # The original JSON object, not untrusted field names.

        def references(items, prefix, permitted):
            nonlocal visited
            if not isinstance(items, list):
                return prefix + "_not_array", None
            # Refuse before any scan/set allocation. This charges each array
            # and element once; the DFS below never visits these values again.
            if 1 + len(items) > 4096 - visited:
                return "diagnostic_unavailable", None
            visited += 1
            seen, unexpected = set(), False
            for item in items:
                visited += 1
                if not isinstance(item, str):
                    return prefix + "_non_string", None
                if item in seen:
                    return prefix + "_duplicate", None
                seen.add(item)
                unexpected = unexpected or item not in permitted
            if unexpected:
                return (
                    "root_not_allowed" if prefix == "root" else "nested_missing_from_root"
                ), None
            return None, seen

        issue, root_ids = references(output.get("evidence_ids"), "root", allowed)
        if issue:
            return issue
        stack = [iter(child for key, child in output.items() if key != "evidence_ids")]
        while stack:
            try:
                value = next(stack[-1])
            except StopIteration:
                stack.pop()
                continue
            visited += 1
            if visited > 4096:
                return "diagnostic_unavailable"
            if isinstance(value, dict):
                if "evidence_ids" in value:
                    issue, _ = references(value["evidence_ids"], "nested", root_ids)
                    if issue:
                        return issue
                if len(stack) >= 64:
                    return "diagnostic_unavailable"
                stack.append(iter(child for key, child in value.items() if key != "evidence_ids"))
            elif isinstance(value, list):
                if len(stack) >= 64:
                    return "diagnostic_unavailable"
                stack.append(iter(value))
        return "unclassified"
    except Exception:
        return "diagnostic_unavailable"


def _shape(value):
    shape = {"type": TYPES.get(type(value), "unknown")}
    if type(value) in (str, list, dict):
        shape["length"] = min(len(value), MAX_NUMBER)
        shape["length_capped"] = len(value) > MAX_NUMBER
    return shape


def _path(loc):
    if not isinstance(loc, (tuple, list)) or len(loc) > 4:
        return "other_field"
    # Numeric array indices are deliberately not copied into the public path.
    keys = tuple("*" if type(key) is int and key >= 0 else key for key in loc)
    if any(type(key) is not str for key in keys):
        return "other_field"
    return PATHS.get(keys, "other_field")


def output_diagnostic(stage, output=UNPARSED, *, error=None, problem=None, allowed_ids=None):
    """Never let diagnostic failure alter the original failed/unknown result.

    ValidationError records are transient. Only allowlisted path/type strings,
    input *shape*, and bounded integer length constraints leave this function.
    msg/url/expected enum/input values/custom ctx are never retained or formatted.
    """
    base = {
        "version": 1,
        "stage": stage if stage in STAGES else "schema_validation",
        "top_level": _shape(output),
    }
    try:
        if (
            stage in {"references_before_schema", "references_after_schema"}
            and allowed_ids is not None
        ):
            base["reference_issue"] = reference_failure_kind(output, allowed_ids)
        if isinstance(error, ValidationError):
            count = error.error_count()
            base.update(
                error_count=min(count, MAX_NUMBER),
                error_count_capped=count > MAX_NUMBER,
                errors_truncated=count > MAX_ERRORS,
                errors=[],
            )
            for record in error.errors(include_url=False, include_input=True, include_context=True)[
                :MAX_ERRORS
            ]:
                path = _path(record.get("loc"))
                kind = record.get("type")
                item = {"path": path, "error_type": kind if kind in ERROR_TYPES else "other_error"}
                # Unknown field names/values are never inspected for shape or constraints.
                if path != "other_field":
                    if "input" in record:
                        item["input_shape"] = _shape(record["input"])
                    ctx = record.get("ctx")
                    if path == "root" and kind == "value_error" and type(ctx) is dict:
                        leaf = _review_guard_leaf(ctx.get("error"))
                        if leaf is not None:
                            item["review_guard"] = leaf
                    if isinstance(ctx, dict) and kind in {
                        "string_too_short",
                        "string_too_long",
                        "too_short",
                        "too_long",
                    }:
                        bounds = {
                            key: ctx[key]
                            for key in ("min_length", "max_length", "actual_length")
                            if type(ctx.get(key)) is int and 0 <= ctx[key] <= MAX_NUMBER
                        }
                        if bounds:
                            item["length_constraints"] = bounds
                base["errors"].append(item)
        else:
            base["errors"] = [
                {"path": "root", "error_type": problem if problem in PROBLEMS else "other_error"}
            ]
        reject_sensitive(base)
        if len(canonical(base)) > MAX_BYTES:
            raise ValueError("diagnostic_bound")
        return base
    except Exception:
        # Static fallback, no exception text. The caller retains its original code.
        return {"version": 1, "stage": base["stage"], "availability": "unavailable"}
