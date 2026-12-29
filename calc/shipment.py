"""Shipment facts, each carrying where it came from, and what to do when the
documents disagree.

The freight invoice is often the thinnest document in the file. The weights,
the dimensions, the piece count, the Incoterm and the shipper's address are on
the commercial invoice, the packing list, the AWB or B/L, and the PO -- which
is how a charge can still be checked when the invoice itself says almost
nothing, and how `origin_site_id` gets a value at all, from where the documents
say the goods were collected. That is NOT the shipper's address: see
origin_site below.

Two rules make this safe, and they are the whole module.

The first: the document under audit is never evidence about itself. Reading the
billed weight off the freight invoice and then "checking" it against the
freight invoice is circular, and it reads as a pass. Carrier bills are
therefore a `claim` role, and a claim can never win a field.

The second: when two documents disagree beyond tolerance, this does not pick
one quietly. Either a ladder says which document is authoritative for THAT
field -- the carrier's weighing governs what is billable, whatever the packing
list declared -- or the field is one where disagreement is itself the finding,
and it escalates. A packing list at 980 kg against an AWB at 1,050 kg is not
noise to average away: it is either a re-weigh or an error, and which one it is
costs money.

Same status as the other calc modules: a reference implementation that pins the
rules for the flows, not the production path.
"""
from __future__ import annotations

import pathlib
from dataclasses import dataclass

import yaml

import sites as SITES
from reference import to_milli

ROOT = pathlib.Path(__file__).resolve().parent.parent
PRECEDENCE_PATH = ROOT / "config" / "document-precedence.yaml"

# What a document IS, which is what decides whether it may settle a field.
#
#   claim               the bill being audited -- never evidence about itself
#   carrier_measurement what the carrier recorded and therefore bills on
#   shipper_declaration what we told the carrier the goods were
#   agreed_terms        what was contracted before anything shipped
DOCUMENT_ROLES = {
    "freight_invoice": "claim",
    "carrier_statement": "claim",
    "awb": "carrier_measurement",
    "mawb": "carrier_measurement",
    "hawb": "carrier_measurement",
    "bill_of_lading": "carrier_measurement",
    "house_bill_of_lading": "carrier_measurement",
    "commercial_invoice": "shipper_declaration",
    "packing_list": "shipper_declaration",
    "purchase_order": "agreed_terms",
}

NEVER_AUTHORITATIVE = {"claim"}


class ShipmentError(ValueError):
    """A fact set or precedence table that cannot be used safely."""


@dataclass(frozen=True)
class Fact:
    """One value, and exactly where it was read from.

    source_line is what lets a verdict be traced back months later, when a
    forwarder asks where a number came from. A fact without it still works and
    is still worse.
    """
    field: str
    value: object
    document: str
    source_line: str = ""

    @property
    def role(self) -> str:
        try:
            return DOCUMENT_ROLES[self.document]
        except KeyError:
            raise ShipmentError(
                f"unknown document type {self.document!r}. Its role decides "
                "whether it may settle a field, so it cannot be guessed."
            ) from None


RULES = ("highest_authority", "must_agree")


def load_precedence(source=PRECEDENCE_PATH) -> dict:
    """Read the precedence table, refusing one that could decide wrongly."""
    if isinstance(source, (str, pathlib.Path)):
        doc = yaml.safe_load(pathlib.Path(source).read_text(encoding="utf-8")) or {}
    else:
        doc = source or {}

    fields = doc.get("fields") or {}
    if not fields:
        raise ShipmentError("the precedence table names no fields")

    for name, spec in fields.items():
        rule = spec.get("rule")
        if rule not in RULES:
            raise ShipmentError(
                f"{name}: unknown rule {rule!r}; expected one of {', '.join(RULES)}")
        ladder = spec.get("ladder") or []
        if rule == "highest_authority" and not ladder:
            raise ShipmentError(f"{name}: highest_authority needs a ladder")
        for role in ladder:
            if role in NEVER_AUTHORITATIVE:
                raise ShipmentError(
                    f"{name}: {role!r} is on the ladder. The document being "
                    "audited cannot be evidence about itself -- checking a "
                    "billed weight against the bill always passes.")
            if role not in set(DOCUMENT_ROLES.values()):
                raise ShipmentError(f"{name}: unknown document role {role!r}")
    return fields


def _differs(a, b, tolerance) -> bool:
    """Whether two readings of one field are materially different."""
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(to_milli(a) - to_milli(b)) > to_milli(tolerance or 0)
    return " ".join(str(a).split()).casefold() != " ".join(str(b).split()).casefold()


def reconcile(field: str, facts: list[Fact], precedence: dict) -> dict:
    """Settle one field across the documents that state it.

    Four outcomes, and each one is a different job for a different person:

      resolved    one value, or several that agree within tolerance
      conflict    they disagree, and the rule does not rank them -- escalate
      claim_only  only the bill under audit states it, so there is nothing to
                  check it against. Not an error, but never a verification
      absent      no document states it
    """
    spec = precedence.get(field)
    if spec is None:
        raise ShipmentError(
            f"no precedence rule for {field!r}. Adding a field is a decision "
            "about which document governs it, not a default.")

    mine = [f for f in facts if f.field == field]
    if not mine:
        return {"outcome": "absent", "value": None, "source": None,
                "findings": [], "considered": []}

    evidence = [f for f in mine if f.role not in NEVER_AUTHORITATIVE]
    if not evidence:
        return {"outcome": "claim_only", "value": None, "source": None,
                "considered": [f.document for f in mine],
                "findings": [{"kind": "unverifiable", "field": field,
                              "detail": "only the document under audit states "
                                        "this, so nothing checks it"}]}
    return _settle(field, spec, mine, evidence)


def _settle(field: str, spec: dict, mine: list[Fact], evidence: list[Fact]) -> dict:
    tolerance = spec.get("tolerance", 0)
    considered = [f.document for f in mine]
    findings = []

    # Disagreement is reported whatever the rule decides afterwards. A re-weigh
    # and a keying error produce the same two numbers; only one of them is ours
    # to pay, and the ladder cannot tell them apart.
    pairs = [(a, b) for i, a in enumerate(evidence) for b in evidence[i + 1:]
             if _differs(a.value, b.value, tolerance)]
    for a, b in pairs:
        findings.append({
            "kind": "documents_disagree", "field": field,
            "detail": f"{a.document} says {a.value!r}, {b.document} says {b.value!r}",
            "sources": [
                {"document": a.document, "line": a.source_line, "value": a.value},
                {"document": b.document, "line": b.source_line, "value": b.value},
            ],
        })

    if spec["rule"] == "must_agree":
        if pairs:
            return {"outcome": "conflict", "value": None, "source": None,
                    "considered": considered, "findings": findings}
        return {"outcome": "resolved", "value": evidence[0].value,
                "source": _cite(evidence[0]), "considered": considered,
                "findings": findings}

    # highest_authority: the top rung that any document actually occupies.
    for role in spec["ladder"]:
        rung = [f for f in evidence if f.role == role]
        if not rung:
            continue
        if any(_differs(a.value, b.value, tolerance)
               for i, a in enumerate(rung) for b in rung[i + 1:]):
            findings.append({
                "kind": "unrankable", "field": field,
                "detail": f"two {role} documents disagree, and nothing ranks "
                          "one above the other",
            })
            return {"outcome": "conflict", "value": None, "source": None,
                    "considered": considered, "findings": findings}
        return {"outcome": "resolved", "value": rung[0].value,
                "source": _cite(rung[0]), "considered": considered,
                "findings": findings}

    # Every document that states this field sits on no rung of its ladder --
    # e.g. only a carrier document gives the shipper's address, which is the
    # forwarder's depot rather than where the goods were collected.
    return {"outcome": "conflict", "value": None, "source": None,
            "considered": considered,
            "findings": findings + [{
                "kind": "no_authoritative_source", "field": field,
                "detail": "no document that may settle this field states it "
                          f"(have: {', '.join(sorted(set(considered)))})",
            }]}


def _cite(fact: Fact) -> dict:
    return {"document": fact.document, "line": fact.source_line,
            "role": fact.role}


def load_origin_rule(source=PRECEDENCE_PATH) -> dict:
    """Which field names the pickup place, and who is believed about it."""
    if isinstance(source, (str, pathlib.Path)):
        source = yaml.safe_load(pathlib.Path(source).read_text(encoding="utf-8")) or {}
    rule = (source or {}).get("origin_site") or {}
    if not rule.get("field") or not rule.get("ladder"):
        raise ShipmentError("origin_site needs a field and a ladder")
    if NEVER_AUTHORITATIVE & set(rule["ladder"]):
        raise ShipmentError("origin_site: the document being audited cannot be "
                            "evidence about itself")
    return rule


def origin_site(facts: list[Fact], site_index: dict, rule: dict | None = None) -> dict:
    """The site the goods were collected from, or why it is not known.

    Reads the pickup place only -- "shipped from" on a packing list, place of
    receipt on a B/L -- and never the shipper's address. The shipper is a legal
    party. In a drop shipment it is a sales office in another country, or a head
    office, while the goods leave a factory or a packer's yard; resolving its
    address would price the pickup from a place no truck went to.

    Documents are compared by the SITE they resolve to, not by their text, since
    one writes a street address and another only a city.

    Outcomes: resolved, unknown (stated but not registered), ambiguous (the
    words name several sites), conflict (one rank, two sites), absent.
    """
    rule = rule or load_origin_rule()
    stated = [f for f in facts
              if f.field == rule["field"] and f.role in rule["ladder"]]
    if not stated:
        misplaced = [f for f in facts if f.field == "shipper_address"]
        return {"outcome": "absent", "site_id": None, "source": None,
                "findings": [{
                    "kind": "no_pickup_place", "field": rule["field"],
                    "detail": "only the shipper's address is stated, and that is "
                              "not where the goods were collected" if misplaced
                              else "no document states where the goods were collected",
                }]}

    read = [(f, SITES.describe(str(f.value), site_index)) for f in stated]
    findings = [{"kind": f"site_{d['outcome']}", "field": rule["field"],
                 "detail": f"{f.document}: {d['reason']}"}
                for f, d in read if d["outcome"] != "resolved"]
    placed = [(f, d["site_id"]) for f, d in read if d["site_id"]]
    if len({s for _, s in placed}) > 1:
        findings.append({
            "kind": "documents_disagree", "field": rule["field"],
            "detail": "; ".join(f"{f.document} says {f.value!r} ({s})"
                                for f, s in placed)})

    for role in rule["ladder"]:
        rung = [(f, d) for f, d in read if f.role == role]
        if not rung:
            continue
        found = {d["site_id"] for _, d in rung if d["site_id"]}
        if len(found) > 1:
            return {"outcome": "conflict", "site_id": None, "source": None,
                    "findings": findings}
        if found:
            fact = next(f for f, d in rung if d["site_id"])
            return {"outcome": "resolved", "site_id": found.pop(),
                    "source": _cite(fact), "findings": findings}
        # The best-placed document names a place we cannot identify. Falling
        # to a lower rung would answer with the port when the pickup was not.
        return {"outcome": rung[0][1]["outcome"], "site_id": None,
                "source": None, "findings": findings}


def reconcile_all(facts: list[Fact], precedence: dict) -> dict:
    """Every field the precedence table knows, settled. For reporting."""
    return {field: reconcile(field, facts, precedence) for field in precedence}


def findings_of(settled: dict) -> list[dict]:
    """Every finding across a settled shipment, for the audit report."""
    return [f for out in settled.values() for f in out["findings"]]
