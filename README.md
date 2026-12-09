# vault-lens

vault-lens is a read-only command-line tool for cheap queries over an Obsidian vault. It reads files directly, works while Obsidian is closed, and caps text output. It uses Python 3.9+ and the standard library. Claude (Anthropic) wrote the spec; Codex (OpenAI) implemented it.

## Why

Measured with Obsidian CLI 1.15.1 on a 28,131-file vault:

| # | Obsidian CLI limit | vault-lens rule |
|---|---|---|
| L1 | Works only while Obsidian is open | Reads files directly; never talks to Obsidian |
| L2 | Codex's Windows sandbox gets "Access is denied" starting `Obsidian.com` | Pure Python stdlib, run with `python vault_lens.py` |
| L3 | `read` returns whole notes only | `section`, `outline` with sizes, `read --offset` |
| L4 | No output cap; `limit` counts files | Global `--max-chars` on every command; snippets ≤ 160 chars |
| L5 | Images, code repos and logs count as files and orphans | Only `.md` files are notes; scope file and Obsidian's own excluded-files setting are honoured |
| L6 | Plain-text search, no ranking, no "changed since" | Ranked search, `changed --since` |
| L7 | First query waits for Obsidian's index (70 s measured) | No index to build; a scan of the measured vault must finish in under 3 s |

## Install

Download [vault_lens.py](vault_lens.py) and run it with Python. Or install from GitHub:

```sh
python -m pip install git+https://github.com/sethboyd09/vault-lens.git
vault-lens --vault /path/to/vault stats
```

## Quick examples

Run from inside your vault, set `VAULT_LENS_VAULT`, or pass `--vault PATH`.

```sh
python -I vault_lens.py stats
python -I vault_lens.py search 'dragon "deep lore"' --context --limit 3
python -I vault_lens.py search dragon --total
python -I vault_lens.py --max-chars 1000 read Alpha.md --offset 0
python -I vault_lens.py outline Alpha.md
python -I vault_lens.py section Alpha.md 'Usage > Detail'
python -I vault_lens.py links Alpha.md
python -I vault_lens.py backlinks Alpha.md --counts
python -I vault_lens.py unresolved --counts
python -I vault_lens.py orphans
python -I vault_lens.py tags
python -I vault_lens.py changed --since 2d --limit 10
python -I vault_lens.py files --path Projects --all
```

Global options work before or after the command. `--max-chars` defaults to 4000 and must be at least 200. List output keeps whole lines and reports omissions. Reads give a continuation offset. `--json` leaves lists uncapped but still budgets read and section content. Search and changed also accept `--limit`.

Empty lists print `(none)` or `[]` with `--json`; an empty search prints `No matches.`. For `read` and `section`, an offset equal to the content length produces empty text output. An offset beyond the end exits 2, so continue using the reported offset rather than guessing one.

## Scope file

Put `.vault-lens` at the vault root. Blank lines and comments are ignored. Globs match paths and filenames without case sensitivity. A trailing `/` matches folders; `repos/` matches that folder name at any depth. A leading `/` anchors a rule at the vault root: `/tmp/` excludes the top-level `tmp` folder while keeping `deep/tmp/`. Later rules win. `!` re-includes a match, with `!/tmp/` re-including that root folder.

```text
# Skip code folders and logs.
repos/
/tmp/
*.log
!keep.log
Archive/
!Archive/
```

Excluded folders are pruned. To re-include a file inside one, re-include its parent folders too. Dot names, built-in exclusions, and Obsidian's `userIgnoreFilters` stay excluded. Plain Obsidian filters match path prefixes; `/regex/` filters use regex search. Only Markdown notes are searched. Attachments can be link targets.

Symlinks and Windows junctions are never followed or listed. Unreadable files, stat failures, and folders that cannot be listed are skipped without changing the exit code. Warnings go to stderr as `vault-lens: skipped <vault-relative path>: <reason>`, capped at 20 lines followed by `vault-lens: skipped <k> more` for additional skips.

## Use it from Claude Code and Codex

Read [SKILL.md](SKILL.md), or copy it into a `vault-lens` skill folder for your agent. It gives the command reference and an order that keeps reads small.

## Tested with

TODO: Claude to fill in the tested vaults, platforms, and timings.

## License

[MIT](LICENSE).
