---
name: logistics-billing-reconciliation
description: Audits a logistics freight invoice (express, sea LCL/FCL, or air) against the quote, rate card, and shipping documents, then reports line-item discrepancies with a pass/fail verdict.
argument-hint: '[freight invoice, plus any supporting documents]'
---

<!-- GENERATED FILE -- do not edit.
     Source: skills/logistics-billing-reconciliation/SKILL.md
     Regenerate: python3 tools/sync_skills.py -->

# Logistics Billing Reconciliation

## When to Use This Skill

Use this skill whenever the user:

- shares a freight invoice or shipping bill (PDF or text) and wants it checked
- asks to verify, audit, or reconcile shipping charges — "check the invoice," "reconcile the bill,"
  "verify the freight charges"
- wants billed amounts compared against a quote or rate card
- needs a chargeable weight calculation, a fuel surcharge or BAF verification, or an incoterm
  compliance check

Carriers and modes covered: DHL Express, FedEx, Shun Feng (顺丰), sea freight forwarders (LCL and
FCL), and airlines. If the user uploads a carrier invoice from any of these, use this skill rather
than reconciling ad hoc — the charge bases (per kg, per TEU, per CBM, percentage) are easy to get
wrong and a wrong basis produces a confident wrong verdict.

Warehouse billing is a planned extension, not yet covered → `references/extension-points.md`.

## What This Skill Does

This skill walks through a structured audit of a logistics freight invoice, checking it against source documents (commercial invoice, packing list, quotes, rate cards) to surface billing errors, unauthorized surcharges, and incoterm violations. It produces a line-item reconciliation report with a clear pass/fail verdict.

**Current modules:**
| Module | Covers |
|--------|--------|
| Express | DHL Express, FedEx, Shun Feng — weight/dim, surcharges, duty/tax |
| Sea LCL / FCL | Quote verification, container params, accessorial charges |
| Air | Weight/dim, OHC/DHC, surcharges, incoterm compliance |

**Planned extension:** Warehouse billing → `references/extension-points.md`

---

## Precedence: which source wins

Most false positives in invoice auditing come from applying a default where a document
already states the answer. Resolve conflicts in this order, highest first:

1. **The signed contract or quote** for this shipment
2. **The carrier's own published notice or tariff** effective on the shipment date — including
   the *basis* it states (per kg, per TEU, per CBM, percentage, and which weight or which base
   the rate applies to)
3. **This skill's default rules** in `references/`

A billed figure that matches a higher-ranked source is **not a discrepancy**, even when a
lower-ranked rule would have produced a different number. When sources genuinely conflict, or
the higher-ranked one is silent, report ❓ with the figure under each reading — do not pick one
and call the invoice wrong.

Conversely, never let an invoice's own assertion stand in for a source: a line reading
"BAF @ 15% of ocean freight" is the carrier *claiming* a basis, not a notice *establishing*
one. The invoice under audit is evidence of what was billed, never authority for what is owed.

---

## Step 1: Gather All Documents

Start by collecting what the user has. Use the `pdf` skill to read any PDFs (pdfplumber is preferred for structured extraction):

```python
import pdfplumber

def extract_pdf(path):
    with pdfplumber.open(path) as pdf:
        return [{"text": p.extract_text(), "tables": p.extract_tables()} for p in pdf.pages]
```

**Required documents:**
- Freight invoice (required — this is what we're auditing)
- Commercial invoice (required — for value, incoterm, and shipper/consignee)
- Packing list (required — for weight and dimensions per piece)
- Quote or rate card (required for rate verification)

**If the quote or rate card is missing**, look for it before asking. Where the workspace has a
`rate-drafts/` folder, search it with the carrier, the lane and the **shipment** date:

```bash
python tools/rate_inventory.py list
python tools/rate_inventory.py show --carrier acme_air --service AIR --lane OSL-GRU --date 2026-08-20
python tools/rate_inventory.py show --carrier acme_air --text Oslo "Sao Paulo" --date 2026-08-20
```

`list` gives the carrier ids. Use `--text` when `--lane` finds nothing: a row whose lane was never
mapped is only findable by name. Then:

- **A `draft` row has not been checked by a person.** Fill in Expected and Variance from it, keep
  the line ❓, and write "unreviewed draft" with the file and source page, so the reader knows what
  to open. Only an `approved` row, or the card itself, supports ✅ or ❌.
- **More than one row in force** → give the figure under each and ask which applies.
- **Nothing in force on the shipment date** → say so. Do not price from another period.
- Say in the report that you looked, and what you searched for.

If there is no such folder, or it holds nothing for the lane, say:

> "I need the original quote or rate card to verify the billed amounts. Please share the document, or paste the key rates as text. If you have a RAG system set up with rate data, I can query it instead."

<!-- RATE_LOOKUP: replace the prompt above with a structured query by (carrier, lane, service,
     effective_date, charge_type). Rate lookup is an exact query, not a vector search. -->

---

## Step 2: Extract Invoice Header Fields

From the freight invoice, extract these fields:

| Field | Description |
|-------|-------------|
| Invoice number | Unique billing reference |
| Account number | Carrier account number |
| Shipment / tracking number | AWB, BL, or booking reference |
| Service provider | Carrier name |
| Shipper | Origin party name |
| Consignee | Destination party name |
| Shipment origin | Origin port / city / country |
| Destination | Destination port / city / country |
| Inco-term | Trade term (EXW, FOB, CIF, DDP, DAP, etc.) |
| Invoice date | Billing date |
| Shipment date | Sailing / flight / pickup date — **required**: every surcharge lookup uses the rate effective on this date, not today's rate |
| Currency | Billing currency |

Present these to the user for confirmation before proceeding.

---

## Step 3: Identify Transport Mode → Route to Module

Apply these rules in order (first match wins):

1. **Service provider name** → DHL Express, FedEx, Shun Feng (顺丰) → **Express**
2. **Service type label on invoice** → "EXPRESS" → **Express** | "LCL" → **Sea LCL** | "FCL" → **Sea FCL**
3. **Document type clues** → VESSEL / OCEAN BILL OF LADING / HOUSE BILL OF LADING → **Sea** | AIRWAY BILL / MAWB / HAWB → **Air**

If the mode cannot be determined automatically, ask the user.

Once identified, read the corresponding reference file and run its checklist:

| Mode | Reference file |
|------|----------------|
| Express | `references/express-module.md` |
| Sea LCL or FCL | `references/sea-module.md` |
| Air | `references/air-module.md` |

Shared references used by every module:

| Reference | Covers |
|-----------|--------|
| `references/weight-rules.md` | Volumetric divisors, rounding increments, multi-piece aggregation, weight breaks, weight tolerance |
| `references/carrier-surcharge-urls.md` | Where to look up fuel/oil surcharge, BAF and CAF rates, and on which basis each is charged |

**Always resolve a surcharge rate as of the shipment date**, not the current published rate.

### Let the tool do the arithmetic

Where the workspace has `tools/audit_invoices.py`, do not price the lines yourself. Read the
documents, write down what they say, and run it. The same file then always gives the same answer,
and a folder of them can be checked at once.

1. `python tools/audit_invoices.py template` prints the shape. Write one file per invoice to
   `trial-invoices/<invoice number>.yaml`. That folder is gitignored; put these files nowhere else.
2. Copy figures **as printed**. Leave out a field the documents do not give; never fill in a likely
   value. `shipment_date` is the flight or on-board date. `incoterm` comes from the commercial
   invoice.
3. Give `charge_type` only when the invoice line clearly is that charge on the card. If it is a
   judgement, leave it out and let the tool report `charge_name_unknown`.
4. Never write `human:`. It holds the person's own answer, and scoring means nothing if you fill it.
5. `python tools/audit_invoices.py check trial-invoices/<file>.yaml`, or `batch` for the folder.

Use the tool's expected amounts, variances and reasons in the report, and say which rate file they
came from. `rate_not_reviewed` means the line stays ❓ even when the figures agree. If you believe a
result is wrong, say so and why. Do not replace the figure. The document checks in the module file
(weights, dimensions, dates, places, evidence for conditional charges) are still yours to do.

---

## Step 4: Produce the Reconciliation Report

After completing the module checklist, output a structured report using this exact template:

```
# Billing Reconciliation Report

**Invoice:** [number]  |  **Shipment:** [AWB/BL/ref]  |  **Carrier:** [name]
**Mode:** [Express / Sea LCL / Sea FCL / Air]  |  **Incoterm:** [term]
**Date:** [invoice date]  |  **Currency:** [currency]

## Overall Verdict
[ ✅ PASS / ❌ FAIL / ❓ REQUIRES CLARIFICATION ]
[One sentence summary of finding]

## Line-Item Results

| # | Charge | Basis & rate used | Billed | Expected | Variance | Status |
|---|--------|-------------------|--------|----------|----------|--------|
| 1 | Ocean freight | quote, 2 × 40HC | $1,200 | $1,200 | $0 | ✅ |
| 2 | BAF | $478/TEU × 4 TEU (notice eff. 2026-02-01) | $2,000 | $1,912 | +$88 | ❌ |
| 3 | Non-stackable surcharge | n/a — evidence pending | $90 | ? | ? | ❓ |

Status: ✅ matched  ❌ discrepancy  ❓ needs clarification

The **Basis & rate used** column is not optional. State the basis (per kg / per TEU / per CBM /
per revenue ton / percentage), the rate, and the rate's effective date for every computed line.
A figure without its basis cannot be disputed with a carrier.

## Discrepancies (❌)
[For each: what was billed, what was expected, the arithmetic that produced the
expected figure (inputs, basis, rate, effective date), and why it's wrong.]

## Items Needing Clarification (❓)
[For each: what information is needed, and who should provide it.]

## Incoterm Compliance Notes
[Flag any charges that conflict with the stated incoterm.]

## Next Steps
[Bulleted list of actions.]
```

### Assigning a status

- **Say where the expected figure came from.** Name the document: contract, quote, tariff or
  notice. A rate read off the invoice being audited is not an expectation: recomputing it only
  shows the invoice multiplies correctly, so the line is ❓ ("arithmetic checked, rate not
  verified"), never ✅. A third party's receipt proves what the carrier paid, not that the
  contract lets it be passed on, so it needs that term too.
- **An AWB or B/L amount is not an agreed rate.** It is what one agent declared. Compare it, and
  report a difference as a question, but it does not authorise a charge.
- **One open question does not turn every line ❓.** A line that matches the rate card is ✅ in the
  card's currency, even when the exchange rate or another line is unverified. Give the exchange
  rate its own row.
- **Billed above a rate the contract or quote states → ❌**, not ❓. Ask for the justification as
  well, but the variance is already established.
- **Matches a contract or quote rate → ✅** with an expected figure. Do not leave `?` when the rate
  and the quantity are both known.
- **Tax and percentage lines inherit the status of their base.** A tax computed correctly on a
  disputed charge is not ✅. Show the tax on the disputed part and add it to the amount at stake.
  Example: 18% tax on a base that includes a charge overbilled by 1,000 → 180 more is in dispute.
- **Tax may be split into parts** that are each rounded (two halves of 9%), so one minor unit of
  difference from a single 18% computation is not a finding.
- **Converted charges:** name the source and date of the exchange rate. If neither is on file, say
  the rate was not verified, once, for all the lines that use it. Where a published reference rate
  for the invoice date is available, give the difference as a percentage and as an amount, tax
  included. A mark-up is a finding only if the contract does not allow it, so ask for that term.
- **A lump sum with no stated basis:** divide it by the billed weight, volume or container count.
  A round result, such as exactly 0.10 per kg, is a hint about which rate to look for. Offer it as
  a hint, never as the expected figure.

### Several invoices for one shipment

Forwarders often bill freight and local charges separately. When two invoices share a HAWB or B/L,
reconcile them **together**, in one report:

- List every charge on the transport document and say which invoice carries it, or none.
- Look for the same charge billed on both.
- Give one combined total. A charge on neither invoice may still arrive later, or belong to the
  other party.

End the table with the **total amount in dispute**, tax included.

---

## Modularity Notes (for future maintenance)

- Each transport mode is a self-contained reference file — update a module without touching this file.
- Surcharge sources and **charge bases** are centralized in `references/carrier-surcharge-urls.md` — add new carriers there.
- Weight arithmetic lives only in `references/weight-rules.md` — divisors, rounding increments, aggregation, and weight breaks are defined once and referenced by every module.
- Rate and surcharge lookup points are marked with `<!-- RATE_LOOKUP -->` in each module file.
- To add warehouse billing: create `references/warehouse-module.md` and add "Warehouse" to Step 3's routing table.
