<!-- kit: governance v0.1.0 -->
# 0003 — One paragraph per line in § 8

- **Status:** proposed
- **Date:** 2026-12-12
- **Proposed by:** Claude Code (agent)
- **Ratified by:**
- **Affects:** constitution § 8 (whitespace only; no rule changes); PRD none; features none
- **Supersedes:** none
- **Related:** issue #52 (the markdown-oneline gate, UPS-QA-05)

## Context

Issue #52 adds the fleet's markdown-oneline gate (prose kit 0.6.0). The gate does not limit itself to the files a pull request changes. Once any Markdown file changes, it runs `tools/unwrap-prose.py --write` over every tracked Markdown file and pushes the result back to the pull request's branch. Two list items in constitution § 8 (steps 1 and 3) are hard-wrapped across two lines. Left as they are, the first later pull request that touches any Markdown would have this file rewritten by the gate's repair commit, with no amendment record. § 8 forbids exactly that.

## Amendment

Join the continuation lines of § 8 steps 1 and 3 to their item lines, so that each step is one line. The words, their order and every rule are unchanged. The new lines are:

1. **Propose** — open a PR that adds the record (`Status: proposed`) *and* the edit to this file it describes. Name what it affects: constitution sections, PRD requirement ids, feature ids.

3. **Ratify** — merging the PR ratifies it. The record says `Status: ratified` and `Ratified by:` the PR. A rejected or withdrawn PR keeps its record with that status; numbers are never reused.

## Consequences

None for humans or agents: no rule changes. The constitution now passes `unwrap-prose.py --check`, so the gate never has a reason to edit it.
