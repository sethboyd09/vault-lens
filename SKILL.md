---
name: vault-lens
description: Use when reading or searching an Obsidian vault cheaply, including when Obsidian is closed or the Obsidian CLI is blocked.
---

# vault-lens

Run `python -I vault_lens.py` from the tool's folder, or `vault-lens` after installation.
Select the vault with `--vault PATH`, `VAULT_LENS_VAULT`, or run from inside it.
The tool reads files directly and never changes the vault.

## Cheapest order

1. `stats` to check scope and note counts.
2. `search --total` to check how broad a query is.
3. `search --context` to locate useful notes with short snippets. If a snippet already shows the fact, stop here.
4. `outline` to find headings and section sizes.
5. `section` to read the relevant heading and its subsections.
6. Use `read --offset` only when needed. Continue from the reported offset.

For a note you already know is short (under about 4,000 characters), reading it whole costs about the same as these steps.

## Commands

Use exact paths when duplicate filenames exist. Heading paths use `Parent > Child`.

```sh
vault-lens --vault /path/to/vault stats
vault-lens search 'dragon "deep lore"' --total
vault-lens search dragon --context --limit 3
vault-lens outline Alpha.md
vault-lens section Alpha.md 'Usage > Detail'
vault-lens read Alpha.md --offset 0
vault-lens links Alpha.md
vault-lens backlinks Alpha.md --counts
vault-lens unresolved --counts
vault-lens orphans
vault-lens tags --counts
vault-lens changed --since 2h --limit 10
vault-lens files --path Projects --all
```

Search requires every term; quote phrases inside the query. Add `--case` for case
sensitivity or `--path Projects` to narrow the folder. `changed --since` accepts
`Nd`, `Nh`, `Nm`, or a local date such as `2026-12-01`.

## Budgets

- `--max-chars N`: default 4000, minimum 200. Includes text truncation footers.
- `--limit N`: maximum search results (default 10) or changed notes (default 20).
- `--context`: up to three snippets per search result, each at most 160 characters.
- `--offset N`: continuation position within a note or selected section. Use the
  reported continuation offset; an offset beyond the content length exits 2.
- `--json`: structured output. Lists ignore `--max-chars`; read and section content
  still use it and return `next_offset` when truncated.

Global `--vault`, `--max-chars`, and `--json` work before or after the command.
Prefer capped text for exploration. Use JSON when structured results are needed.

Empty lists print `(none)` (`[]` with JSON); search prints `No matches.`.
Unreadable paths are skipped with capped stderr warnings. Symlinks and Windows
junctions are excluded. In `.vault-lens`, `/tmp/` matches only the root folder;
`tmp/` matches that folder name at any depth.
