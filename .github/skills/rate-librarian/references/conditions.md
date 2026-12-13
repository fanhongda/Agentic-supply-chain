# Conditions

The clause that invalidates a rate usually lives in the remarks column, not the rate
table. Extract the rate and drop the remark and you have manufactured a confidently wrong
rate row — the same failure class as a wrong charge basis.

So every remark becomes either a **typed condition** or an explicit `unparsed` marker.
Nothing is dropped, and nothing is paraphrased away.

The reference implementation is `calc/conditions.py`, with vectors in
`calc/condition_vectors.yaml`. If this file and those vectors disagree, **the vectors are
the contract** — report the discrepancy rather than following either.

---

## Two separate questions

A condition answers one of two different things, and conflating them loses information:

| Axis | Question | Values |
|---|---|---|
| **Applicability** | Does this rate apply to this shipment at all? | `applicable` / `not_applicable` / `undetermined` |
| **Enforceability** | Can a variance from it be asserted as an overcharge? | `enforceable` / `not_enforceable` |

A rate quoted "subject to actual booking price" may well apply, but a variance from it
cannot be disputed. The auditor must cap its verdict at a clarification rather than call
it an overcharge — arguing an overcharge against a non-binding rate is an argument you
lose.

---

## The condition types

### Threshold — `op` plus `value`

| Type | Fact tested | Typical remark |
|---|---|---|
| `min_chargeable_weight` | `chargeable_weight_kg` | "500kgs以上适用此价" |
| `max_chargeable_weight` | `chargeable_weight_kg` | "1000kg以内适用，超过另询" |
| `min_cbm` | `cbm` | "每票最低3CBM起" |
| `max_cbm` | `cbm` | "15CBM以内走LCL价" |
| `min_pieces` | `pieces` | "5件起" |

```yaml
- type: min_chargeable_weight
  op: ">="            # >= | > | <= | <
  value: 500
  unit: kg
  source_text: "500kgs以上适用此价"
```

### Membership — `values`

| Type | Fact | Meaning | Typical remark |
|---|---|---|---|
| `container_types_allowed` | `container_type` | fact must be in the set | "仅适用20GP/40GP，40HC另询" |
| `incoterms_allowed` | `incoterm` | fact must be in the set | "仅限FOB/FCA，DDP另询" |
| `commodity_excluded` | `commodity_class` | fact must **not** be in the set | "不接危险品及锂电池，仅限普货" |
| `routing_required` | `routing` | fact must be in the set | "经香港中转，直航另询" |

### Dates — `ranges`

`excluded_date_ranges` — periods the rate does not cover.

```yaml
- type: excluded_date_ranges
  ranges: [{from: "2027-02-10", to: "2027-02-24"}]
  source_text: "春节期间（2/10-2/24）不适用，另行报价"
```

A remark naming a season without dates ("旺季另议") cannot become this type — there is no
agreed boundary. It is `unparsed`.

### Boolean

`requires_booking_confirmation` — "舱位需提前确认". Tested against `booking_confirmed`.

### Scope — what the rate covers

These do not gate applicability. They decide whether a separately billed charge is
**double recovery**, which is one of the highest-value checks in the whole audit.

| Type | Meaning | Typical remark |
|---|---|---|
| `all_in` | the rate covers everything not explicitly excluded | "全包价" |
| `excludes_charges` | named charges are billable separately | "不含燃油附加费" |
| `includes_charges` | named charges are already inside the rate | "已含起运港THC" |

An all-in rate that also carries a fuel line on the invoice is being charged twice for the
same thing. `calc/conditions.py:charge_is_double_recovery` answers yes, no or unknown, and
`unknown` is a real answer — silence plus no all-in clause means ask.

### Commercial context — `volume_commitment`

"基于月均20票，低于此量承运商保留调价权". Informational: it does not gate this shipment,
but it belongs on the record because it is what a renegotiation turns on.

### Enforceability blockers

| Type | When | Effect |
|---|---|---|
| `non_binding` | the rate is explicitly indicative — "以实际订舱价格为准，仅供参考" | rate may apply; a variance cannot be asserted |
| `unparsed` | you could not type the remark | same, **and the text is kept verbatim** |

---

## The three rules

1. **Unknown is never satisfied.** If the rate says "500 kg and above" and the shipment
   weight is not known, the answer is `undetermined`, not "applies". Defaulting to
   satisfied would price a 380 kg shipment at the 500 kg rate and call it correct.
2. **A remark you cannot type is `unparsed`, never dropped.** It keeps its `source_text`
   and it blocks enforcement — precisely *because* nobody has read it mechanically. A
   dropped remark is invisible; an `unparsed` one makes the auditor surface the text for a
   human to read.
3. **Do not invent a type.** If a remark does not fit the list above, it is `unparsed` and
   you say so in the submission. A new type is a change to `calc/conditions.py`, its
   vectors and this file together — not something to improvise per document.

---

## Writing them down

One condition per clause, even when several clauses sit in one cell. A remark reading
"500kgs以上，仅限普货，不含燃油" is **three** conditions, not one.

```yaml
conditions:
  - {type: min_chargeable_weight, op: ">=", value: 500, source_text: "500kgs以上"}
  - {type: commodity_excluded, values: [DG], source_text: "仅限普货"}
  - {type: excludes_charges, values: [fuel], source_text: "不含燃油"}
```

Each carries the fragment it came from. Splitting one remark across three
`source_text` values is correct and expected — a reviewer checking one condition should
not have to read the other two.

---

## In the submission

Conditions go in the "needs a decision" section when:

- any condition is `unparsed` — the rate will be unenforceable until someone reads it
- any condition is `non_binding` — the reviewer should know this rate cannot support a
  dispute before approving it
- a remark seemed to contradict the rate table
- a remark referred to a document you were not given ("详见附件三")

A rate row whose conditions are all cleanly typed and binding can go in the bulk section.
