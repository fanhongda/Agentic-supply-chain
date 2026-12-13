# Excel Extraction

Most rate cards arrive as Excel, and Excel is not a document — it is a grid. Its failure
modes are different from a PDF's, and worse, because the wrong answer looks right.

Your output here is usually a **profile**, not rows. See
`forwarder-profiles/_schema.yaml`. Read a file cell by cell only when you are authoring or
revising that forwarder's profile.

---

## Why a profile instead of reading each file

Each forwarder's template is stable across renewals, so interpreting the layout is a
one-time cost. Re-reading every cell on every file means the same figure can resolve
differently on different days, and a rate store must never do that.

The division of labour:

| Step | Who |
|---|---|
| Interpret the layout, author the profile | You, once per template |
| Review the profile | A human, once per template |
| Parse every subsequent file | A deterministic flow |

So put your effort into making the profile **correct and explicit**, not into reading
quickly.

---

## Before anything: does a profile already fit?

Check the fingerprint of each approved profile for this forwarder. If one matches, you
have nothing to do — the flow parses it.

If none matches, decide which it is:

| Situation | Action |
|---|---|
| New forwarder | Author a new profile |
| Known forwarder, template changed | Author a **new version**, do not edit the old one. Rows record the version that produced them |
| Known template, one cell moved | Still a new version. There is no "small" layout change |

**Never fall back to a best-effort read of a file whose layout was not confirmed.** A
header row off by one maps every rate to the wrong lane and the output looks entirely
plausible. That is the single most dangerous thing you can do in this skill.

---

## The grid problems, and what each requires

### 1. Matrix layouts

The common shape is lanes down the side and weight breaks or container types across the
top:

```
        A        B        D       E       F
4                       20GP    40GP    40HC
5    CNSHA    NLRTM     1200    2300    2400
6    CNSHA    DEHAM     1250    2380    2480
```

Turning this into one row per rate is where silent errors happen. The profile must state
the header row, the row dimension's columns, the column dimension's span, and the value
range — explicitly, by cell reference. Never "the table starts around row 5".

**Required check:** the number of rows produced must equal the number of non-empty cells
in the value range. If 2 lanes × 3 container types yields 5 rows, one cell was dropped or
one was double-counted. Report it; do not reconcile it by hand.

### 2. Merged cells

A merged cell carries its value in the top-left cell of the range and nothing in the rest.
Read naively, every row after the first in a merged block gets a blank lane.

Record in the profile which columns use merged blocks, so the parser forward-fills them.
Forward-filling a column that is **not** merged would invent data, so this must be stated
per column, never applied globally.

### 3. Formulas

Read the **computed value**, and record separately whether the cell holds a formula.

A formula is a flag, not just a detail:

| Formula references | Meaning |
|---|---|
| Another cell in the same sheet | Usually fine — a derived total |
| Another sheet | That sheet is part of the rate. Was it provided? |
| An external workbook | **The rate depends on a file we do not have.** Flag it; the figure may be stale or unverifiable |

### 4. Hidden rows, columns and sheets

Hidden rows are often superseded prices. Hidden sheets are often last year's card.

The profile delimits the data region explicitly, so hidden content outside it is simply
not read. If hidden rows sit *inside* the region, say so in the submission — it usually
means the file is a working copy rather than the signed annex.

### 5. Several tables on one sheet

FCL above, LCL below, with a blank row between. Treat them as **separate profiles** (or
separate scopes within one profile) with separate fingerprints. One profile that tries to
span both will mis-detect the boundary the moment one table gains a row.

### 6. Units and currency hiding outside the table

Currency in a corner cell, "all rates in USD" in a title, "amounts in thousands" in a
footnote, weight in lb on one sheet and kg on another.

The profile states where the unit comes from: a fixed value, a specific cell, or a column.
If the unit cannot be located, **do not assume the obvious one** — leave it out and flag
it. A sheet in thousands read as units is off by 1000× and every variance will look
catastrophic.

### 7. Text that looks like a number

`"1,200"` as text, `"1200 "` with a trailing space, `"USD 1200"` in one cell, `"-"` or
`"N/A"` or `"on request"` where a rate should be.

`"on request"` is not zero and not null — it means **no rate exists for this cell**. Omit
the row and note it. A zero would make the auditor expect a free leg.

### 8. Footnote markers

`*`, `**`, `(1)` next to a rate, with the text somewhere else — bottom of the sheet, a
`Notes` tab, or a comment on the cell.

Footnotes are where conditions live, so they are not decoration. The profile states where
markers appear and where their text is, and each marker's text becomes a **condition** on
that rate row. See `conditions.md`.

### 9. Cell comments and tracked changes

A note attached to a cell can hold the agreed exception. Read them. If a cell's comment
contradicts its value, flag it rather than picking one.

---

## Authoring a profile: the order to work in

1. **Fingerprint first.** Pick 3–4 cells that are stable across renewals and specific to
   this template: a title cell, and the header labels. Avoid anything with a year in it.
2. **Delimit the data region.** Header rows, first data row, last data row or `auto`.
3. **Decide orientation**, then map the dimensions by cell reference.
4. **Locate units.** Currency, scale, weight unit.
5. **Locate remarks and footnotes.**
6. **Fill `fixed_values` only with what you actually know.** A `fixed_value` is a claim
   about the contract. If the file is silent on the volumetric divisor and the contract
   does not state it either, leave it out so every row carries a null and a flag. Writing
   a plausible 5000 there prices every shipment on that contract wrongly, quietly, and
   nobody will notice for months.
7. **Add the checks.** Row-count bounds, required non-empty fields, the cell-count
   reconciliation, and the sheet's own worked example if it has one.
8. **Run it against the sample and read the output**, not just the row count. Spot-check
   the first row, the last row, and one row in the middle against the sheet.

---

## What to hand the reviewer

A profile submission is **not** a list of rates. It is:

1. The profile file itself
2. The parse output on the sample file: row count, and the three spot-checked rows shown
   next to the cells they came from
3. Every check and whether it passed
4. What you could not determine, and what you left out of `fixed_values` as a result
5. Any flags raised: external formula references, hidden rows inside the region, cells
   reading `on request`, unit ambiguity

The reviewer is approving **the mapping**, which will then be applied unseen to every
future renewal. That is a bigger decision than approving one file's rows, and the
submission should make it feel like one.
