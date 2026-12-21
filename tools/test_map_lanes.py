"""Mapping a loose code must be a spelling fix and nothing more."""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "calc"))

import map_lanes as ML  # noqa: E402


def row(**kw):
    base = {"domain": "logistics", "carrier_id": "dgf", "entity_id": "jci_in",
            "service": "FCL", "lane_key": "", "currency": "USD",
            "precedence": 20, "status": "draft",
            "effective_from": "2026-07-01", "effective_to": "2026-12-31"}
    base.update(kw)
    return base


def files_of(*rows):
    return {pathlib.Path("d.jsonl"): {"rows": list(rows)}}


# --- finding the codes --------------------------------------------------------

def test_a_code_repeated_down_a_card_is_one_decision():
    found = ML.loose_codes(files_of(
        *[row(quoted_destination_port_code="NSA",
              unique_lane_id=f"FCL_City{i}-CN-NSA-IN-DP") for i in range(5)]))
    assert set(found) == {"NSA"}
    assert found["NSA"]["rows"] == 5


def test_the_lanes_are_shown_so_the_country_can_be_read_off():
    """The country is not inferred: a reviewer reads it from the lane."""
    found = ML.loose_codes(files_of(
        row(quoted_origin_port_code="PEN",
            unique_lane_id="FCL_Simpang Ampat-MY-SHA-CN-DP-SDC")))
    assert "FCL_Simpang Ampat-MY-SHA-CN-DP-SDC" in found["PEN"]["lanes"]


def test_a_valid_code_is_not_offered_for_mapping():
    assert ML.loose_codes(files_of(
        row(quoted_origin_port_code="CNSHA",
            quoted_destination_port_code="INNSA"))) == {}


def test_a_row_that_already_has_a_key_is_left_alone():
    assert ML.loose_codes(files_of(
        row(lane_key="CNSHA-INNSA", quoted_destination_port_code="NSA"))) == {}


def test_a_code_appearing_at_both_ends_is_still_one_decision():
    found = ML.loose_codes(files_of(
        row(quoted_origin_port_code="SHA", unique_lane_id="FCL_SHA-CN-NSA-IN-PP"),
        row(quoted_destination_port_code="SHA",
            unique_lane_id="FCL_Simpang Ampat-MY-SHA-CN-DP")))
    assert found["SHA"]["ends"] == {"origin", "destination"}


# --- the refusals -------------------------------------------------------------

OBSERVED = {"NSA": {}, "SHA": {}}


def test_a_country_prefix_expansion_is_accepted():
    assert ML.validate_mapping({"NSA": "INNSA", "SHA": "CNSHA"}, OBSERVED) == []


def test_a_target_that_is_a_different_place_is_refused():
    """NSA -> CNSHA moves the cargo from Nhava Sheva to Shanghai, and nothing
    downstream would say so."""
    problems = ML.validate_mapping({"NSA": "CNSHA"}, OBSERVED)
    assert len(problems) == 1
    assert "different place" in problems[0]


def test_a_code_not_seen_in_the_rows_is_refused():
    assert "not a loose code" in ML.validate_mapping({"WUXI": "CNSHA"}, OBSERVED)[0]


def test_a_target_that_is_not_a_code_is_refused():
    assert "not a UN/LOCODE" in ML.validate_mapping({"NSA": "Nhava Sheva"},
                                                    OBSERVED)[0]


# --- rebuilding the key -------------------------------------------------------

def test_the_key_is_rebuilt_once_both_ends_are_valid():
    r = row(quoted_origin_port_code="CNSHA", quoted_destination_port_code="NSA")
    ML.apply_to_row(r, {"NSA": "INNSA"}, "jfanhon", "2026-12-21")
    assert rebuild(r) == "CNSHA-INNSA"


def rebuild(r):
    key, _ = ML.rebuild_key(r)
    return key


def test_a_door_lane_gets_no_key_and_says_why():
    """Stockport and Lubbock are not ports. There is nothing to map, and
    folding them into the port they sail from is the model decision in 7c."""
    key, why = ML.rebuild_key(row(quoted_destination_port_code="SGSIN",
                                  unique_lane_id="LCL_Stockport-UK-Singapore-SG-DD"))
    assert key is None
    assert "no origin code" in why and "door-to-door" in why


def test_the_substitution_is_recorded_on_the_row():
    r = row(quoted_destination_port_code="NSA")
    assert ML.apply_to_row(r, {"NSA": "INNSA"}, "jfanhon", "2026-12-21")
    entry = r["provenance"]["lane_mappings"][0]
    assert (entry["was"], entry["now"], entry["mapped_by"]) == \
        ("NSA", "INNSA", "jfanhon")


def test_a_valid_code_is_never_substituted():
    r = row(quoted_origin_port_code="CNSHA")
    assert not ML.apply_to_row(r, {"CNSHA": "CNSHK"}, "jfanhon", "2026-12-21")
    assert r["quoted_origin_port_code"] == "CNSHA"


@pytest.mark.parametrize("field,end", [
    ("quoted_origin_port_code", "origin"), ("pol", "origin"),
    ("port_of_loading", "origin"), ("quoted_destination_port_code", "destination"),
    ("pod", "destination"), ("discharge_port", "destination"),
])
def test_which_end_a_field_names(field, end):
    assert ML.end_of(field) == end
