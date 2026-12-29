"""Tests for the local rate coverage tool.

"Covered" must mean the same thing here as in resolution, so these assert the
delegation holds rather than re-implementing the rule.
"""
from __future__ import annotations

import pathlib
import sys

import pytest
import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import rate_inventory as RI  # noqa: E402


def write(tmp_path: pathlib.Path, name: str, rows: list[dict]) -> pathlib.Path:
    p = tmp_path / name
    p.write_text(yaml.dump({"rows": rows}, allow_unicode=True), encoding="utf-8")
    return p


def row(**kw) -> dict:
    base = dict(
        row_type="rate", status="approved", domain="logistics",
        rate_card_id="rc-1", carrier_id="acme", entity_id="acme_hk",
        service="FCL", lane_key="CNSHA-NLRTM", currency="USD",
        precedence=20, effective_from="2026-01-01", effective_to="2026-12-31",
        provenance={"source_document_hash": "abc123"},
    )
    base.update(kw)
    return base


def test_empty_directory_is_not_an_error(tmp_path):
    assert RI.load_rows(tmp_path) == []
    assert RI.cmd_list([]) == 0


def test_rows_load_from_several_files(tmp_path):
    write(tmp_path, "a.yaml", [row(rate_card_id="rc-a")])
    write(tmp_path, "b.yaml", [row(rate_card_id="rc-b", lane_key="CNSHA-DEHAM")])
    rows = RI.load_rows(tmp_path)
    assert {r["rate_card_id"] for r in rows} == {"rc-a", "rc-b"}
    assert all("_file" in r for r in rows)


def test_non_rate_rows_are_ignored(tmp_path):
    write(tmp_path, "a.yaml", [
        row(),
        {"row_type": "alias_proposal", "as_written": "ACME (HK) Ltd"},
        {"row_type": "surcharge", "charge_type": "BAF", "basis": "per_teu"},
    ])
    assert len(RI.load_rows(tmp_path)) == 1


def test_seen_matches_on_content_hash(tmp_path):
    doc = tmp_path / "annex.xlsx"
    doc.write_bytes(b"pretend spreadsheet")
    digest = RI.file_hash(doc)

    rows = [row(provenance={"source_document_hash": digest})]
    assert digest in RI.seen_hashes(rows)
    # A different document with the same name is a different hash.
    doc.write_bytes(b"pretend spreadsheet, revised")
    assert RI.file_hash(doc) not in RI.seen_hashes(rows)


def test_covers_delegates_to_resolution(tmp_path):
    import resolution as R
    rows = [row()]
    q = R.Query(carrier_as_billed="", entity_as_billed="", service="FCL",
                lane_key="CNSHA-NLRTM", currency="USD", shipment_date="2026-06-01",
                carrier_id="acme", entity_id="acme_hk")
    assert R.resolve_rate(q, [RI.to_rate_row(r) for r in rows])["outcome"] == "resolved"

    # Outside the validity period the same lane is not covered, and the gap
    # names the date rather than claiming the lane is missing.
    q_late = R.Query(carrier_as_billed="", entity_as_billed="", service="FCL",
                     lane_key="CNSHA-NLRTM", currency="USD",
                     shipment_date="2027-03-01",
                     carrier_id="acme", entity_id="acme_hk")
    out = R.resolve_rate(q_late, [RI.to_rate_row(r) for r in rows])
    assert out["outcome"] == "no_match"
    assert out["gap"]["reason"] == "no_rate_for_date"


def test_overlapping_validity_is_a_conflict(tmp_path):
    rows = [
        row(rate_card_id="rc-old", effective_from="2026-01-01", effective_to="2026-12-31"),
        row(rate_card_id="rc-new", effective_from="2026-06-01", effective_to="2027-05-31"),
    ]
    pairs = RI.find_conflicts(rows)
    assert len(pairs) == 1
    assert {p["rate_card_id"] for p in pairs[0]} == {"rc-old", "rc-new"}


def test_a_proper_supersede_is_not_a_conflict():
    """The renewal pattern: old row ends the day before the new one starts."""
    rows = [
        row(rate_card_id="rc-old", effective_from="2026-01-01", effective_to="2026-05-31"),
        row(rate_card_id="rc-new", effective_from="2026-06-01", effective_to="2026-12-31"),
    ]
    assert RI.find_conflicts(rows) == []


def test_different_lanes_never_conflict():
    rows = [
        row(rate_card_id="rc-a", lane_key="CNSHA-NLRTM"),
        row(rate_card_id="rc-b", lane_key="CNSHA-DEHAM"),
    ]
    assert RI.find_conflicts(rows) == []


def test_a_spot_quote_does_not_conflict_with_a_contract_rate():
    """Different precedence layers are meant to coexist."""
    rows = [
        row(rate_card_id="rc-annex", precedence=20),
        row(rate_card_id="rc-spot", precedence=10, quote_ref="Q-1",
            effective_from="2026-03-01", effective_to="2026-03-31"),
    ]
    assert RI.find_conflicts(rows) == []


def test_conflicts_exit_code_signals_a_problem(tmp_path, capsys):
    rows = [
        row(rate_card_id="rc-old"),
        row(rate_card_id="rc-new", effective_from="2026-06-01", effective_to="2027-01-31"),
    ]
    assert RI.cmd_conflicts(rows) == 1
    assert RI.cmd_conflicts([row()]) == 0


def test_a_directory_outside_the_repository_works(tmp_path):
    """Real rate files live outside this repo, so this is the normal case."""
    write(tmp_path, "a.yaml", [row()])
    rows = RI.load_rows(tmp_path)
    assert len(rows) == 1
    assert rows[0]["_file"].endswith("a.yaml")


def test_a_malformed_draft_file_does_not_crash_the_tool(tmp_path):
    (tmp_path / "bad.yaml").write_text("rows: not-a-list\n", encoding="utf-8")
    (tmp_path / "empty.yaml").write_text("", encoding="utf-8")
    write(tmp_path, "good.yaml", [row()])
    assert len(RI.load_rows(tmp_path)) == 1


# --- what the overlaps actually are -------------------------------------------

def test_different_container_types_are_not_a_conflict():
    """A card flattens 20GP, 40GP and 40HC into three rows on one lane. They
    price different things, so they are not in conflict -- leaving container
    type out of the key reported every such lane as an overlap."""
    rows = [row(rate_card_id=f"ct-{ct}", container_type=ct)
            for ct in ("20GP", "40GP", "40HC")]
    assert RI.find_conflicts(rows) == []


def test_the_same_container_type_twice_is_a_conflict():
    rows = [row(rate_card_id="a", container_type="20GP"),
            row(rate_card_id="b", container_type="20GP",
                effective_from="2026-06-01", effective_to="2027-01-31")]
    assert len(RI.find_conflicts(rows)) == 1


def test_weight_breaks_also_distinguish_rows():
    rows = [row(rate_card_id=f"b{kg}", min_kg=kg) for kg in (45, 100, 300)]
    assert RI.find_conflicts(rows) == []


def test_only_dimensions_actually_present_enter_the_key():
    """A row set carrying no container type must not key on an empty string
    and silently stop detecting real overlaps."""
    plain = [row(rate_card_id="a"), row(rate_card_id="b")]
    assert RI.present_dimensions(plain) == []
    assert len(RI.find_conflicts(plain)) == 1


def test_differing_fields_ignores_validity_and_per_row_noise():
    a = row(rate_card_id="a", container_type="20GP")
    b = row(rate_card_id="b", container_type="20GP",
            effective_from="2026-03-01", flags=["x"], _file="other.yaml")
    assert RI.differing_fields(a, b) == []


def test_differing_fields_names_a_dimension_outside_the_key():
    """The model-problem case: two rows alike except for something the key
    does not know about."""
    a = row(rate_card_id="a", shipment_mode="direct")
    b = row(rate_card_id="b", shipment_mode="transhipment")
    assert RI.differing_fields(a, b) == ["shipment_mode"]


def test_true_duplicates_differ_in_nothing():
    a = row(rate_card_id="a")
    b = row(rate_card_id="b")
    assert RI.differing_fields(a, b) == []


def test_explain_returns_non_zero_so_it_can_gate_a_batch():
    pairs = RI.find_conflicts([row(rate_card_id="a"), row(rate_card_id="b")])
    assert RI._explain_conflicts(pairs) == 1


# --- an unmapped lane is not a lane -------------------------------------------

def test_unmapped_lanes_do_not_collide_with_each_other():
    """lane_key is "" when a port code never mapped. Keying on it made every
    unmapped row the same lane as every other, so one unmapped destination
    code manufactured an overlap for every pair of origins on the card."""
    rows = [row(rate_card_id=f"c{i}", lane_key="", unique_lane_id=f"FCL_City{i}-CN-NSA-IN")
            for i in range(4)]
    assert RI.find_conflicts(rows) == []
    assert len(RI.unmapped_lanes(rows)) == 4


def test_unmapped_rows_are_reported_not_silently_dropped():
    rows = [row(rate_card_id="a", lane_key="")]
    assert RI.cmd_conflicts(rows) == 1          # non-zero: still not clean


def test_a_mapped_lane_is_still_checked():
    rows = [row(rate_card_id="a", lane_key="CNSHA-INBOM"),
            row(rate_card_id="b", lane_key="CNSHA-INBOM")]
    assert len(RI.find_conflicts(rows)) == 1
    assert RI.unmapped_lanes(rows) == []


# --- prices and volumes are not candidate dimensions --------------------------

def test_prices_are_not_reported_as_a_possible_key_dimension():
    """Two rows differing in price is the definition of a conflict. Offering
    the price as a field that might belong in the key inverts the check."""
    a = row(rate_card_id="a", charges=[{"charge_type": "pickup", "value": 188.5}])
    b = row(rate_card_id="b", charges=[{"charge_type": "pickup", "value": 127.0}])
    assert RI.differing_fields(a, b) == []


def test_volume_statistics_are_not_reported_either():
    a = row(rate_card_id="a", gross_weight_kg=39869.7, volume_cbm=39.87)
    b = row(rate_card_id="b", gross_weight_kg=49446.0, volume_cbm=49.45)
    assert RI.differing_fields(a, b) == []


def test_the_one_scalar_that_matters_is_not_buried():
    a = row(rate_card_id="a", origin_city="Wuxi", gross_weight_kg=39869.7,
            charges=[{"value": 188.5}], container_rates=[{"ocean_freight": 1200}])
    b = row(rate_card_id="b", origin_city="Shanghai", gross_weight_kg=49446.0,
            charges=[{"value": 127.0}], container_rates=[{"ocean_freight": 1100}])
    assert RI.differing_fields(a, b) == ["origin_city"]


def test_row_label_falls_back_when_there_is_no_rate_card_id():
    assert RI.row_label({"unique_lane_id": "FCL_Wuxi-CN-NSA-IN"}) == "FCL_Wuxi-CN-NSA-IN"
    assert RI.row_label({"lane_key": "CNSHA-INBOM"}) == "CNSHA-INBOM"
    assert RI.row_label({}) == "?"


# --- which forwarder, which file, what the cell held ---------------------------

def test_a_loose_code_is_safe_to_map():
    kind, _ = RI.classify_place("NSA", "FCL")
    assert kind == "LOOSE CODE"


def test_a_valid_code_says_so_rather_than_sending_the_reviewer_hunting():
    """A row can be unmapped because of its destination while its origin is
    fine. Reporting the good end as a problem wastes the review."""
    kind, _ = RI.classify_place("CNSHA", "FCL")
    assert kind == "ALREADY VALID"


def test_an_iata_code_is_valid_for_air_and_loose_for_sea():
    assert RI.classify_place("PVG", "AIR")[0] == "ALREADY VALID"
    assert RI.classify_place("PVG", "FCL")[0] == "LOOSE CODE"


def test_a_city_is_not_offered_as_a_safe_mapping():
    kind, advice = RI.classify_place("Wuxi", "FCL")
    assert kind == "PLACE NAME"
    assert "DISCARDS" in advice


def test_junk_and_contaminated_cells_are_extraction_defects_not_mappings():
    assert RI.classify_place("0", "FCL")[0] == "EXTRACTION DEFECT"
    assert RI.classify_place("", "FCL")[0] == "EXTRACTION DEFECT"
    assert RI.classify_place("Shanghai(Fixed)", "FCL")[0] == "EXTRACTION DEFECT"


def test_composite_ids_are_not_classified_as_places():
    """unique_lane_id is row identity. Classifying it reported every row as
    malformed and buried the one field that was."""
    assert not RI.is_place_field("unique_lane_id")
    assert "unique_lane_id" in RI.COMPOSITE_FIELDS


def test_unmapped_report_is_clean_when_every_lane_mapped():
    assert RI.cmd_unmapped([row(rate_card_id="a", lane_key="CNSHA-INBOM")]) == 0


def test_unmapped_report_is_non_zero_when_rows_are_unmapped():
    assert RI.cmd_unmapped([row(rate_card_id="a", lane_key="")]) == 1


# --- one company written several ways -----------------------------------------

def test_two_legal_form_spellings_are_one_company():
    assert (RI.entity_core("jci_johnson_controls_india_private_limited")
            == RI.entity_core("jci_johnson_controls_india_pvt_ltd"))


def test_name_words_are_not_stripped_as_legal_forms():
    """Stripping 'international' or 'group' would merge genuinely different
    companies, which is worse than missing a duplicate."""
    assert RI.entity_core("expeditors_international") == "expeditors international"
    assert RI.entity_core("acme_group") != RI.entity_core("acme_holdings")


def test_the_same_entity_under_two_carriers_is_not_a_split():
    rows = [row(rate_card_id="a", carrier_id="dgf", entity_id="acme_pvt_ltd"),
            row(rate_card_id="b", carrier_id="expeditors", entity_id="acme_pvt_ltd")]
    assert RI.cmd_entities(rows) == 0


def test_a_split_entity_is_reported():
    rows = [row(rate_card_id="a", entity_id="acme_pvt_ltd"),
            row(rate_card_id="b", entity_id="acme_private_limited")]
    assert RI.cmd_entities(rows) == 1


def test_a_mangled_legal_form_is_a_typo():
    assert RI.suffix_typos("jci_thorn_security_hk_ltrd") == ["ltrd"]


def test_a_business_unit_beside_a_valid_legal_form_is_not_a_typo():
    """'eas' is one edit from 'sas', but this id already reads 'pte ltd', so
    it is not missing a legal form and 'eas' is a division."""
    assert RI.suffix_typos("jci_tepg_pte_ltd_vst_eas") == []


def test_two_letter_tokens_are_never_typos():
    """Every two-letter string is one edit from many others: 'hk' would read
    as a misspelling of the Japanese form 'kk'."""
    assert RI.suffix_typos("jci_thorn_security_hk") == []


# --- place fields are discovered, not listed ----------------------------------

def test_unfamiliar_field_names_are_still_recognised_as_places():
    """Every forwarder's extraction names these differently. A hardcoded list
    reported "no place data" for the ones it did not know, which reads in the
    output exactly like an extraction that wrote no port at all."""
    for name in ("quoted_origin_port_code", "origin_port_code", "port_of_loading",
                 "pol", "pod", "loading_port", "origin_city", "destination"):
        assert RI.is_place_field(name), name


def test_a_field_that_merely_contains_the_letters_is_not_a_place():
    assert not RI.is_place_field("policy")
    assert not RI.is_place_field("carrier_id")


def test_composites_and_prices_are_never_place_fields():
    assert not RI.is_place_field("unique_lane_id")
    assert not RI.is_place_field("charges")


def test_when_nothing_reads_as_a_place_the_real_fields_are_shown():
    """Otherwise a reviewer is told there is no port and goes and rewrites a
    profile that was working."""
    rows = [{"gateway_node": "NSA", "shipping_point": "Lubbock",
             "carrier_id": "expeditors", "service": "FCL"}]
    assert RI.place_fields(rows) == []
    assert RI.other_scalar_fields(rows) == ["gateway_node", "shipping_point"]


def test_structural_fields_are_not_offered_as_leads():
    rows = [{"carrier_id": "x", "entity_id": "y", "currency": "USD",
             "gateway_node": "NSA"}]
    assert RI.other_scalar_fields(rows) == ["gateway_node"]


def test_two_pickup_sites_on_one_lane_are_not_a_conflict():
    """Wuxi and Shanghai ship the same port pair at different pre-carriage.
    Both are correct at once -- this is what made a lane overlap itself."""
    rows = [row(rate_card_id="wuxi", origin_site_id="cn_wuxi_01"),
            row(rate_card_id="shanghai", origin_site_id="cn_shanghai_01")]
    assert RI.find_conflicts(rows) == []


def test_the_same_pickup_site_twice_is_still_a_conflict():
    rows = [row(rate_card_id="a", origin_site_id="cn_wuxi_01"),
            row(rate_card_id="b", origin_site_id="cn_wuxi_01")]
    assert len(RI.find_conflicts(rows)) == 1


# --- what --explain must not leave out -------------------------------------------

def _explain(capsys, *pairs):
    RI._explain_conflicts(list(pairs))
    return capsys.readouterr().out


def test_same_key_at_two_prices_is_not_called_a_duplicate(capsys):
    """The old text said to supersede the older set, which could discard the
    rate that is actually in force."""
    a = row(rate_card_id="a", charges=[{"code": "FRT", "rate": 1.10}])
    b = row(rate_card_id="b", charges=[{"code": "FRT", "rate": 1.35}])
    out = _explain(capsys, (a, b))
    assert "DIFFERENT PRICES" in out
    assert "true duplicates" not in out


def test_a_real_duplicate_is_still_called_one(capsys):
    charges = [{"code": "FRT", "rate": 1.10}]
    out = _explain(capsys, (row(rate_card_id="a", charges=charges),
                            row(rate_card_id="b", charges=list(charges))))
    assert "1 are true duplicates" in out
    assert "DIFFERENT PRICES" not in out


def test_nested_and_condition_differences_are_named_not_hidden(capsys):
    a = row(origin_details={"address": "No.1"}, conditions=[])
    b = row(origin_details={"address": "No.2"}, conditions=[{"type": "min"}])
    out = _explain(capsys, (a, b))
    assert "origin_details (1)" in out and "conditions (1)" in out
    assert "true duplicates" not in out


@pytest.mark.parametrize("a, b, expected", [
    ("AIR_Wuxi-CN-Mumbai-IN-DP-JCI IN", "AIR_Wuxi-CN-Pune-IN-DP-JCI IN",
     "Mumbai <> Pune"),
    ("AIR_Shanghai-CN-Bangkok-TH-DP-SEA", "AIR_Shanghai (Bonded)-CN-Bangkok-TH-DP-SEA",
     "Shanghai <> Shanghai (Bonded)"),
    ("AIR_Wuxi-CN-Mumbai-IN-DP-X", "AIR_Suzhou-CN-Pune-IN-DP-X",
     "Suzhou-CN-Pune <> Wuxi-CN-Mumbai"),
    ("AIR_A-CN-B", "AIR_A-CN-B", None),
])
def test_lane_contrast_shows_only_the_part_that_differs(a, b, expected):
    assert RI.lane_contrast(row(unique_lane_id=a), row(unique_lane_id=b)) == expected


# --- show: what was extracted for one lane ------------------------------------

def _show_rows():
    base = {"carrier_id": "acme_air", "service": "AIR", "status": "draft",
            "effective_from": "2026-07-01", "effective_to": "2026-12-31"}
    return [
        {**base, "rate_card_id": "a", "lane_key": "OSL-GRU",
         "unique_lane_id": "AIR_Oslo-NO-Sao Paulo-BR"},
        {**base, "rate_card_id": "b", "lane_key": None,
         "unique_lane_id": "AIR_Oslo West-NO-Sao Paulo-BR"},
        {**base, "rate_card_id": "c", "lane_key": "OSL-GRU", "status": "superseded"},
        {**base, "rate_card_id": "d", "lane_key": "OSL-GRU", "carrier_id": "other"},
    ]


def _ids(rows):
    return [r["rate_card_id"] for r in rows]


def test_a_lane_is_matched_exactly_and_only_for_live_rows_of_that_carrier():
    assert _ids(RI.find_rows(_show_rows(), "acme", "AIR", lane="osl-gru")) == ["a"]


def test_place_names_find_a_row_whose_lane_was_never_mapped():
    assert _ids(RI.find_rows(_show_rows(), "acme", text=["oslo", "paulo"])) == ["a", "b"]


def test_every_word_has_to_appear():
    assert RI.find_rows(_show_rows(), "acme", text=["Oslo", "Lima"]) == []


def test_validity_includes_both_end_days_and_admits_not_knowing():
    row = _show_rows()[0]
    assert RI.in_force(row, "2026-07-01") and RI.in_force(row, "2026-12-31")
    assert RI.in_force(row, "2026-06-30") is False
    assert RI.in_force({**row, "effective_to": None}, "2026-08-01") is None


def _show(capsys, rows, **kw):
    import argparse
    args = argparse.Namespace(**{"carrier": "acme", "service": None, "lane": None,
                                 "text": None, "date": "2026-08-01", **kw})
    code = RI.cmd_show(rows, args)
    return code, capsys.readouterr()


def test_an_unreviewed_row_is_shown_as_unreviewed(capsys):
    code, out = _show(capsys, _show_rows(), lane="OSL-GRU")
    assert code == 0 and "nobody has checked" in out.out


def test_a_lapsed_row_is_shown_but_must_not_price_the_shipment(capsys):
    code, out = _show(capsys, _show_rows(), lane="OSL-GRU", date="2026-03-01")
    assert code == 1 and "must not price this shipment" in out.out


def test_two_rows_in_force_are_never_narrowed_to_one(capsys):
    _, out = _show(capsys, _show_rows(), text=["Oslo"])
    assert "Do not pick one" in out.out and out.out.count("=====") >= 2


def test_a_miss_says_how_to_look_further(capsys):
    code, out = _show(capsys, _show_rows(), lane="OSL-LIM")
    assert code == 1 and "--text" in out.out


def test_a_lane_and_a_real_date_are_required(capsys):
    assert _show(capsys, _show_rows())[0] == 2
    assert _show(capsys, _show_rows(), lane="OSL-GRU", date="1 Aug")[0] == 2
