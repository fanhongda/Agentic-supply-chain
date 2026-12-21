# Extraction Rules

These normalizations are what let the contract side and the invoice side produce the same
key. `calc/lanes.py` in this repository mirrors the lane rules and has test vectors for
them; if this file and those vectors disagree, **the vectors are the contract**.

---

## 1. Lane keys

The granularity differs by mode. Decide `lane_type` first, then build `lane_key`.

| lane_type | Used for | Code form | lane_key |
|---|---|---|---|
| `port_pair` | Sea | UN/LOCODE: 2-letter country + 3 characters | `CNSHA-NLRTM` |
| `airport_pair` | Air | IATA 3-letter | `PVG-FRA` |
| `zone` | Express | 2-letter country + carrier zone | `DHL_EXPRESS:CN5-DE5` |
| `global` | A rate with no O/D dimension | — | `GLOBAL` |

Rules:

- **Uppercase, no whitespace.**
- **Zone keys carry the carrier**, because zone numbering is carrier-specific: DHL zone 5
  and FedEx zone 5 are different places.
- **Lanes are directional.** `CNSHA-NLRTM` and `NLRTM-CNSHA` are different lanes with
  different rates. A rate agreed export-bound does not apply to the return leg.
- **A place name is not a code.** "Shanghai" is not `CNSHA` until a human says so — there
  is more than one port in Shanghai, and more than one Shanghai. Leave `lane_key` null,
  record the name verbatim in `source_text`, and raise it as a question.
- A rate covering a region ("Asia to North Europe") has no lane_type in this model. Flag
  it: either it enumerates to several rows, or the data model needs extending. Do not
  invent a `region_pair`.
- **One cell naming two places is two rows.** `DFW/HOU-KUL` is a rate covering two
  origins; emit one row per origin and keep the original text on both. Separators seen in
  the wild: `/`, `,`, `;`, ` OR `.
- **Air lanes need IATA codes, sea lanes need UN/LOCODE.** A card sometimes writes air
  lanes with UN/LOCODE (`USHOU-HKHKG`). Do not translate it yourself: a city with more
  than one airport has more than one answer, and the invoice will carry whichever the
  carrier used. Flag `lane_unmapped` and let a reviewer decide.

---

## 2. Weight breaks

Documents write boundaries inconsistently. Normalize all of them to a single lower bound.

| As written | Normalized |
|---|---|
| `45 kg+`, `>45 kg`, `45 kg and above`, `+45` | `min_kg: 45` |
| `45–99 kg` | `min_kg: 45` (the 99 is implied by the next break's `min_kg: 100`) |
| `under 45 kg`, `<45 kg` | `min_kg: 0` |
| A single flat per-kg rate with no table | one row, `min_kg: 0` |

Checks:

- Breaks must be strictly increasing in `min_kg`, with no gaps and no overlaps.
- Rates normally **decrease** as weight rises. An increase is possible but unusual —
  flag it rather than passing it on silently.
- Common ladders are 45 / 100 / 250 or 300 / 500 / 1000 kg, but **read the document**.
  The 300 kg break is not universal and in some countries 45 is replaced by 100.

---

## 3. Dates

- ISO `YYYY-MM-DD`, inclusive at both ends.
- Resolve ambiguous formats (`03/04/2026`) from other dates in the same document, and if
  that is not conclusive, **ask**. A month/day swap shifts a whole validity period.
- No open-ended end dates. An annex "until further notice" still needs an agreed end date
  for the store — ask for one rather than writing 2099-12-31, which would make an expired
  annex look live forever and silently suppress the `no_rate_for_date` escalation that
  should fire when it lapses.

---

## 4. Currency

- One currency per row. A table with two currency columns becomes two sets of rows.
- Record the contract currency even when invoices arrive in another: the FX basis and
  conversion date are a separate term, and without them the auditor can only ask.
- ISO 4217 codes.

---

## 5. Divisor, increment, aggregation

**These apply to air and express only.** Before flagging one as missing, check the
service actually has it:

| Service | Chargeable basis | Divisor? | Increment? | Aggregation? |
|---|---|---|---|---|
| AIR, EXPRESS | chargeable weight | yes | yes | yes |
| Sea LCL | CBM, or weight-or-measure | **no** | CBM rounding, if stated | arguable |
| Sea FCL | per container | **no** | **no** | **no** |

Flagging `missing_divisor` on an LCL or FCL row is a **mis-flag**: there is no length
× width × height to divide, so the reviewer is handed a question with no answer. The
review tool now reports these separately rather than blocking on them, but the right
place to fix it is here — do not emit the flag for a service that has no such parameter.

For LCL the parameter that *can* be missing is the weight-or-measure basis
(`missing_wm_parameters`), not a divisor.



Three contract parameters the auditor **cannot default**:

| Parameter | Typical | Note |
|---|---|---|
| `divisor` | 5000 express, 6000 air/IATA | Carrier and service specific; verify against the document, not against habit |
| `increment_kg` | 0.5 air | Express increments vary by carrier and weight band. Do not assume 0.5 |
| `aggregation` | `per_piece` or `shipment_total` | `per_piece` sums the greater of actual and volumetric for each piece; `shipment_total` compares the totals once. The two differ by 10% or more on mixed shipments |

If the document is silent on any of these, leave it null and flag it. **Still flag it even
for air** — do not fill in 6000 yourself. Whether a missing value can fall back to industry
convention is a decision for `config/contract-defaults.yaml` and the reviewer, not for the
extraction: the row has to record that the contract was silent, so the report can say the
figure came from convention rather than from the annex.

For general air freight those defaults exist, so the flag will not block approval. For
**express they do not**, because divisors there are carrier-specific. A guessed value
prices every shipment on that contract wrongly, quietly.

---

## 6. Amendments

Never edit a row in place. New row for the new rate, old row marked `superseded` with
`effective_to` set to the day before. See `document-types.md`.

---

## 7. Figures

- Strip thousands separators; keep the decimal point. `1,234.50` → `1234.50`.
- Watch for European decimal commas: `1.234,50` is `1234.50`. Decide from other figures in
  the same document, and ask if unclear.
- Percentages as the number, not the fraction: `24.5%` → `24.5`.
- Keep at most 2 decimals for **amounts**. A per-unit **rate** may carry up to four
  (air rates of `3.456` per kg are ordinary), and the calculation layer handles that
  exactly — do not round a rate to 2 decimals, because `3.456` over 1,000 kg is 3,456.00
  and rounding makes it 3,460.00. Beyond four decimals, record it verbatim and flag the
  row: the arithmetic refuses rather than guessing the intended precision.
- A figure you cannot read confidently is **null plus a flag**, never a best guess.
