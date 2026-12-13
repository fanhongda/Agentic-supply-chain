# Document Types

Classify first. What you extract and the `precedence` you assign both follow from the
document type, and precedence decides which rate wins when several could apply.

---

## How to tell them apart

| Clue in the document | Type |
|---|---|
| "Master Services Agreement", "General Terms", liability and indemnity clauses, no rate tables | **MSA** |
| "Rate Annex", "Appendix A — Rates", "Tariff Schedule" attached to an agreement, with rate tables and a validity period | **Rate annex** |
| "Amendment No. n", "Addendum", "Variation", refers to an existing agreement and changes named clauses or rows | **Amendment** |
| "Quotation", "Quote Ref", "RFQ Response", names a specific shipment or a short validity window, often a single lane | **Spot quote** |
| "Fuel Surcharge", "BAF Notice", "GRI Announcement", issued unilaterally by the carrier with an effective date | **Surcharge notice** |
| Public rate book, no counterparty named | **Public tariff** |

Unsure? **Ask.** Extracting with the wrong precedence is worse than not extracting.

---

## MSA — no rates

Extract no rate rows. Capture only what the audit path needs later:

| Capture | Why |
|---|---|
| `contract_id`, parties, effective dates | Links the annexes to an agreement |
| Volumetric divisor, billing increment, aggregation convention | Often live in the MSA, not the annex. The auditor cannot default these |
| Currency and FX conversion basis | Which rate and which date applies when invoice currency differs from the contract |
| Minimum charges, payment terms | Minimums affect expected amounts |
| Which surcharges the parties agreed are billable | A surcharge outside this list is an unquoted charge later |

If the MSA fixes a surcharge amount or caps it, that **is** a rate — extract it as a row
with precedence 20 and note that it came from the MSA rather than an annex.

---

## Rate annex — the main case

One set of rows per service, per lane, per currency. See `extraction-rules.md`.

Watch for:
- A validity period different from the MSA's
- Rates in a currency different from the MSA's
- Footnotes that change a rate conditionally ("+15% for shipments under 50 kg") — these
  are separate rows or separate surcharge terms, never a mental adjustment to a rate

---

## Amendment — never edit in place

An amendment that changes a rate produces **two** actions:

1. A **new row** with the new rate and `effective_from` = the amendment's effective date
2. The superseded row marked `superseded`, with `effective_to` set to the day before

Never overwrite the original row. The audit path resolves rates **by shipment date**, and
an invoice for a shipment that moved before the amendment must still find the old rate.
Overwriting destroys the ability to audit anything historical.

If the amendment only changes terms (not rates), update the contract header and extract no
rate rows.

---

## Spot quote — precedence 10, and it is per shipment

| Capture | Notes |
|---|---|
| `quote_ref` | **Essential.** This is how an invoice pins the quote |
| The shipment it covers | Booking reference, container numbers, or a date window |
| Validity | Usually days or weeks, not a year |
| Whether it is all-in | An all-in quote means a separately billed surcharge is double recovery |

> A spot quote with no `quote_ref` is a problem to flag, not to work around. Resolution
> will not apply an unreferenced quote on precedence alone — it cannot tell whether the
> quote was for this shipment or another one — so a quote without a reference is close to
> unusable. Ask for the reference.

---

## Surcharge notice — basis before rate

| Capture | Notes |
|---|---|
| `charge_type` | fuel, BAF, CAF, GRI, PSS, congestion, security, … |
| **`basis`** | per_kg, percent, per_teu, per_container, per_cbm, per_revenue_ton. **Mandatory** |
| `applies_to` | For a percentage basis: freight alone, or freight plus which named surcharges |
| `value` | The rate |
| Trade lane or region | A BAF for the wrong trade is not an approximation; published figures span several times over between lanes |
| `effective_from`, `effective_to` | A notice usually states only a start. The end date is the day before the next notice takes effect — so a new notice means **updating the previous row's end date too** |
| `source_url`, `captured_at` | Where it came from and when it was read |

Notices supersede each other in sequence. Keeping the chain intact is what lets the
auditor ask "what was the rate on the shipment date" rather than "what is the rate today".

---

## Public tariff — precedence 30

Extract only when asked. Its use is to answer "were we billed at the agreed rate or at
the public rate", so what matters is that it is clearly marked as tariff, not contract.
