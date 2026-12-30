"""Price real invoices from the extracted rate drafts, one or a whole folder.

  python tools/audit_invoices.py template > trial-invoices/first.yaml
  python tools/audit_invoices.py check trial-invoices/first.yaml
  python tools/audit_invoices.py batch --csv trial-invoices/summary.csv

Reading the PDF is somebody else's job (Copilot, or a person): it writes down
what the invoice says, in the shape `template` prints. Everything after that is
arithmetic, so the same file always gives the same answer.

The folder holds commercial data. `trial-invoices/` is gitignored; keep the
files there. Nothing here writes to the drafts.
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import pathlib
import sys

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "calc"))
sys.path.insert(0, str(ROOT / "tools"))

import draft_store as DS  # noqa: E402
import invoice_audit as A  # noqa: E402
import rate_inventory as RI  # noqa: E402

DEFAULT_INVOICES = ROOT / "trial-invoices"
LOCAL_NAMES = "charge-names.yaml"

TEMPLATE = """\
# One file per invoice. Write what the documents say; leave out what they do not.
invoice_no: INV-0001
carrier: acme_air            # carrier id as `rate_inventory.py list` prints it
service: AIR                 # AIR, LCL or FCL
lane: OSL-GRU                # the lane key, or use lane_text: [Oslo, Sao Paulo]
# entity_id: acme_br         # only when several entities have rates on the lane
shipment_date: "2026-08-20"  # flight or on-board date, not the invoice date
transport_doc: HAWB-0001     # so invoices for one shipment are read together
incoterm: FCA                # from the commercial invoice
bill_to: buyer               # buyer or seller
currency: BRL                # currency of the line amounts
exchange_rate: 5.4           # 1 unit of card currency in invoice currency
# reference_rate: 5.3        # published rate for the invoice date, if looked up
measures:
  billed_weight_kg: 120
  # gross_weight_kg: 118     # sea: with volume_cbm this gives the W/M quantity
  # volume_cbm: 0.7
  # containers: {40HC: 1}
  # days: {destination_storage: 2}
lines:
  - {name: Air Freight, amount: 1296.00}
  # charge_type names the charge on the card when the invoice name is unclear.
  # taxable: true puts the line in the tax base.
  # local_only: true marks a charge quoted in the invoice currency, not converted.
  # human: ok | dispute | ask   is your own answer, for scoring the trial.
  - {name: Destination Handling, amount: 270.00, taxable: true, human: ok}
tax: {percent: 18, amount: 48.60, parts: 2}
total: 1614.60
"""

# What each reason asks for, and of whom. Codes, because they are counted.
REASONS = {
    "charge_name_unknown": "map the invoice's charge name to the card's",
    "charge_not_on_card": "the card has no such charge; ask for the agreed rate",
    "surcharge_scope_unclear": "a surcharge row exists but does not say which lanes",
    "no_rate_row": "no rate row for this carrier and lane",
    "not_in_force": "a rate exists, but not for the shipment date",
    "several_rates": "several rows in force price this differently",
    "rate_not_reviewed": "the figures come from an unreviewed draft",
    "over_rate": "billed above the card",
    "under_rate": "billed below the card",
    "zero_on_card": "the card shows 0 and does not say what 0 means",
    "no_price": "the card row has no price for this",
    "unreadable_price": "the card holds text where a price should be",
    "negative_price": "the card holds a negative price",
    "no_basis": "the card gives no charge basis",
    "basis_not_supported": "this charge basis is not computed yet",
    "missing_measure": "the invoice file lacks a weight, volume or count",
    "free_time_unclear": "free time is written as text",
    "listed_twice": "the card prices this charge twice",
    "included_elsewhere": "the card says this is inside another charge",
    "at_actuals": "billed at cost; ask for the supporting receipt",
    "no_exchange_rate": "no exchange rate on the invoice file",
    "currency_not_stated": "the currency is missing on one side",
    "exchange_rate_not_verified": "no published rate to compare with",
    "exchange_rate_markup": "the exchange rate is above the published one",
    "seller_pays_under_incoterm": "the term leaves this charge with the seller",
    "no_incoterm": "no Incoterm on file",
    "incoterm_unknown": "the Incoterm is not one we know",
    "tax_arithmetic": "the tax is not its base times its rate",
    "tax_base_open": "the tax is right only if its base is",
    "tax_base_not_stated": "no line is marked taxable",
    "total_does_not_add_up": "the lines and tax do not make the total",
    "total_not_checked": "lines in more than one currency",
    "possible_duplicate": "the same charge is on another invoice for this shipment",
}
MARK = {"ok": "OK", "dispute": "DISPUTE", "ask": "ASK"}


def load_names(folder: pathlib.Path, service: str) -> dict:
    """Folded invoice name -> charge types, the local file winning."""
    out: dict[str, list[str]] = {}
    for path in (ROOT / "config" / LOCAL_NAMES, folder / LOCAL_NAMES):
        if not path.is_file():
            continue
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        table: dict[str, list[str]] = collections.defaultdict(list)
        for kind, names in (doc.get(service.upper()) or {}).items():
            for name in names or []:
                table[A.fold(name)].append(kind)
        out.update(table)
    return out


def load_surcharges(directory: pathlib.Path) -> list[dict]:
    try:
        found = DS.discover(directory)
    except DS.DraftStoreError:
        return []
    return [r for rows in found.values() for r in rows
            if r.get("row_type") == "surcharge"
            and r.get("status", "draft") in ("draft", "in_review", "approved")]


def candidates(invoice: dict, rows: list[dict]) -> tuple[list[dict], str | None]:
    """Rows that could price this invoice, or why there are none."""
    found = RI.find_rows(rows, invoice["carrier"], invoice.get("service"),
                         invoice.get("lane"), invoice.get("lane_text"))
    for field in ("entity_id", "unique_lane_id"):
        if invoice.get(field):
            found = [r for r in found if r.get(field) == invoice[field]]
    if not found:
        return [], "no_rate_row"
    live = [r for r in found if RI.in_force(r, invoice["shipment_date"])]
    if not live:
        return [], "not_in_force"
    quote = invoice.get("quote_ref")
    if quote and any(r.get("quote_ref") == quote for r in live):
        return [r for r in live if r.get("quote_ref") == quote], None
    # A contract outranks a public tariff. A quote nobody cited stays in, as a
    # rival: whether it applies is not known.
    if any(int(r.get("precedence", 20)) <= 20 for r in live):
        live = [r for r in live if int(r.get("precedence", 20)) <= 20]
    return live, None


def read_invoice(path: pathlib.Path) -> dict:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise A.InvoiceError(f"not readable as YAML: {exc}") from exc
    if not isinstance(doc, dict):
        raise A.InvoiceError("not an invoice file")
    for field in ("carrier", "service", "shipment_date", "currency", "lines"):
        if not doc.get(field):
            raise A.InvoiceError(f"{field} is missing")
    if not (doc.get("lane") or doc.get("lane_text")):
        raise A.InvoiceError("lane or lane_text is missing")
    if isinstance(doc.get("lane_text"), str):
        doc["lane_text"] = [doc["lane_text"]]
    doc["shipment_date"] = str(doc["shipment_date"])[:10]
    try:
        dt.date.fromisoformat(doc["shipment_date"])
    except ValueError as exc:
        raise A.InvoiceError("shipment_date must be YYYY-MM-DD") from exc
    doc.setdefault("invoice_no", path.stem)
    return doc


def run(path: pathlib.Path, rows: list[dict], surcharges: list[dict]) -> dict:
    invoice = read_invoice(path)
    live, why = candidates(invoice, rows)
    invoice["_no_row"] = why
    lanes = {r.get("lane_key") for r in live}
    service = str(invoice["service"]).upper()
    extra, unplaced = [], set()
    for s in surcharges:
        if (invoice["carrier"].lower() not in str(s.get("carrier_id") or "").lower()
                or not RI.in_force(s, invoice["shipment_date"])
                or str(s.get("service") or service).upper() != service):
            continue
        if s.get("lane_type") == "global" or (s.get("lane_key") and s["lane_key"] in lanes):
            extra.append(s)
        elif not s.get("lane_key"):
            # A trade-level notice. Whether this lane is in that trade is not
            # something to infer, but it must not vanish either.
            unplaced.add(str(s.get("charge_type")).lower())
    invoice["_unplaced"] = unplaced
    incoterms = yaml.safe_load((ROOT / "config" / "incoterm-charges.yaml")
                               .read_text(encoding="utf-8"))
    out = A.audit(invoice, live, extra, load_names(path.parent, invoice["service"]),
                  incoterms)
    out.update(path=path, carrier=invoice["carrier"], service=invoice["service"],
               transport_doc=invoice.get("transport_doc"))
    return out


def link_shipments(results: list[dict]) -> None:
    """Mark a charge billed on two invoices for one shipment."""
    seen = collections.defaultdict(list)
    for res in results:
        if res.get("transport_doc"):
            for line in res["lines"]:
                for kind in line["charge_type"]:
                    seen[res["carrier"], str(res["transport_doc"]), kind].append((res, line))
    for hits in seen.values():
        if len({id(res) for res, _ in hits}) > 1:
            for res, line in hits:
                if "possible_duplicate" not in line["reasons"]:
                    line["reasons"].append("possible_duplicate")
                if line["verdict"] == "ok":
                    line["verdict"] = "ask"
                if res["verdict"] == "ok":
                    res["verdict"] = "ask"


def _how(line: dict) -> str:
    parts = []
    for b in line["basis"]:
        if not isinstance(b, dict):
            parts.append(str(b))
        elif b.get("containers"):
            parts.append(" + ".join(f"{v['count']} x {k} x {v['rate']}"
                                    for k, v in b["containers"].items()))
        elif "quantity" in b:
            text = f"{b['quantity']} x {b['rate']}"
            parts.append(text + (" -> minimum" if b.get("minimum_applied") else ""))
        else:
            parts.append(f"{b['expected']}")
    return "; ".join(parts)


def print_result(res: dict) -> None:
    print(f"\n===== {res['invoice_no']}  [{MARK[res['verdict']]}]  {res['currency']}")
    if res["rows"]:
        for r in res["rows"]:
            print(f"  rate: {r.get('_file', '')}  {r.get('unique_lane_id') or r.get('lane_key')}"
                  f"  {r.get('effective_from')}..{r.get('effective_to')}"
                  f"  [{r.get('status', 'draft')}]")
    print(f"  {'charge':<32}{'billed':>13}{'expected':>13}{'variance':>12}  result")
    for ln in res["lines"]:
        exp = "?" if ln["expected"] is None else f"{ln['expected']}"
        var = "?" if ln["variance"] is None else f"{ln['variance']:+}"
        print(f"  {ln['name'][:31]:<32}{ln['billed']:>13}{exp:>13}{var:>12}  "
              f"{MARK[ln['verdict']]}  {', '.join(ln['reasons'])}")
        how = _how(ln)
        if how:
            print(f"      {how}")
        if ln.get("alternatives"):
            print(f"      by row: {' | '.join(ln['alternatives'])}")
    if res["tax"]:
        t = res["tax"]
        print(f"  {'tax':<32}{t['billed']:>13}{str(t['expected'] or '?'):>13}{'':>12}  "
              f"{MARK[t['verdict']]}  {', '.join(t['reasons'])}")
    if res["over_total"]:
        print(f"  over the card, tax included: {res['over_total']} {res['currency']}")
    fx = res["fx"]
    if fx and "percent" in fx:
        print(f"  exchange rate {fx['rate']} against {fx['reference']}: "
              f"{fx['percent']:+}%, {fx['amount']} {res['currency']} before tax")
    if res["reasons"]:
        print(f"  also: {', '.join(res['reasons'])}")


def all_reasons(res: dict) -> list[str]:
    out = list(res["reasons"])
    for part in (*res["lines"], res["tax"], res["fx"]):
        out += (part or {}).get("reasons", [])
    return out


def summarise(results: list[dict], failed: list[tuple]) -> None:
    lines = [ln for r in results for ln in r["lines"]]
    print(f"\n{len(results)} invoice(s), {len(lines)} line(s)")
    if failed:
        print(f"{len(failed)} file(s) could not be audited:")
        for path, why in failed:
            print(f"  {path.name}: {why}")
    tally = collections.Counter(ln["comparison"] or "not compared" for ln in lines)
    print("lines against the card: " + ", ".join(f"{k} {v}" for k, v in tally.most_common()))

    print("\nwhat stopped a clean answer (lines, invoices):")
    count, spread = collections.Counter(), collections.defaultdict(set)
    for r in results:
        for code in all_reasons(r):
            count[code] += 1
            spread[code].add((r["carrier"], r["invoice_no"], str(r["path"])))
    for code, n in count.most_common():
        print(f"  {n:>4}  {len(spread[code]):>3}  {code:<28}{REASONS.get(code, '')}")

    unknown = collections.Counter(
        (r["carrier"], r["service"], ln["name"]) for r in results
        for ln in r["lines"] if "charge_name_unknown" in ln["reasons"])
    if unknown:
        print(f"\ncharge names to map, in {LOCAL_NAMES} beside the invoices:")
        for (carrier, service, name), n in unknown.most_common():
            print(f"  {n:>4}  {carrier} / {service}: {name}")

    judged = [ln for ln in lines if ln["human"]]
    if judged:
        pairs = [(ln["human"], A.leaning(ln)) for ln in judged]
        right = sum(h == t for h, t in pairs)
        missed = sum(h == "dispute" and t == "ok" for h, t in pairs)
        false_alarm = sum(h == "ok" and t == "dispute" for h, t in pairs)
        print(f"\nagainst your own answers, {len(judged)} line(s): "
              f"{right} agree, {missed} missed overcharge(s), "
              f"{false_alarm} false alarm(s), "
              f"{len(pairs) - right - missed - false_alarm} other")
        print("Scored on what the figures point to, before rate review.")
    else:
        print("\nNo line carries `human:`, so accuracy was not measured.")


def write_csv(results: list[dict], path: pathlib.Path) -> None:
    # utf-8-sig, or Excel on Windows garbles anything that is not ASCII.
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        out = csv.writer(fh)
        out.writerow(["invoice", "carrier", "service", "charge", "charge_type",
                      "currency", "billed", "expected", "variance", "comparison",
                      "verdict", "reasons", "human"])
        for r in results:
            for ln in r["lines"]:
                name = str(ln["name"])
                # A leading = + - @ would be run by Excel as a formula.
                name = "'" + name if name[:1] in "=+-@" else name
                out.writerow([r["invoice_no"], r["carrier"], r["service"], name,
                              " + ".join(ln["charge_type"]), ln["currency"],
                              ln["billed"], ln["expected"], ln["variance"],
                              ln["comparison"], ln["verdict"],
                              " ".join(ln["reasons"]), ln["human"]])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rates", type=pathlib.Path, default=RI.DEFAULT_DIR,
                    help="directory of extracted drafts (default: rate-drafts/)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("template", help="print a blank invoice file")
    p_check = sub.add_parser("check", help="audit one invoice file")
    p_check.add_argument("file", type=pathlib.Path)
    p_batch = sub.add_parser("batch", help="audit every invoice file in a folder")
    p_batch.add_argument("--dir", type=pathlib.Path, default=DEFAULT_INVOICES)
    p_batch.add_argument("--csv", type=pathlib.Path, help="also write one row per line")
    p_batch.add_argument("--details", action="store_true", help="print every invoice")
    args = ap.parse_args(argv)

    if args.cmd == "template":
        print(TEMPLATE, end="")
        return 0
    if args.cmd == "check":
        files = [args.file]
    else:
        files = sorted(p for p in args.dir.glob("*.y*ml") if p.name != LOCAL_NAMES)
    if not files or not all(p.is_file() for p in files):
        print(f"no invoice file at {args.file if args.cmd == 'check' else args.dir}",
              file=sys.stderr)
        return 2
    rows = RI.load_rows(args.rates)
    if not rows:
        print(f"no rate drafts under {args.rates}", file=sys.stderr)
        return 2
    surcharges = load_surcharges(args.rates)

    results, failed = [], []
    for path in files:
        try:
            results.append(run(path, rows, surcharges))
        except A.InvoiceError as exc:
            failed.append((path, str(exc)))
    link_shipments(results)
    if args.cmd == "check" or args.details:
        for res in results:
            print_result(res)
    if args.cmd == "batch":
        summarise(results, failed)
        if args.csv:
            write_csv(results, args.csv)
            print(f"\nwrote {args.csv}")
    elif failed:
        print(f"{failed[0][0].name}: {failed[0][1]}", file=sys.stderr)
    return 2 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
