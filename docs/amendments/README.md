<!-- kit: governance v0.1.1 -->
# Amendments — ocrmd

> The append-only log of changes to [the constitution](../constitution.md), one numbered record per amendment.

Process: constitution § 8.

- File name: `NNNN-kebab-slug.md`, next free number, never reused. Copy [0000-template.md](0000-template.md).
- Status: `proposed` → `ratified` (PR merged) | `rejected` | `withdrawn` | `superseded`.
- Validate: `python3 <bamr87/bamr87>/tools/governance_lint.py check .`

| # | Title | Status | Affects |
| --- | --- | --- | --- |
| [0001](0001-ratify-constitution.md) | Ratify the constitution | ratified on merge | whole constitution |
| [0002](0002-mission-statement.md) | Missions | proposed | constitution §1; PRD §1.1; feature OCRMD-011 |
| [0003](0003-unwrap-amendment-steps.md) | One paragraph per line in § 8 | proposed | constitution § 8 (whitespace only) |
