# Repository instructions

Tooling for auditing logistics freight invoices against contracts, rate cards and
carrier surcharge notices. Production runs as agent flows in Microsoft Copilot Studio;
this repository holds the skills, the rules, and the test contract between them.

Read `design.md` before changing anything structural.

## The rules that matter most here

**Never guess a rate, a charge basis, or a lane.** A wrong basis or a wrong contract match
produces a *confidently wrong* verdict: every downstream step runs correctly on a false
premise, and nothing looks broken. Where a value cannot be determined, the answer is a
null plus a flag, or a clarification — never a plausible default. This is the single
constraint the whole design is built around.

**The vectors are the contract.** Pricing and resolution rules live in:

| File | Rules |
|------|-------|
| `calc/vectors.yaml` | chargeable weight, weight breaks, surcharge bases, comparisons |
| `calc/resolution_vectors.yaml` | contract and rate resolution, escalation gap keys |
| `calc/lane_vectors.yaml` | lane key normalization |
| `calc/pricing_vectors.yaml` | pricing every charge on a rate card row |
| `calc/condition_vectors.yaml` | typed conditions from contract remarks |

To change a rule, **change its vector first**, then the reference implementation in
`calc/`. The production calculation runs as agent flows inside a tenant and cannot be
executed here, so these vectors are what keeps the two implementations honest. Code in
`calc/` is a reference implementation, not the production path, and it deliberately
mirrors the flows' integer arithmetic rather than computing in floats.

Run before proposing changes:

```bash
python -m pytest calc/ -q
python evals/build.py --check
python tools/sync_skills.py --check
```

Use the workspace virtual environment at `.venv/`, never the system Python. If it does not
exist yet: `python -m venv .venv`, then install `requirements-dev.txt` into it. Do not run
a bare `pip install` — on a managed machine it is usually blocked, and modern Python
refuses it outright with `externally-managed-environment`. Requires Python 3.11 or later.

## Generated files — do not edit

| Path | Source | Regenerate |
|------|--------|-----------|
| `.github/skills/**` | `skills/**` | `python3 tools/sync_skills.py` |
| `evals/<case>/**` | `evals/corpus/*.yaml` | `python3 evals/build.py` |

`skills/` is authoritative because the eval suite runs against it. Editing the mirror in
`.github/skills/` loses the change on the next sync.

## Data handling

No real invoice, contract, rate card or counterparty name belongs in this repository. All
fixtures are synthetic. When trying a skill against a real document, keep the document
outside the repository and refer to it by absolute path.

## Conventions

- Dates ISO `YYYY-MM-DD`. Money and weight to 2 decimals. Lanes are directional.
- A skill's `description` is one line; trigger detail goes in the body under
  "When to Use This Skill".
- Surcharges always carry a **basis** (`per_kg`, `percent`, `per_teu`, `per_container`,
  `per_cbm`, `per_revenue_ton`). A basis is never defaulted.
