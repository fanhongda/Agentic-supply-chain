"""Lane key normalization.

A lane is the origin-destination pair a rate is keyed on, and its granularity
differs by mode: express rates go by carrier zone, sea by port pair, air by
airport pair. Resolution matches lane_key exactly (docs/rate-resolution.md
section 6.1), so the key has to be produced the same way every time, from both
the contract-extraction side and the invoice side. Otherwise the same lane
written two ways resolves to nothing and raises a spurious gap.

Same status as the other calc modules: a reference implementation that pins the
rules for the flows, not the production path.

Lanes are DIRECTIONAL. CNSHA-NLRTM and NLRTM-CNSHA are different lanes with
different rates, and conflating them is a silent mispricing.
"""
from __future__ import annotations

import re

LANE_TYPES = ("zone", "port_pair", "airport_pair", "global")

# UN/LOCODE: 2-letter country + 3-character location, e.g. CNSHA, NLRTM.
RE_UNLOCODE = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}$")
# IATA airport code.
RE_IATA = re.compile(r"^[A-Z]{3}$")
# Carrier zone: 2-letter country + zone designator, e.g. CN5, DE5, US2.
# Zone numbering is carrier-specific, so the carrier is part of the key.
RE_ZONE = re.compile(r"^[A-Z]{2}[A-Z0-9]{1,3}$")

VALIDATORS = {
    "port_pair": (RE_UNLOCODE, "UN/LOCODE, 2-letter country plus 3 characters (e.g. CNSHA)"),
    "airport_pair": (RE_IATA, "IATA 3-letter airport code (e.g. PVG)"),
    "zone": (RE_ZONE, "2-letter country plus a carrier zone designator (e.g. CN5)"),
}


class LaneError(ValueError):
    """Raised when a lane cannot be normalized. Never guess a lane."""


def _clean(value: str) -> str:
    return re.sub(r"[\s ]+", "", str(value)).upper()


def normalize_lane(lane_type: str, origin: str, dest: str, carrier_id: str | None = None) -> str:
    """Build the canonical lane_key, or raise.

    Raising is correct: an unrecognized place name must become a draft row for a
    human to map, not a guessed code. "Shanghai" is not CNSHA until somebody
    says so -- there are several Shanghais and several ports in one of them.
    """
    if lane_type not in LANE_TYPES:
        raise LaneError(f"unknown lane_type: {lane_type}")

    if lane_type == "global":
        if origin or dest:
            raise LaneError("a global lane takes no origin or destination")
        return "GLOBAL"

    o, d = _clean(origin), _clean(dest)
    if not o or not d:
        raise LaneError(f"{lane_type} needs both an origin and a destination")

    pattern, expected = VALIDATORS[lane_type]
    for label, code in (("origin", o), ("destination", d)):
        if not pattern.match(code):
            raise LaneError(
                f"{label} {code!r} is not a valid {lane_type} code: expected {expected}"
            )

    if lane_type == "zone":
        if not carrier_id:
            raise LaneError("a zone lane needs carrier_id: zone numbering is carrier-specific")
        return f"{carrier_id.upper()}:{o}-{d}"

    return f"{o}-{d}"


def parse_lane_key(lane_key: str) -> dict:
    """Split a canonical key back into its parts, for reporting."""
    if lane_key == "GLOBAL":
        return {"lane_type": "global", "origin": None, "destination": None, "carrier_id": None}

    carrier_id = None
    body = lane_key
    if ":" in lane_key:
        carrier_id, body = lane_key.split(":", 1)

    if "-" not in body:
        raise LaneError(f"malformed lane_key: {lane_key!r}")
    o, d = body.split("-", 1)

    if carrier_id:
        lane_type = "zone"
    elif RE_UNLOCODE.match(o) and RE_UNLOCODE.match(d):
        lane_type = "port_pair"
    elif RE_IATA.match(o) and RE_IATA.match(d):
        lane_type = "airport_pair"
    else:
        raise LaneError(f"cannot infer lane_type from {lane_key!r}")

    return {"lane_type": lane_type, "origin": o, "destination": d, "carrier_id": carrier_id}


def reverse_lane(lane_key: str) -> str:
    """The same pair in the other direction. For reporting only.

    Never use this to widen a lane search: a rate agreed export-bound does not
    apply to the return leg.
    """
    parts = parse_lane_key(lane_key)
    if parts["lane_type"] == "global":
        return "GLOBAL"
    return normalize_lane(
        parts["lane_type"], parts["destination"], parts["origin"], parts["carrier_id"]
    )
