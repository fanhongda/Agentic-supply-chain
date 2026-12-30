# Agentic Supply Chain

A collection of agentic tools and Claude skills for supply chain operations — built for practitioners who want AI to do the routine work so they can focus on decisions that matter.

## Design & research

- [`design.md`](./design.md) — architecture, and how each asset maps onto the target platform
- [`research/2026-11-landscape.md`](./research/2026-11-landscape.md) — open-source landscape, data sources, testing approaches
- [`evals/README.md`](./evals/README.md) — the eval suite: platform-neutral corpus, graders, how to run it
- [`docs/trial-guide.md`](./docs/trial-guide.md) — running a batch of real invoices through `tools/audit_invoices.py`, scoring it against a person's own answers, and reading what stopped a clean result
- [`docs/vscode-copilot-setup.md`](./docs/vscode-copilot-setup.md) — trying the skills in VS Code + GitHub Copilot agent mode: no install step for the skills themselves, a virtual environment for the checks, and what a working run looks like
- [`docs/rate-intake.md`](./docs/rate-intake.md) — getting rates out of heterogeneous forwarder spreadsheets, standard RFQs and loose text, without losing the remarks
- [`forwarder-profiles/`](./forwarder-profiles/) — one reviewed layout mapping per forwarder template, so a spreadsheet is interpreted once rather than re-read every renewal
- [`docs/rate-resolution.md`](./docs/rate-resolution.md) — how an invoice finds its contract and rate: extraction, human review, the rate store, and the escalation process
- [`dataverse/tables.yaml`](./dataverse/tables.yaml) — the rate store as a buildable spec: 11 tables, columns, constraints, views
- [`docs/escalation-templates.md`](./docs/escalation-templates.md) — the escalation emails, one thread per gap
- [`docs/agent-flows.md`](./docs/agent-flows.md) — the calculation layer: seven agent flows and integer arithmetic
- [`docs/pac-copilot-setup.md`](./docs/pac-copilot-setup.md) — installing `pac`, the daily pull/push loop, deploying to TEST and PROD
- [`calc/`](./calc/) — shared test vectors and the Python reference implementation that pins the pricing rules
- [`docs/copilot-studio-prerequisites.md`](./docs/copilot-studio-prerequisites.md) — what IT and security need to confirm

**Target platform:** this work ships on Microsoft Copilot Studio (the sanctioned agent platform here);
Claude Code is the development environment. A self-hosted MCP server has to sit inside the company
network, isolated from external Claude, so the calculation layer is built as **agent flows** instead,
with GitHub as the source of truth and `pac copilot` as the sync. See `design.md` D1′ and
`docs/agent-flows.md`.

Two rules for contributions: domain knowledge stays in `SKILL.md` + `references/`, and any pricing
rule change starts in `calc/vectors.yaml` — the vectors are the contract between the Python reference
implementation and the flow expressions, and they are the only thing that makes drift detectable.

The skills follow the Agent Skills open standard, so they load in **GitHub Copilot agent mode** as
well. `skills/` is authoritative; `.github/skills/` is a generated mirror kept in step by
`tools/sync_skills.py` and checked in CI. See `docs/vscode-copilot-setup.md`.

Running the checks needs Python 3.11+ and a virtual environment — `python -m venv .venv`, then
install `requirements-dev.txt` into it. Not a bare `pip install`: managed machines usually block
it, and modern Python refuses it with `externally-managed-environment`.

---

## Skills

### [`rate-librarian`](./skills/rate-librarian/)

Extracts rates from contracts, annexes, amendments and quotes into structured draft rows
with provenance, for a human reviewer to approve. It never approves its own extraction and
never touches the audit path — the two skills are kept apart on purpose, so that a misread
figure cannot become a payment decision on its own.

### [`logistics-billing-reconciliation`](./skills/logistics-billing-reconciliation/)

A structured Claude skill for auditing freight invoices against source documents. Catches billing errors, unauthorized surcharges, and incoterm violations before you pay.

**Scope:** logistics freight only. Warehouse billing is a separate rate model, not another
transport mode — different contract structure, different charge dimensions, no lanes. See
`docs/rate-resolution.md` §1.

**Covers:**
- **Express** — DHL Express, FedEx, Shun Feng: chargeable weight (carrier-specific divisors), fuel surcharge verification, duty/tax incoterm checks
- **Sea LCL / FCL** — Quote vs. invoice comparison, container parameters, BAF/CAF verification
- **Air** — Weight/dimension checks, origin & destination handling charges, DDP/DAP incoterm compliance

**Designed to grow:**
- Plug in new carrier surcharge URLs without touching core logic
- `RATE_LOOKUP` hooks marked throughout — swap user prompts for keyed rate-store queries when ready
- Extension point for warehouse billing as the next module

---

## Roadmap

- [ ] Warehouse billing reconciliation module
- [ ] Sea carrier surcharge URL registry (COSCO, MSC, Maersk, Evergreen)
- [ ] Air carrier fuel surcharge registry (Cathay Cargo, SIA Cargo, Emirates SkyCargo)
- [ ] Rate store for live rate card and surcharge lookups (keyed query, not vector search)
- [ ] Combined billing dashboard (freight + warehouse)
