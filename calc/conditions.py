"""Typed conditions on a rate row, and whether a rate applies to a shipment.

Why this exists: in practice the clause that invalidates a rate lives in the
remarks column, not the rate table. "500kg and above", "excludes fuel",
"subject to space availability", "peak season by separate negotiation". Extract
the rate and drop the remark and you have manufactured a confidently wrong rate
row -- the same failure class as a wrong charge basis.

So remarks become typed conditions that are EVALUABLE at audit time, and two
separate questions get answered:

  applicability  -- does this rate apply to this shipment at all?
  enforceability -- can a variance from it be asserted as an overcharge?

They are different axes. A rate quoted "subject to actual space pricing" may
well apply, but a variance from it cannot be disputed, so the auditor must cap
its verdict at a clarification rather than call it an overcharge.

Same status as the other calc modules: a reference implementation pinning the
rules for the flows, not the production path.
"""
from __future__ import annotations

SATISFIED = "satisfied"
VIOLATED = "violated"
UNKNOWN = "unknown"

# Condition types, the shipment fact each one tests, and what it means.
# Adding a type here means adding it to the librarian's reference file and to
# the vectors in the same change.
CONDITION_TYPES = {
    # threshold conditions: op + value + unit, tested against one fact
    "min_chargeable_weight": {"fact": "chargeable_weight_kg", "kind": "threshold"},
    "max_chargeable_weight": {"fact": "chargeable_weight_kg", "kind": "threshold"},
    "min_cbm":               {"fact": "cbm", "kind": "threshold"},
    "max_cbm":               {"fact": "cbm", "kind": "threshold"},
    "min_pieces":            {"fact": "pieces", "kind": "threshold"},
    # membership conditions: the fact must be in (or out of) a set
    "container_types_allowed": {"fact": "container_type", "kind": "in_set"},
    "incoterms_allowed":       {"fact": "incoterm", "kind": "in_set"},
    "commodity_excluded":      {"fact": "commodity_class", "kind": "not_in_set"},
    "routing_required":        {"fact": "routing", "kind": "in_set"},
    # date conditions
    "excluded_date_ranges": {"fact": "shipment_date", "kind": "date_excluded"},
    # boolean conditions
    "requires_booking_confirmation": {"fact": "booking_confirmed", "kind": "must_be_true"},
    # scope conditions: do not gate applicability, they shape the expected total
    "all_in":          {"fact": None, "kind": "scope"},
    "excludes_charges": {"fact": None, "kind": "scope"},
    "includes_charges": {"fact": None, "kind": "scope"},
    # commercial context: informational only
    "volume_commitment": {"fact": None, "kind": "informational"},
    # the two that affect enforceability rather than applicability
    "non_binding": {"fact": None, "kind": "enforceability"},
    "unparsed":    {"fact": None, "kind": "enforceability"},
}

THRESHOLD_OPS = {
    ">=": lambda a, b: a >= b,
    ">":  lambda a, b: a > b,
    "<=": lambda a, b: a <= b,
    "<":  lambda a, b: a < b,
}


class ConditionError(ValueError):
    """A condition that cannot be interpreted. Never silently ignored."""


def _require(cond: dict, *keys):
    missing = [k for k in keys if cond.get(k) is None]
    if missing:
        raise ConditionError(
            f"condition {cond.get('type')!r} is missing {', '.join(missing)}"
        )


def evaluate_condition(cond: dict, facts: dict) -> str:
    """One condition against the shipment facts.

    Returns satisfied, violated or unknown. UNKNOWN NEVER DEFAULTS TO
    SATISFIED: if a rate says "500 kg and above" and the weight is not known,
    we cannot assert the rate applies.
    """
    ctype = cond.get("type")
    spec = CONDITION_TYPES.get(ctype)
    if spec is None:
        raise ConditionError(f"unknown condition type: {ctype!r}")

    kind = spec["kind"]

    # These do not gate applicability at all.
    if kind in ("scope", "informational", "enforceability"):
        return SATISFIED

    fact = facts.get(spec["fact"])
    if fact is None:
        return UNKNOWN

    if kind == "threshold":
        _require(cond, "op", "value")
        op = THRESHOLD_OPS.get(cond["op"])
        if op is None:
            raise ConditionError(f"unknown threshold operator: {cond['op']!r}")
        return SATISFIED if op(float(fact), float(cond["value"])) else VIOLATED

    if kind == "in_set":
        _require(cond, "values")
        return SATISFIED if fact in cond["values"] else VIOLATED

    if kind == "not_in_set":
        _require(cond, "values")
        return VIOLATED if fact in cond["values"] else SATISFIED

    if kind == "must_be_true":
        return SATISFIED if fact is True else VIOLATED

    if kind == "date_excluded":
        _require(cond, "ranges")
        for r in cond["ranges"]:
            if r["from"] <= str(fact) <= r["to"]:
                return VIOLATED
        return SATISFIED

    raise ConditionError(f"unhandled condition kind: {kind!r}")


def evaluate_conditions(conditions: list[dict], facts: dict) -> dict:
    """All conditions on a rate row, aggregated into two verdicts.

    applicability: applicable | not_applicable | undetermined
      - any violated   -> not_applicable (look for another rate, or escalate)
      - any unknown    -> undetermined (ask for the missing shipment fact)
      - otherwise      -> applicable

    enforceability: enforceable | not_enforceable
      - a non_binding or unparsed condition makes it not_enforceable, which
        caps the auditor's verdict at a clarification. An unparsed remark is
        not enforceable precisely BECAUSE nobody has read it mechanically --
        dropping it would be the silent error this module exists to prevent.
    """
    violated, unknown = [], []
    for cond in conditions:
        verdict = evaluate_condition(cond, facts)
        if verdict == VIOLATED:
            violated.append(cond)
        elif verdict == UNKNOWN:
            unknown.append(cond)

    if violated:
        applicability = "not_applicable"
    elif unknown:
        applicability = "undetermined"
    else:
        applicability = "applicable"

    blockers = [c for c in conditions
                if c.get("type") in ("non_binding", "unparsed")]

    return {
        "applicability": applicability,
        "enforceability": "not_enforceable" if blockers else "enforceable",
        "violated": [c.get("type") for c in violated],
        "unknown_facts": sorted({
            CONDITION_TYPES[c["type"]]["fact"] for c in unknown
        }),
        "enforceability_blockers": [
            {"type": c.get("type"), "source_text": c.get("source_text")}
            for c in blockers
        ],
        "scope": scope_of(conditions),
    }


def scope_of(conditions: list[dict]) -> dict:
    """What the rate is agreed to cover, which shapes the expected total.

    This is what decides whether a separately billed surcharge is double
    recovery: an all-in rate that also carries a fuel line on the invoice is
    being charged twice for the same thing.
    """
    all_in = any(c.get("type") == "all_in" for c in conditions)
    excluded, included = set(), set()
    for c in conditions:
        if c.get("type") == "excludes_charges":
            excluded.update(c.get("values") or [])
        elif c.get("type") == "includes_charges":
            included.update(c.get("values") or [])
    return {
        "all_in": all_in,
        "excludes_charges": sorted(excluded),
        "includes_charges": sorted(included),
    }


def charge_is_double_recovery(charge_type: str, conditions: list[dict]) -> str:
    """Should this separately billed charge already be inside the rate?

    Returns yes, no or unknown. An all-in rate that does not explicitly
    exclude the charge means billing it again is double recovery.
    """
    scope = scope_of(conditions)
    if charge_type in scope["excludes_charges"]:
        return "no"
    if charge_type in scope["includes_charges"]:
        return "yes"
    if scope["all_in"]:
        return "yes"
    return "unknown"
