"""An invoice audit must keep what the figures say apart from what may be claimed."""
from __future__ import annotations

from decimal import Decimal

import pytest

import invoice_audit as A

NAMES = {"air freight": ["freight"], "handling": ["destination_handling"],
         "export clearance": ["export_customs"],
         "handling and delivery": ["destination_handling", "destination_delivery"]}
TERMS = {"FCA": ["export_customs"], "EXW": []}


def row(**kw):
    return {"status": "approved", "currency": "USD",
            "breaks": [{"min_kg": 0, "rate_per_kg": 2}],
            "charges": [
                {"charge_type": "destination_handling", "basis": "per_shipment", "value": 40},
                {"charge_type": "destination_delivery", "basis": "per_shipment", "value": 60},
                {"charge_type": "export_customs", "basis": "per_shipment", "value": 30}],
            **kw}


def invoice(*lines, **kw):
    return {"currency": "USD", "incoterm": "EXW", "bill_to": "buyer",
            "measures": {"billed_weight_kg": 100},
            "lines": [dict(zip(("name", "amount"), ln[:2]), **(ln[2] if len(ln) > 2 else {}))
                      for ln in lines], **kw}


def audit(inv, *rows):
    return A.audit(inv, list(rows), [], NAMES, TERMS)


def test_a_reviewed_rate_that_agrees_is_ok():
    out = audit(invoice(("Air Freight", 200), ("HANDLING", 40), total=240), row())
    assert out["verdict"] == "ok" and not out["reasons"]


def test_an_unreviewed_rate_supports_neither_ok_nor_dispute():
    out = audit(invoice(("Air Freight", 200), ("Handling", 70)), row(status="draft"))
    assert [ln["comparison"] for ln in out["lines"]] == ["match", "over"]
    assert {ln["verdict"] for ln in out["lines"]} == {"ask"}
    assert [A.leaning(ln) for ln in out["lines"]] == ["ok", "dispute"]


def test_an_overcharge_is_disputed_with_its_tax():
    out = audit(invoice(("Handling", 140, {"taxable": True}),
                        tax={"percent": 18, "amount": 25.2, "parts": 2}), row())
    assert out["verdict"] == "dispute"
    assert out["over_total"] == Decimal("118.00")
    assert out["tax"]["verdict"] == "ask" and "tax_base_open" in out["tax"]["reasons"]


def test_an_unknown_name_is_not_matched_to_something_similar():
    line = audit(invoice(("Handling fee", 40)), row())["lines"][0]
    assert line["reasons"] == ["charge_name_unknown"] and line["expected"] is None


def test_a_line_may_cover_two_charges():
    line = audit(invoice(("Handling and Delivery", 100)), row())["lines"][0]
    assert line["comparison"] == "match"


def test_one_missing_part_leaves_the_whole_line_unpriced():
    r = row(charges=[{"charge_type": "destination_handling", "basis": "per_shipment",
                      "value": 40}])
    line = audit(invoice(("Handling and Delivery", 100)), r)["lines"][0]
    assert line["expected"] is None and line["reasons"] == ["charge_not_on_card"]


def test_rows_that_agree_on_a_line_settle_that_line_only():
    other = row(breaks=[{"min_kg": 0, "rate_per_kg": 3}])
    freight, handling = audit(invoice(("Air Freight", 200), ("Handling", 40)),
                              row(), other)["lines"]
    assert freight["reasons"] == ["several_rates"] and freight["alternatives"] == ["200.0", "300.0"]
    assert handling["comparison"] == "match"


def test_converted_amounts_allow_one_minor_unit_of_the_card_currency():
    # 0.01 on the card is 0.90 on the invoice, so 0.80 apart is rounding.
    inv = invoice(("Handling", 3600.8), currency="INR", exchange_rate=90)
    assert audit(inv, row())["lines"][0]["comparison"] == "match"
    inv = invoice(("Handling", 3602), currency="INR", exchange_rate=90)
    assert audit(inv, row())["lines"][0]["comparison"] == "over"


def test_no_exchange_rate_means_not_compared():
    line = audit(invoice(("Handling", 3600), currency="INR"), row())["lines"][0]
    assert line["comparison"] is None and line["reasons"] == ["no_exchange_rate"]


def test_an_unverified_exchange_rate_keeps_the_invoice_open():
    inv = invoice(("Handling", 3600), currency="INR", exchange_rate=90)
    out = audit(inv, row())
    assert out["lines"][0]["verdict"] == "ok" and out["verdict"] == "ask"


def test_the_markup_is_measured_against_the_published_rate():
    inv = invoice(("Handling", 3600), currency="INR", exchange_rate=90, reference_rate=80)
    fx = audit(inv, row())["fx"]
    assert (fx["percent"], fx["amount"]) == (Decimal("12.50"), Decimal("400.00"))


def test_a_seller_cost_priced_for_this_buyer_is_a_question():
    out = audit(invoice(("Export clearance", 30), incoterm="FCA Oslo"), row())
    assert out["lines"][0]["verdict"] == "ask"
    assert "seller_pays_under_incoterm" in out["lines"][0]["reasons"]


def test_a_seller_cost_the_card_does_not_price_is_disputed():
    out = audit(invoice(("Export clearance", 30), incoterm="FCA"), row(charges=[]))
    assert out["lines"][0]["verdict"] == "dispute"


def test_an_incoterm_flag_never_softens_an_overcharge():
    out = audit(invoice(("Export clearance", 99), incoterm="FCA"), row())
    assert out["lines"][0]["verdict"] == "dispute"


def test_a_total_that_does_not_add_up_is_a_dispute():
    out = audit(invoice(("Handling", 40), total=45), row())
    assert out["verdict"] == "dispute" and "total_does_not_add_up" in out["reasons"]


@pytest.mark.parametrize("amount", ["1,200", None, True, float("nan")])
def test_an_unreadable_amount_is_refused(amount):
    with pytest.raises(A.InvoiceError):
        audit(invoice(("Handling", amount)), row())
