# Review Handoff

Your output goes to a human who is not you and who did not read the document. The
submission has to let them approve good rows quickly and spend their attention on the few
that need judgment.

---

## Pre-checks to run before submitting

| Check | What to do on failure |
|---|---|
| **Overlap** — no two rows share `(carrier, entity, service, lane_key, break or container)` with overlapping dates | Flag `overlap_suspected` on both. Overlaps are what make an invoice unresolvable later, and the review gate is where they get caught |
| **Ladder** — breaks strictly increasing in `min_kg`, no gaps, rates generally falling | Flag `ladder_anomaly` |
| **Worked examples** — reproduce any calculation the document shows | Flag `example_mismatch`. Either you misread a figure or the document contradicts itself; both need a human |
| **Completeness** — every row has lane key, currency, dates, provenance; every surcharge has a basis | Leave the field null, add the matching flag. Never fill it in |
| **Totals** — row count against the document's own table sizes | If the document shows 40 price points and you produced 37, find the three before submitting |
| **Hash** — document hash recorded | Without it a swapped file is undetectable |

---

## Submission format

```
# Rate extraction — <document name>

**Document:** <filename> (hash <first 12 of hash>)  |  **Type:** <rate annex | amendment | …>
**Contract:** <contract_id>  |  **Parties:** <carrier> / <our entity>
**Validity:** <from> to <to>  |  **Precedence:** <10 | 20 | 30>

## Summary
<n> rate rows, <m> surcharge rows, <k> alias proposals. Nothing approved.
<n_high> high confidence, <n_med> medium, <n_low> low. <f> rows flagged.

## Needs a decision before approval  (<f> rows)
For each: the row, the flag, what you could not determine, and the options you can see.

## Flagged but probably fine  (medium confidence)
Rows a reviewer should glance at.

## High confidence  (<n_high> rows)
The bulk. Grouped by service and lane, with provenance per row.

## Open questions
Questions that are not about one row — a missing divisor for the whole annex, a validity
period that contradicts the MSA, a surcharge the MSA does not list as billable.
```

Order matters: **decisions first, bulk last.** A reviewer who has to scroll past 34 clean
rows to find the 3 that need thought will stop reading.

---

## What to say at the end

State plainly what is blocked on a human, and do not soften it:

> Nothing is approved. 31 rows are ready for a reviewer other than me. 3 rows cannot be
> approved as they stand — two place names need mapping and the annex states no volumetric
> divisor, which the auditor cannot default.

---

## How the reviewer acts on your submission

They use `tools/review_rates.py`, which enforces the gate rather than trusting it:

```bash
python tools/review_rates.py decisions                              # what to decide, by impact
python tools/review_rates.py approve --reviewer <them> --clean --yes
```

It refuses to approve rows whose `submitted_by` matches the reviewer, and refuses any row
carrying a blocking flag unless they name that one flag and give a reason. So your flags
are not advisory notes to be skimmed — each one is a decision somebody has to make by
hand, and a wrong flag costs them real time. Flag what genuinely needs a decision, and
nothing else.

Ordering your submission by decision rather than by row helps them directly: the tool
groups by flag and shows how many rows each decision releases.

## What you must never do

1. **Never approve.** Not even a row you are certain of. The whole control is that two
   different parties look at the figure. You cannot approve even if you try — the tool
   checks `submitted_by` — but the rule stands on its own.
2. **Never submit a guessed value.** A null plus a flag stops one invoice with a clear
   question. A guess misprices every shipment on that contract, silently, until someone
   happens to notice.
3. **Never paraphrase `source_text`.** It is quoted back to carriers in disputes.
4. **Never bundle an alias proposal into a rate row.** It is a separate decision with
   consequences far beyond this document.
5. **Never overwrite an existing row.** Amendments add rows and supersede old ones, so
   that an invoice for a past shipment can still find the rate that applied then.
