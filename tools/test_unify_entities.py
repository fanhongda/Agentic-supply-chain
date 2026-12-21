"""Settling a company on one spelling must never merge two companies."""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "calc"))

import unify_entities as UE  # noqa: E402

JCI_LONG = "jci_johnson_controls_india_private_limited"
JCI_SHORT = "jci_johnson_controls_india_pvt_ltd"


def row(eid, carrier="dgf"):
    return {"domain": "logistics", "carrier_id": carrier, "entity_id": eid,
            "service": "FCL", "lane_key": "CNSHA-INNSA", "currency": "USD",
            "precedence": 20, "status": "draft",
            "effective_from": "2026-07-01", "effective_to": "2026-12-31"}


def files_of(*rows):
    return {pathlib.Path("d.jsonl"): {"rows": list(rows)}}


# --- what counts as the same company ------------------------------------------

def test_legal_form_spellings_name_one_company():
    assert UE.canonical_core(JCI_LONG) == UE.canonical_core(JCI_SHORT)


def test_a_corrected_typo_names_the_same_company():
    """ltrd is not a legal form, so plain core keeps it; canonical_core drops
    it, which is what lets the correction through."""
    assert (UE.canonical_core("jci_thorn_security_hk_ltrd")
            == UE.canonical_core("jci_thorn_security_hk_ltd"))


def test_two_real_companies_never_agree():
    assert (UE.canonical_core("jci_thorn_security_hk_ltd")
            != UE.canonical_core("jci_tyco_safety_products_india_pvt_ltd"))


# --- what list reports --------------------------------------------------------

def test_one_spelling_under_several_carriers_is_not_a_split():
    seen = UE.survey(files_of(row(JCI_SHORT, "dgf"), row(JCI_SHORT, "jas")))
    assert UE.groups(seen) == {}


def test_two_spellings_are_grouped_under_one_core():
    seen = UE.survey(files_of(row(JCI_LONG), row(JCI_SHORT)))
    found = UE.groups(seen)
    assert list(found) == ["jci johnson controls india"]
    assert sorted(found["jci johnson controls india"]) == sorted([JCI_LONG, JCI_SHORT])


def test_a_lone_spelling_with_a_typo_still_needs_settling():
    seen = UE.survey(files_of(row("jci_thorn_security_hk_ltrd")))
    assert list(UE.groups(seen)) == ["jci thorn security hk"]


def test_a_business_unit_is_not_mistaken_for_a_typo():
    seen = UE.survey(files_of(row("jci_tepg_pte_ltd_vst_eas")))
    assert UE.groups(seen) == {}


# --- the refusals -------------------------------------------------------------

def observed(*ids):
    return UE.survey(files_of(*(row(i) for i in ids)))


def test_settling_on_an_existing_spelling_is_accepted():
    seen = observed(JCI_LONG, JCI_SHORT)
    assert UE.validate_mapping({JCI_LONG: JCI_SHORT, JCI_SHORT: JCI_SHORT},
                               seen) == []


def test_correcting_a_typo_to_an_unused_spelling_is_accepted():
    seen = observed("jci_thorn_security_hk_ltrd")
    assert UE.validate_mapping(
        {"jci_thorn_security_hk_ltrd": "jci_thorn_security_hk_ltd"}, seen) == []


def test_merging_two_companies_is_refused():
    seen = observed("jci_thorn_security_hk_ltrd",
                    "jci_tyco_safety_products_india_pvt_ltd")
    problems = UE.validate_mapping(
        {"jci_thorn_security_hk_ltrd": "jci_tyco_safety_products_india_pvt_ltd"},
        seen)
    assert len(problems) == 1 and "different companies" in problems[0]


def test_inventing_a_spelling_with_no_typo_to_fix_is_refused():
    """Renaming a correct id to a new one creates a third entity that no
    invoice will carry."""
    seen = observed(JCI_SHORT)
    problems = UE.validate_mapping({JCI_SHORT: "jci_johnson_controls_india_co"},
                                   seen)
    assert len(problems) == 1 and "not a spelling any row uses" in problems[0]


def test_an_entity_no_row_carries_is_refused():
    assert "no rows carry" in UE.validate_mapping(
        {"acme_ltd": "acme_pvt_ltd"}, observed(JCI_SHORT))[0]
