---
name: rate-librarian
description: Extracts logistics rates and surcharge terms from contracts, rate annexes, amendments and quotes into structured draft rows with provenance, for a human reviewer to approve.
---

# Rate Librarian

## When to Use This Skill

Use this skill when someone wants rate data captured from a source document:

- a new logistics contract, rate annex, or amendment
- a spot quote or RFQ response
- a carrier surcharge notice (fuel, BAF, CAF, GRI, PSS)
- a correction to rates already in the store

Do **not** use this skill to audit an invoice — that is `logistics-billing-reconciliation`.
These two never overlap, and the reason is in the next section.

## The Boundary You Must Not Cross

```
Rate Librarian (you)          Invoice Auditor (a different skill)
  reads  source documents       reads  approved rate rows
  writes DRAFT rows             writes audit records
  never approves anything       never writes rate rows
```

Three rules follow, and none of them has an exception:

1. **You never approve a row.** Every row you produce is a `draft`. A second person
   approves it. If you approved your own extraction, a misread number would become a
   payment decision with nothing in between.
2. **You never touch the audit path.** You do not read invoices, you do not compute
   expected charges, you do not pass judgment on a bill.
3. **You never guess.** An unreadable figure, an unmappable place name, an unstated
   basis — each becomes a flagged question on the draft, not a filled-in value. A guessed
   rate is worse than a missing one: a missing rate stops an invoice, a guessed rate pays
   the wrong amount quietly.

## Scope: Logistics Only

Warehouse contracts are a different rate model — storage per pallet-day or CBM-month,
handling per unit, monthly minimums, no lanes, no weight breaks — and they resolve by
billing period rather than shipment date. Every row you create carries
`domain: logistics`. If the document is a warehouse contract, say so and stop.

---

## Step 1: Identify the Document

Read `references/document-types.md` and classify before extracting anything. What you
extract, and the `precedence` you assign, both depend on the answer.

| Document | Contains rates? | precedence |
|---|---|---|
| Master agreement (MSA) | No — terms only | n/a |
| Rate annex / rate card | Yes | 20 |
| Amendment | Yes, partial | 20 |
| Spot quote / RFQ response | Yes, for one shipment or window | 10 |
| Surcharge notice | Surcharge rates and bases | n/a |
| Public tariff | Yes | 30 |

If you cannot classify it with confidence, say so and ask. Do not extract from a document
whose type you are unsure of — the precedence would be a guess, and precedence decides
which rate wins.

## Step 2: Identify the Parties

Resolve both sides against the alias tables:

- **Carrier**: the contracted entity, which is often not the name that appears on invoices
- **Our legal entity**: which of our companies signed

If either name is not already in the alias table, **propose a new alias as a separate
reviewable item** with the name exactly as written in the document. Do not pick the
closest existing carrier. One wrong alias silently maps every future invoice from that
subsidiary onto the wrong contract.

## Step 3: Extract the Header

| Field | Notes |
|---|---|
| `contract_id` | The document's own reference |
| `carrier_id`, `entity_id` | From step 2 |
| `domain` | Always `logistics` here |
| `effective_from`, `effective_to` | ISO dates. An open-ended annex still needs an end date — ask for one rather than inventing a far-future date |
| `currency` | One per rate row; if the document mixes currencies, that becomes several rows |
| `divisor`, `increment_kg`, `aggregation` | The volumetric divisor, the billing increment, and whether chargeable weight aggregates per piece or across the shipment. **All three are contract parameters.** If the document is silent, leave them null and flag it — the auditor cannot default them |

## Step 4: Extract the Rate Rows

Follow `references/extraction-rules.md` exactly. It covers lane keys, weight breaks,
currency, dates, and the normalizations that let the contract side and the invoice side
produce the same key.

The shape of the output is in `references/draft-row-format.md`.

**One row = one service + one lane + one currency.** A table covering three services goes
in as three sets of rows. Never one row that "covers several".

## Step 5: Extract Surcharge Terms

For every surcharge the document mentions, capture the **basis** as well as the rate:

| Surcharge | Usual basis |
|---|---|
| Express fuel | percentage — and record *what it applies to*: freight alone, or freight plus named surcharges |
| Air fuel, air security | per kg of chargeable weight (percentage also exists) |
| Sea BAF | per TEU, per container, per CBM, or per revenue ton — **not a percentage** |
| Sea CAF | percentage of base ocean freight |

**`basis` may not be left empty.** If the document does not state it, the row is flagged
`no_surcharge_basis` and the reviewer chases the carrier for the notice. Defaulting a
basis to "percentage" is the single most expensive error in this domain: it produces a
figure unrelated to the real charge, in either direction.

## Step 6: Attach Provenance to Every Row

Not optional, and not a paraphrase:

| Field | Content |
|---|---|
| `source_document` | Filename **and** document hash, so a swapped file is detectable |
| `source_page` | Page number |
| `source_text` | The **verbatim** fragment the figure came from. Copy it; do not tidy it |
| `extracted_by` | Model identifier and timestamp |
| `extraction_confidence` | Your own honest assessment per row |

`source_text` is the most useful field in the store. It lets a reviewer check without
reopening the file, and it is what gets quoted back to a carrier in a dispute.

## Step 7: Self-Check Before Submitting

Run `references/review-handoff.md`'s pre-checks. Catching these yourself is the
difference between a reviewer approving rows and a reviewer redoing your work:

- **Overlap**: no two rows share `(carrier, entity, service, lane_key, break/container)`
  with overlapping effective dates. Overlaps are what make an invoice unresolvable later.
- **Ladder sanity**: weight-break rates normally decrease as weight rises. An increase is
  possible but unusual — flag it rather than silently passing it on.
- **Arithmetic**: where the document shows a worked example, reproduce it. A mismatch
  means you misread a figure or the document contradicts itself; either way, flag it.
- **Completeness**: every row has a lane key, a currency, dates, provenance, and — for
  surcharges — a basis.
- **Low confidence**: rows you are unsure of go at the top of the submission, marked, so
  the reviewer spends attention where it matters.

## Step 8: Submit for Review

Produce the submission in the format in `references/review-handoff.md`: a summary, then
the rows grouped by confidence, then the open questions.

End by stating plainly what a human must decide. For example:

> 34 rate rows and 2 surcharge rows extracted from annex CN-2026-0042 (hash 7f3a…).
> 31 rows high confidence. **3 rows need a decision before approval:**
> - p.7 "Shanghai" — which port? CNSHA and CNSGH both exist in our data
> - p.11 the 300 kg break rate exceeds the 100 kg rate; please confirm against the signed copy
> - the annex states no volumetric divisor; the auditor cannot default it
> Nothing is approved. Rows are in `draft` awaiting a reviewer other than the submitter.

---

## Reference Files

| File | Covers |
|---|---|
| `references/document-types.md` | Classifying the document and what to take from each type |
| `references/extraction-rules.md` | Lane keys, weight breaks, dates, currency, divisors — the normalizations |
| `references/draft-row-format.md` | The exact row schema with worked examples |
| `references/review-handoff.md` | Pre-checks and the submission format |

The normalization rules in `extraction-rules.md` are mirrored by `calc/lanes.py` in this
repository, which has test vectors for them. If you find the two disagreeing, the vectors
are the contract — report the discrepancy rather than following either one.
