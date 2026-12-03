"""A closed, typed expression language with explicit unknown results."""

from math import isfinite


FIELDS = {
    "event.event_type": str,
    "event.source": str,
    "event.status": str,
    "event.previous_status": str,
    "event.aggregation_status": str,
    "event.reason": str,
    "event.has_effective_support": bool,
    "event.has_conflict": bool,
    "event.snapshot_projected": bool,
    "event.has_interruption_evidence": bool,
    "state.valid_coverage_ratio": float,
    "delivery.status": str,
    "delivery.timeout_seconds": float,
    "delivery.has_prior_chunk": bool,
}
EQUALITY = {"eq", "ne"}
MEMBERSHIP = {"in", "not_in"}
ORDERING = {"gt", "gte", "lt", "lte"}
PRESENCE = {"exists", "is_unknown"}


def typed(value, kind):
    if kind is float:
        return type(value) in (int, float) and isfinite(value)
    return type(value) is kind


def validate(node):
    if not isinstance(node, dict):
        raise ValueError("each rule condition must be a JSON object")
    keys = set(node)
    if keys in ({"all"}, {"any"}):
        children = next(iter(node.values()))
        if not isinstance(children, list) or not children:
            raise ValueError("logical conditions require a nonempty list")
        for child in children:
            validate(child)
        return
    if keys == {"not"}:
        validate(node["not"])
        return
    field, operator = node.get("field"), node.get("operator")
    kind = FIELDS.get(field)
    if kind is None:
        raise ValueError(f"unknown rule field: {field}")
    if operator in PRESENCE and keys == {"field", "operator"}:
        return
    if keys != {"field", "operator", "value"}:
        raise ValueError("comparison requires field, operator and value")
    value = node["value"]
    if operator in MEMBERSHIP and isinstance(value, list) and value and all(typed(v, kind) for v in value):
        return
    if operator in EQUALITY and typed(value, kind):
        return
    if operator in ORDERING and kind is float and typed(value, kind):
        return
    raise ValueError(f"invalid or unsupported {operator} comparison for {field}")


def evaluate(node, context):
    """Return (True / False / None, unknown evidence fields)."""
    for group in ("all", "any"):
        if group in node:
            results = [evaluate(item, context) for item in node[group]]
            values = [value for value, _ in results]
            decisive = False if group == "all" else True
            if decisive in values:
                return decisive, []
            if None in values:
                return None, sorted({field for _, fields in results for field in fields})
            return not decisive, []
    if "not" in node:
        value, issues = evaluate(node["not"], context)
        return (None if value is None else not value), issues
    field = node["field"]
    operator = node["operator"]
    actual = context.get(field)
    known = typed(actual, FIELDS[field])
    if operator == "exists":
        return known, []
    if operator == "is_unknown":
        return not known, []
    if not known:
        return None, [field]
    target = node["value"]
    if operator in EQUALITY:
        return (actual == target) == (operator == "eq"), []
    if operator in MEMBERSHIP:
        return (actual in target) == (operator == "in"), []
    comparisons = {"gt": actual > target, "gte": actual >= target, "lt": actual < target, "lte": actual <= target}
    return comparisons[operator], []
