# Forwarder profiles

One profile per forwarder per template. See `_schema.yaml` for the fields.

## The loop

```
new rate file arrives
      │
      ├─ a profile's fingerprint matches  →  parse deterministically  →  draft rows
      │
      └─ no profile matches               →  Rate Librarian authors a profile
                                              →  human reviews the PROFILE
                                              →  then parse
```

Reviewing a profile is a one-time cost per template and it buys every renewal
afterwards. Reviewing extracted rows is a per-file cost forever. That asymmetry is
the whole argument for this directory.

## Rules

1. **Only `status: approved` profiles parse production files.** A draft profile can be
   run against a sample to show the reviewer what it produces, and nothing else.
2. **`reviewed_by` must differ from `authored_by`.** Same control as the rate rows.
3. **A fingerprint mismatch stops the parse.** It does not fall back to a best-effort
   read. A template that shifted by one header row maps every rate to the wrong lane,
   and the output looks entirely plausible.
4. **Bump the version, never edit in place.** Rows record the profile version that
   produced them, so a parsing error found later can be traced to every row it touched.
   Editing a profile silently invalidates that trail.
5. **`fixed_values` are claims about the contract, not defaults.** If the file does not
   state the volumetric divisor and you do not know it from the contract, leave it out so
   the row carries a null and a flag. Putting a plausible 5000 there prices every
   shipment on that contract wrongly, quietly.

## Naming

`<forwarder_id>-<scope>-v<n>.yaml` — e.g. `acme-fcl-v1.yaml`, `acme-lcl-v1.yaml`.
One forwarder with separate FCL and air templates gets separate profiles; the
fingerprint is what tells them apart.
