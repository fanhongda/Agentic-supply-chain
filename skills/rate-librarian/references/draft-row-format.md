# Draft Row Format

Every row you produce is a `draft`. Fields in **bold** are mandatory; a row missing one
cannot be submitted.

---

## Rate row

```yaml
- row_type: rate
  status: draft                      # always; you never set approved
  domain: logistics                  # always, in this skill

  contract_id: CN-2026-0042
  carrier_id: dhl_express            # from the alias table
  entity_id: acme_hk
  precedence: 20                     # 10 spot quote | 20 contract | 30 tariff

  service: EXPRESS WORLDWIDE
  lane_type: zone
  lane_key: DHL_EXPRESS:CN5-DE5      # null + flag if the place could not be mapped
  currency: USD

  effective_from: "2026-07-01"
  effective_to: "2026-12-31"

  divisor: 5000                      # null + flag if the document is silent
  increment_kg: 0.5                  # null + flag
  aggregation: per_piece             # null + flag
  minimum_charge: 32.00              # null if none stated

  breaks:
    - {min_kg: 0, rate_per_kg: null, flat_amount: 112.00}   # a weight-table price point
    - {min_kg: 45, rate_per_kg: 4.20}

  provenance:
    source_document: annex-CN-2026-0042.pdf
    source_document_hash: 7f3a91c4e8b2
    source_page: 7
    source_text: "Zone 5 (DE), EXPRESS WORLDWIDE: 16.0 kg = USD 112.00"
    extracted_by: <model id>
    extracted_at: "2026-12-02T09:14:00Z"
    extraction_confidence: high      # high | medium | low
    ruleset_version: <from `python calc/ruleset.py`>

  flags: []                          # see below
```

Express rate cards are often a **weight table** (a price per weight step) rather than a
per-kg ladder. Use `flat_amount` for a price point and `rate_per_kg` for a ladder. Never
both on one break, and never convert one into the other — a derived per-kg figure is not
what the contract says.

---

## Surcharge row

```yaml
- row_type: surcharge
  status: draft
  domain: logistics

  carrier_id: meridian
  charge_type: BAF
  basis: per_teu                     # MANDATORY. Never default to percent
  value: 120.00
  currency: USD
  applies_to: []                     # for basis percent: [freight] or [freight, security]

  lane_type: port_pair
  lane_key: null                     # a trade-level notice may have no single lane
  trade: "Asia -> North Europe"      # record the trade as written when lane_key is null

  effective_from: "2026-02-01"
  effective_to: "2026-02-28"         # day before the next notice; update the previous row too

  provenance:
    source_document: baf-notice-2026-02.pdf
    source_document_hash: 2c51aa07f9d1
    source_page: 1
    source_text: "Effective 1 February 2026: USD 120.00 per TEU. 20ft = 1 TEU, 40ft and 40HC = 2 TEU."
    source_url: https://…
    captured_at: "2026-12-02T09:14:00Z"
    extracted_by: <model id>
    extraction_confidence: high

  flags: []
```

---

## Alias proposal

When a party name is not in the alias table, propose it as its own item. Do not attach it
to a rate row and do not pick the nearest existing id.

```yaml
- row_type: alias_proposal
  alias_kind: carrier                # carrier | entity
  as_written: "DHL Express (Hong Kong) Limited"
  proposed_id: dhl_express           # your suggestion
  evidence: "Signature block, p.1: 'DHL Express (Hong Kong) Limited'"
  confidence: medium
  note: "Group name in our table is dhl_express; this is the HK operating company."
```

---

## Flags

| Flag | Meaning |
|---|---|
| `lane_unmapped` | A place name that could not be mapped to a code |
| `no_basis` | A surcharge with no stated basis |
| `missing_divisor` | The volumetric divisor is not stated and is not known from the contract |
| `missing_increment` | The billing increment is not stated |
| `missing_aggregation` | Per-piece or shipment-total aggregation is not stated |
| `missing_wm_parameters` | An LCL row billed on W/M with no stated weight-to-measure basis |
| `unparsed_remark` | A remark that could not be typed. Advisory for approval, but it leaves the rate unenforceable until a human reads it |
| `open_ended_validity` | No end date stated; needs an agreed one |
| `figure_unreadable` | A number that could not be read confidently |
| `zero_ambiguous` | A rate of 0 that could mean "free", "included elsewhere" or "not offered". These are different: priced at zero makes the auditor expect no charge, while "not offered" means this lane has no rate at all and an invoice for it should escalate |
| `negative_figure` | A negative rate. Usually a credit column read as a rate, a minus sign from a footnote marker, or a rebate belonging on its own line. The calculation layer refuses to compute with it (`RateDataError`), so it must be resolved before the row is approved |
| `ladder_anomaly` | A break rate rises with weight |
| `overlap_suspected` | May overlap an existing row's validity |
| `example_mismatch` | The document's own worked example does not reproduce |
| `currency_ambiguous` | Decimal separator or currency could not be determined |
| `region_lane` | Lane is a region, not a code pair |

A flagged row is still submitted — the reviewer needs to see it. What must never happen is
a **filled-in value where a flag belonged**.

Most of these **block approval**: `tools/review_rates.py` refuses to approve a row
carrying one unless the reviewer names that single flag and gives a reason.
`ladder_anomaly` and `unparsed_remark` are advisory and do not block. Adding a flag here
means classifying it in that tool too — a test asserts the two lists agree, because a flag
the gate does not know would pass through silently.
