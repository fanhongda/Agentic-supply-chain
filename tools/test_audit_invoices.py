"""The batch tool, end to end on invented files."""
import csv
import pathlib
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "calc"))

import audit_invoices as T  # noqa: E402

ROW = {"carrier_id": "acme_air", "service": "AIR", "status": "draft",
       "lane_key": "OSL-GRU", "unique_lane_id": "AIR_Oslo-NO-GRU", "currency": "USD",
       "effective_from": "2026-07-01", "effective_to": "2026-12-31",
       "breaks": [{"min_kg": 0, "rate_per_kg": 2}],
       "charges": [{"charge_type": "destination_handling", "basis": "per_shipment",
                    "value": 50}]}


@pytest.fixture
def work(tmp_path):
    def make(rows, **invoices):
        rates, bills = tmp_path / "rates", tmp_path / "bills"
        rates.mkdir()
        bills.mkdir()
        (rates / "r.yaml").write_text(yaml.safe_dump({"rows": rows}), encoding="utf-8")
        for name, changes in invoices.items():
            doc = {**yaml.safe_load(T.TEMPLATE), "invoice_no": name, **changes}
            doc = {k: v for k, v in doc.items() if v is not None}
            (bills / f"{name}.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
        return rates, bills
    return make


def run(rates, *args):
    return T.main(["--rates", str(rates), *map(str, args)])


def test_the_template_is_itself_a_valid_invoice(work, capsys):
    rates, bills = work([ROW], one={})
    assert run(rates, "check", bills / "one.yaml") == 0
    out = capsys.readouterr().out
    assert "1296.00" in out and "+0.00" in out


def test_an_expired_rate_is_told_apart_from_no_rate(work, capsys):
    rates, bills = work([ROW], late={"shipment_date": "2027-02-01"},
                        lost={"lane": "OSL-LIM"})
    run(rates, "batch", "--dir", bills)
    out = capsys.readouterr().out
    assert "not_in_force" in out and "no_rate_row" in out


def test_one_bad_file_does_not_stop_the_batch(work, capsys):
    rates, bills = work([ROW], good={}, bad={"currency": None})
    assert run(rates, "batch", "--dir", bills) == 2
    out = capsys.readouterr().out
    assert "1 invoice(s)" in out and "bad.yaml: currency is missing" in out


def test_a_charge_on_two_invoices_for_one_shipment_is_marked(work, capsys):
    rates, bills = work([ROW], a={}, b={}, c={"transport_doc": "HAWB-0009"})
    run(rates, "batch", "--dir", bills)
    line = next(x for x in capsys.readouterr().out.splitlines() if "possible_duplicate" in x)
    assert line.split()[:2] == ["4", "2"]


def test_a_local_name_wins_and_unknown_names_are_listed(work, capsys):
    lines = [{"name": "Zebra Fee", "amount": 270}, {"name": "Yak Fee", "amount": 1}]
    rates, bills = work([ROW], one={"lines": lines, "tax": None, "total": None})
    (bills / "charge-names.yaml").write_text(
        "AIR: {destination_handling: [zebra fee]}", encoding="utf-8")
    run(rates, "batch", "--dir", bills)
    out = capsys.readouterr().out
    assert "acme_air / AIR: Yak Fee" in out and "Zebra Fee" not in out


def test_a_surcharge_without_a_lane_is_reported_not_dropped(work, capsys):
    notice = {"row_type": "surcharge", "carrier_id": "acme_air", "charge_type": "PSS",
              "basis": "per_kg", "value": 0.1, "currency": "USD", "trade": "Europe - Brazil",
              "effective_from": "2026-07-01", "effective_to": "2026-12-31"}
    line = [{"name": "Peak", "charge_type": "pss", "amount": 64.8}]
    rates, bills = work([ROW, notice], one={"lines": line, "tax": None, "total": None})
    run(rates, "check", bills / "one.yaml")
    assert "surcharge_scope_unclear" in capsys.readouterr().out


def test_a_surcharge_on_this_lane_is_priced(work, capsys):
    notice = {"row_type": "surcharge", "carrier_id": "acme_air", "charge_type": "PSS",
              "basis": "per_kg", "value": 0.1, "currency": "USD", "lane_key": "OSL-GRU",
              "effective_from": "2026-07-01", "effective_to": "2026-12-31"}
    line = [{"name": "Peak", "charge_type": "pss", "amount": 64.8}]
    rates, bills = work([ROW, notice], one={"lines": line, "tax": None, "total": None})
    run(rates, "check", bills / "one.yaml")
    assert "64.80" in capsys.readouterr().out


def test_the_trial_is_scored_against_the_persons_own_answers(work, capsys):
    lines = [{"name": "Air Freight", "amount": 1296, "human": "ok"},
             {"name": "Destination Handling", "amount": 300, "human": "ok"},
             {"name": "Air Freight", "amount": 1296, "human": "dispute"}]
    rates, bills = work([ROW], one={"lines": lines, "tax": None, "total": None})
    run(rates, "batch", "--dir", bills)
    assert "1 agree, 1 missed overcharge(s), 1 false alarm(s)" in capsys.readouterr().out


def test_the_csv_cannot_run_a_formula_in_excel(work, tmp_path):
    line = [{"name": "=1+1", "amount": 5}]
    rates, bills = work([ROW], one={"lines": line, "tax": None, "total": None})
    run(rates, "batch", "--dir", bills, "--csv", tmp_path / "o.csv")
    rows = list(csv.DictReader((tmp_path / "o.csv").open(encoding="utf-8-sig")))
    assert rows[0]["charge"] == "'=1+1"


def test_every_reason_the_audit_can_give_is_explained():
    import re
    text = "".join((ROOT / "calc" / f).read_text(encoding="utf-8")
                   for f in ("invoice_audit.py", "pricing.py"))
    used = set(re.findall(r'(?:_Unpriced\(|reasons"\]\.append\(|reasons\.append\(|"reason": |why = )"(\w+)"', text))
    assert used and used <= set(T.REASONS), used - set(T.REASONS)
