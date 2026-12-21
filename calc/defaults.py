"""Contract parameters taken from industry convention when a contract is silent.

Rank 3 of the precedence ladder in SKILL.md: contract or quote, then the
carrier's notice, then these. A default never overrides a stated value; it only
fills a gap that would otherwise make a rate unusable.

The point of the module is not the numbers -- it is that every value carries
where it came from. A figure argued with a carrier has to be defensible, and
"the industry convention is 6000" is a weaker position than "your annex says
6000". Code that returns a bare number cannot tell the report which one it has.
"""
from __future__ import annotations

import pathlib

import yaml

CONFIG = pathlib.Path(__file__).resolve().parent.parent / "config" / "contract-defaults.yaml"


class DefaultsError(ValueError):
    pass


def load(path: pathlib.Path | None = None) -> dict:
    return yaml.safe_load((path or CONFIG).read_text(encoding="utf-8"))


def resolve_parameter(service: str, parameter: str, stated_value=None,
                      config: dict | None = None) -> dict:
    """The value to use, and where it came from.

    source is one of:
      contract        the rate card or contract stated it
      default         taken from config/contract-defaults.yaml
      not_applicable  the parameter has no meaning for this service, so a flag
                      asking for it is a mis-flag rather than a decision
      missing         nothing stated and no default applies -- still a blocker
    """
    cfg = config or load()

    if stated_value is not None:
        return {"value": stated_value, "source": "contract", "confidence": "high",
                "why": "stated in the contract or rate card"}

    na = (cfg.get("not_applicable") or {}).get(service)
    if na and parameter in (na.get("parameters") or []):
        return {"value": None, "source": "not_applicable", "confidence": None,
                "why": na.get("why", "").strip()}

    never = (cfg.get("never_default") or {}).get(service)
    if never and parameter in (never.get("parameters") or []):
        return {"value": None, "source": "missing", "confidence": None,
                "why": never.get("why", "").strip()}

    entry = ((cfg.get("defaults") or {}).get(service) or {}).get(parameter)
    if not entry:
        return {"value": None, "source": "missing", "confidence": None,
                "why": f"no default is defined for {parameter} on {service}"}

    return {"value": entry["value"], "source": "default",
            "confidence": entry.get("confidence", "medium"),
            "why": entry.get("why", "").strip()}


def describe(resolved: dict, parameter: str) -> str:
    """One line for the report's "Basis & rate used" column.

    A defaulted value must read as a defaulted value. Showing it the same way
    as a contractual one is how an assumption ends up in a dispute letter.
    """
    if resolved["source"] == "contract":
        return f"{parameter} {resolved['value']} (per contract)"
    if resolved["source"] == "default":
        return (f"{parameter} {resolved['value']} "
                f"(industry default, not stated in contract)")
    if resolved["source"] == "not_applicable":
        return f"{parameter} does not apply to this service"
    return f"{parameter} not established"


def blocks_approval(service: str, parameter: str, stated_value=None,
                    config: dict | None = None) -> bool:
    """Whether a missing parameter should still stop a row being approved."""
    return resolve_parameter(service, parameter, stated_value, config)["source"] == "missing"


def not_applicable(service: str, parameter: str, config: dict | None = None) -> bool:
    """Whether a flag asking for this parameter is a mis-flag on this service."""
    return (resolve_parameter(service, parameter, None, config)["source"]
            == "not_applicable")
