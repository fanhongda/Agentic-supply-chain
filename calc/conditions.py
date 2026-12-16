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
    # What a 0 in this row means. From real rate cards, where "In case service
    # out of scope ... we input as 0" is boilerplate: the zero is the absence
    # of a quote, not a price of nothing.
    "zero_means":         {"fact": None, "kind": "scope"},
    # A charge billed at cost, so there is no rate to check it against.
    "charged_at_actuals": {"fact": None, "kind": "scope"},
    # A minimum for one named charge type, distinct from the rate card minimum.
    "minimum_charge_for": {"fact": None, "kind": "scope"},
    # A named extra that will be billed on top.
    "additional_charge":  {"fact": None, "kind": "scope"},
    # commercial context: informational only
    "volume_commitment": {"fact": None, "kind": "informational"},
    "terms_reference":   {"fact": None, "kind": "informational"},
    "free_time":         {"fact": None, "kind": "informational"},
    "tax_applies":       {"fact": None, "kind": "informational"},
    # An explicit "nothing here" -- an "NA" or blank remark cell. Distinct from
    # unparsed: nothing was lost, so it must not block enforcement.
    "no_condition":      {"fact": None, "kind": "informational"},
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

    `includes_charges` and `excludes_charges` may carry an optional `scope`:
    the billed line the inclusion belongs to. Real rate cards say "OTHC column
    inclusive of ISPS, VGM admin fee; DTHC column inclusive of destination port
    charges" -- which line swallows which component is the whole point, because
    billing a swallowed component separately is double recovery on that line.
    """
    all_in = any(c.get("type") == "all_in" for c in conditions)
    excluded, included = set(), set()
    by_line: dict[str, set] = {}
    for c in conditions:
        kind = c.get("type")
        if kind not in ("excludes_charges", "includes_charges"):
            continue
        values = set(c.get("values") or [])
        (excluded if kind == "excludes_charges" else included).update(values)
        line = c.get("scope")
        if line and kind == "includes_charges":
            by_line.setdefault(line, set()).update(values)
    return {
        "all_in": all_in,
        "excludes_charges": sorted(excluded),
        "includes_charges": sorted(included),
        "included_by_line": {k: sorted(v) for k, v in sorted(by_line.items())},
    }


def zero_meaning(conditions: list[dict]) -> str:
    """What a 0 on this row signifies: out_of_scope, free or included_elsewhere.

    Unstated it is `unknown`, and unknown is never read as free. A zero taken
    for a price of nothing makes the auditor expect no charge and flag every
    real one as an overcharge -- thousands of false positives out of one
    misreading, on a card where "we input as 0" for out-of-scope services is
    boilerplate.
    """
    for c in conditions:
        if c.get("type") == "zero_means":
            value = c.get("value")
            if value in ("out_of_scope", "free", "included_elsewhere"):
                return value
            raise ConditionError(f"unknown zero_means value: {value!r}")
    return "unknown"


def how_to_verify(charge_type: str, conditions: list[dict],
                  billed_rate_is_zero: bool = False) -> dict:
    """How a billed charge can be checked, if at all.

    against_rate     compare against the rate card as usual
    double_recovery  already inside another line; billing it again is an error
    no_rate          nothing to compare against -- a clarification, never an
                     overcharge
    at_actuals       billed at cost; check supporting invoices, not a rate
    """
    scope = scope_of(conditions)

    at_actuals = {v for c in conditions if c.get("type") == "charged_at_actuals"
                  for v in (c.get("values") or [])}
    if charge_type in at_actuals:
        return {"method": "at_actuals",
                "why": "billed at cost; verify against supporting invoices, not a rate"}

    if charge_type in scope["excludes_charges"]:
        return {"method": "against_rate",
                "why": "named as excluded from the rate, so billable separately"}

    for line, values in scope["included_by_line"].items():
        if charge_type in values:
            return {"method": "double_recovery",
                    "why": f"already inside the {line} line"}

    if charge_type in scope["includes_charges"]:
        return {"method": "double_recovery", "why": "named as included in the rate"}

    if billed_rate_is_zero:
        meaning = zero_meaning(conditions)
        if meaning == "out_of_scope":
            return {"method": "no_rate",
                    "why": "the 0 on this row means the service was not quoted, "
                           "not that it is free"}
        if meaning == "included_elsewhere":
            return {"method": "double_recovery",
                    "why": "the 0 on this row means the charge sits in another line"}
        if meaning == "free":
            return {"method": "against_rate", "why": "quoted at zero"}
        return {"method": "no_rate",
                "why": "a 0 with no stated meaning cannot be read as free"}

    if scope["all_in"]:
        return {"method": "double_recovery", "why": "the rate is all-in"}

    return {"method": "against_rate", "why": "no scope condition covers this charge"}


def charge_is_double_recovery(charge_type: str, conditions: list[dict]) -> str:
    """The narrow yes/no/unknown question. how_to_verify answers the fuller one."""
    scope = scope_of(conditions)
    if charge_type in scope["excludes_charges"]:
        return "no"
    if charge_type in scope["includes_charges"]:
        return "yes"
    if scope["all_in"]:
        return "yes"
    return "unknown"
