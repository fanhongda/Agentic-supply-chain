"""Site identity: which physical place an address names.

The legal entity does not price a shipment. A forwarder asked for the address
before quoting because the pre-carriage leg is what the address decides: on one
real card, Wuxi and Shanghai are the same entity, the same port pair and the
same validity, and the 20FT pickup differs by USD 61.50. Neither entity_id nor
a port pair can tell those two rates apart, which is why the same lane appeared
to overlap itself.

So a site is its own dimension. entity_id stays what it is -- the payor, who the
invoice is addressed to -- and the two are not interchangeable: one legal entity
runs several sites, and one site can be shared by two entities in a group.

Identity is decided the same way resolution decides an entity's (see
calc/resolution.py normalize): mechanical noise is removed mechanically, and the
mapping from a cleaned string to a site is a HUMAN confirmation held in YAML.
Nothing here guesses. An address that is not registered raises, and so does one
that names more than one site -- "Shanghai" when both Shanghai and Shanghai
(Bonded) are registered -- because picking either would misprice in silence and
nothing downstream could detect it.

Same status as the other calc modules: a reference implementation that pins the
rules for the flows, not the production path.
"""
from __future__ import annotations

import pathlib
import re

import yaml

# Punctuation that carries no identity: an address is the same address with or
# without its commas and full stops.
RE_PUNCT = re.compile(r"[,.;:#'\"`]+")
RE_SPACE = re.compile(r"\s+")

# Written several ways on every card, and never meaningfully. Applied as whole
# words only, so "Broad Street" does not become "Broad st" via "Broadstreet".
ABBREVIATIONS = {
    "road": "rd", "street": "st", "avenue": "ave", "boulevard": "blvd",
    "lane": "ln", "drive": "dr", "highway": "hwy", "building": "bldg",
    "floor": "fl", "suite": "ste", "unit": "unit", "number": "no",
    "district": "dist", "province": "prov", "industrial": "ind",
    "zone": "zn", "park": "pk", "east": "e", "west": "w", "north": "n",
    "south": "s",
}


class SiteError(ValueError):
    """Base: an address could not be resolved to exactly one site."""


class SiteUnknown(SiteError):
    """No registered site claims this address. Never guess one."""


class SiteAmbiguous(SiteError):
    """More than one site claims it. Picking either would misprice silently."""


def normalize_address(value: str) -> str:
    """Strip the noise that is not identity, and nothing else.

    Whitespace, case, punctuation and the handful of words every card spells
    two ways. It deliberately does NOT reorder parts, drop a postcode or guess
    at a country: those change which place is meant.
    """
    text = RE_PUNCT.sub(" ", str(value or ""))
    text = RE_SPACE.sub(" ", text).strip().casefold()
    if not text:
        return ""
    return " ".join(ABBREVIATIONS.get(word, word) for word in text.split())


def load_registry(source) -> dict:
    """Read a site registry, and refuse one that cannot answer unambiguously.

    Returns {normalized alias -> [site_id, ...]}. An alias claimed by several
    sites is kept with all of them rather than resolved here: the ambiguity is
    real, and it has to surface at the point of use with the candidates named.
    """
    if isinstance(source, (str, pathlib.Path)):
        doc = yaml.safe_load(pathlib.Path(source).read_text(encoding="utf-8")) or {}
    else:
        doc = source or {}

    index: dict[str, list[str]] = {}
    ids: set[str] = set()
    for entry in doc.get("sites") or []:
        site_id = str(entry.get("site_id") or "").strip()
        if not site_id:
            raise SiteError("every site needs a site_id")
        if site_id in ids:
            raise SiteError(f"duplicate site_id: {site_id}")
        ids.add(site_id)

        aliases = entry.get("aliases") or []
        if not aliases:
            raise SiteError(
                f"{site_id}: a site with no aliases can never be resolved. "
                "List the address as each card and invoice writes it.")
        for alias in aliases:
            key = normalize_address(alias)
            if not key:
                raise SiteError(f"{site_id}: empty alias")
            if site_id not in index.setdefault(key, []):
                index[key].append(site_id)
    return index


def resolve_site(address: str, index: dict) -> str:
    """The one site this address names, or raise.

    Raising is the point. An unregistered address is a gap a human closes by
    adding one line; a guess is a mispriced invoice nobody ever sees.
    """
    key = normalize_address(address)
    if not key:
        raise SiteUnknown("no address given")

    hits = index.get(key)
    if not hits:
        raise SiteUnknown(
            f"no registered site is written {address!r}. Add it as an alias of "
            "the site it belongs to -- do not add a new site unless it is one.")
    if len(hits) > 1:
        raise SiteAmbiguous(
            f"{address!r} names {len(hits)} sites ({', '.join(sorted(hits))}). "
            "Pricing differs between them, so this cannot be decided here: the "
            "card or invoice has to say which, or the alias has to go.")
    return hits[0]


def describe(address: str, index: dict) -> dict:
    """resolve_site without raising, for reporting over a batch of rows."""
    try:
        return {"site_id": resolve_site(address, index), "outcome": "resolved",
                "reason": ""}
    except SiteAmbiguous as exc:
        return {"site_id": None, "outcome": "ambiguous", "reason": str(exc)}
    except SiteUnknown as exc:
        return {"site_id": None, "outcome": "unknown", "reason": str(exc)}
