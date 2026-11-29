# ADR 0007: Fold people into one topic page

- Status: Accepted
- Date: 2026-11-29
- Amends: ADR 0006 (dynamic scopes and Agent Contract)

## Context

ADR 0006 kept three dynamic scopes: `topics`, `areas`, and `people`. In practice one user knows only a handful of people worth remembering, each with one or two Facts. One page per person costs a Memory Index line per person in every host's global rules, and the Contract invited Agents to keep adding per-person pages. Facts about the same people also drifted into topic pages such as `topics/family.md`.

The Contract had grown to ten rules, several of which restated ownership that host global rules already carry.

## Decision

- Dynamic pages live only directly under `topics/` and `areas/`. The `people/` scope is removed.
- Everyone the user knows shares one page, `topics/people.md`. "People" remains a kind of fact Keepygaga holds; it is no longer a scope.
- Markdown left under `people/` is not indexed. `keepygaga check` reports it as misplaced, like any other Markdown outside the allowed scopes, so the user can move it.
- The Agent Contract is condensed to seven rules (contract version 11) without dropping any boundary: trust order, exact routing, ownership, exclusions, the projects index format, declarative Facts, write convergence, and deletion authorization stay; wording that host global rules already carry is shortened.

## Consequences

- The Memory Index has two groups, `topics` and `areas`.
- Existing `people/` pages must be merged into `topics/people.md` by hand; Keepygaga does not migrate them.
- The `people_pages` limit stays a retired config field and is ignored.
