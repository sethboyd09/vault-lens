# vault-lens specification

vault-lens is a read-only command-line tool that lets AI agents (Claude Code, Codex, others) query an Obsidian vault cheaply. It reads the vault's files directly, so it works with Obsidian closed and inside agent sandboxes that cannot start Obsidian's own CLI. Every answer has a size budget.

Author of this spec: Claude (Anthropic). Implementation: Codex (OpenAI).

## Problems it must fix (from measurements of Obsidian CLI 1.15.1 on a 28,131-file vault)

| # | Obsidian CLI limit | vault-lens rule |
|---|---|---|
| L1 | Works only while Obsidian is open | Reads files directly; never talks to Obsidian |
| L2 | Codex's Windows sandbox gets "Access is denied" starting `Obsidian.com` | Pure Python stdlib, run with `python vault_lens.py` |
| L3 | `read` returns whole notes only | `section`, `outline` with sizes, `read --offset` |
| L4 | No output cap; `limit` counts files | Global `--max-chars` on every command; snippets ≤ 160 chars |
| L5 | Images, code repos and logs count as files and orphans | Only `.md` files are notes; scope file and Obsidian's own excluded-files setting are honoured |
| L6 | Plain-text search, no ranking, no "changed since" | Ranked search, `changed --since` |
| L7 | First query waits for Obsidian's index (70 s measured) | No index to build; a scan of the measured vault must finish in under 3 s |

## Runtime

- One file, `vault_lens.py`, Python 3.9 or newer, standard library only. Must run with `python -I vault_lens.py`.
- Also installable (`pip install .`) as the console command `vault-lens` (pyproject.toml, entry point `vault_lens:main`).
- Read-only: it never creates, changes or deletes anything in the vault. No network. No cache files.
- Output is UTF-8 on every platform (reconfigure stdout/stderr) with LF line endings (never CRLF).
- Paths in output are vault-relative with `/` separators. "Sorted" paths use plain code-point order of that string (so `Zeta.md` sorts before `alpha.md`).
- Text output ends with exactly one newline. Content printed by `read` and `section` gets a newline added only if it does not already end with one.

## Finding the vault

1. `--vault PATH` if given (must be a directory, else exit 2).
2. Else environment variable `VAULT_LENS_VAULT`.
3. Else walk up from the current directory to the first folder that contains a `.obsidian` folder.
4. Else exit 2 with `vault-lens: no vault found (use --vault or VAULT_LENS_VAULT)`.

## Scope (which files count)

A file is **in scope** unless excluded by any of:

0. Any file or folder whose name starts with `.` (Obsidian hides these too; this also hides `.vault-lens` itself).
1. Built-in excluded folder names, at any depth: `.git`, `.obsidian`, `.trash`, `node_modules`, `__pycache__`, `.venv`, `venv`, `.tox`, `.mypy_cache`, `.pytest_cache`.
2. Obsidian's own "Excluded files": the `userIgnoreFilters` list in `.obsidian/app.json` (missing or malformed file = no filters). An entry ending in `/` excludes that folder path (vault-relative prefix). Other entries are matched like Obsidian: a plain string is a vault-relative path prefix; an entry wrapped in `/.../` is a JavaScript-style regex tested against the vault-relative path (use Python `re.search`; an invalid regex is ignored).
3. The scope file `.vault-lens` at the vault root, if present. Syntax, one rule per line:
   - Blank lines and lines starting with `#` are ignored.
   - `dir/` excludes a folder at any depth whose vault-relative path matches the glob (`fnmatch`, case-insensitive), or whose name matches when the pattern has no `/` before the final one.
   - Any other line is a glob matched (case-insensitive) against the vault-relative path and against the file name.
   - A line starting with `!` re-includes paths that match the rest of the line (later rules win, like `.gitignore`).
   - A leading `/` anchors the rule at the vault root (`/tmp/` excludes only the top-level `tmp` folder); the `/` is not part of the glob.
   Excluded folders must be pruned during the walk (do not descend into them).
4. Symbolic links and Windows junctions (directory or file) are never followed and never listed. This prevents walk loops and reading outside the vault.

### Walk and read errors

The tool never stops because of one bad file or folder. A folder the walk cannot list, a file that cannot be read (locked, permission denied, deleted mid-scan) or a path too long to open is skipped, and stderr gets one line per skip: `vault-lens: skipped <vault-relative path>: <reason>` (at most 20 such lines, then `vault-lens: skipped <k> more`). The exit code is unchanged by skips. Skip reasons are the short OS reason (`strerror`), never an absolute or `\\?\` path. Exception: the NOTE named on the command line of `read`, `section`, `outline` or `links` is not skipped: if it cannot be read, exit 2 with `vault-lens: cannot read <path>: <reason>`. Only symlinks and junctions (reparse tags MOUNT_POINT and SYMLINK) count as links; other reparse points, such as OneDrive online-only files, are ordinary files. On Windows, use the `\\?\` extended-length prefix for filesystem calls so paths over 260 characters still work.

**Notes** are in-scope files whose extension is `.md` (case-insensitive). **Attachments** are all other in-scope files. Only notes are searched, read, tagged, linked from, or reported as orphans. Attachments only matter as link targets.

## Reading notes

- Decode UTF-8 with `errors="replace"`; strip a leading BOM; treat `\r\n` and `\r` as `\n`.
- Only `\n` ends a line. Form feed, vertical tab, U+0085, U+2028, U+2029 and similar are ordinary characters (do not use `str.splitlines()`); line numbers count `\n` only.
- Frontmatter: a block at the very start delimited by `---` lines. It is not part of the body for search scoring of headings, but it is part of `read` output.
- Fenced code blocks (``` or ~~~, any length ≥ 3, closed by the same fence character with at least the same length) and inline code spans (`` `x` ``) are ignored when finding links, tags and headings. Search still searches them. An inline code span is a backtick run closed by a run of the same length within the same paragraph (a blank line ends a paragraph, as in CommonMark); an unmatched backtick run is ordinary text. Pairing must be linear time.

## Note names (the NOTE argument)

Resolution order, first hit wins:
1. Exact vault-relative path (with or without `.md`, `/` or `\` separators, case-insensitive on Windows and macOS, case-sensitive elsewhere — simplest correct rule: try case-sensitive first, then case-insensitive).
2. File name without `.md` equals NOTE with any trailing `.md` removed (case-insensitive; so `Alpha.md` finds `sub/Alpha.md`). If several notes match, exit 1 with stderr:
   `vault-lens: "<NOTE>" matches <n> notes:` followed by one path per line.
3. Nothing: exit 1 with `vault-lens: note not found: <NOTE>`.

## Links

Found in note bodies outside code:
- Wikilinks `[[target]]`, `[[target|alias]]`, `[[target#heading]]`, `[[target#^block]]`, `[[#heading]]` (self link: ignored), embeds `![[...]]` the same. Inside tables Obsidian writes the alias pipe as `\|`: `[[target\|alias]]` is the same as `[[target|alias]]`.
- Markdown links `[text](target)` and `![alt](target)` where target is not a URL (has no `scheme:`) and not starting with `#`. Remove an optional title first (`"t"`, `'t'` or `(t)` after whitespace at the end). URL-decode (`%20`). Strip a `#fragment`. A target in `<...>` has the brackets removed. Parsing must be linear time (multi-MB `data:` image targets exist in real vaults).
- Links inside frontmatter are ignored.

Resolution of a link target T from note S (target text before `#`, trimmed):
1. If T has an extension other than `.md`, first look for a file with that full name; if there is none, look for a note named T + `.md` (so `[[Note.v2]]` finds `Note.v2.md`). Otherwise compare against notes with `.md` appended.
2. Markdown links: first try relative to S's folder (normalised, `..` allowed but not above the vault root), then vault-root relative.
3. Wikilinks and fallback: candidates are in-scope files whose vault-relative path ends with `/T(.md)` or equals `T(.md)` (case-insensitive). If one, it is the target. If several: prefer the one in S's own folder, then the shortest path, then alphabetical.
4. Links to excluded files count as unresolved.

## Tags

- Inline `#tag` in body outside code: `#` preceded by start of line or whitespace, followed by `[\w/-]+` containing at least one non-digit character. Headings (`# Title`) are not tags (a `#` followed by a space is never a tag).
- Frontmatter `tags:` (or `tag:`) as a YAML list (`- a` lines or `[a, b]`) or a comma/space separated string; a leading `#` is dropped; a YAML comment (whitespace then `#` to end of line) is removed first.
- Inline tags: a trailing `/` is not part of the tag, and a tag must contain at least one letter or digit that is not `-`, `_` or `/` (so `#--` is not a tag).
- Tags compare case-insensitively and are reported in lowercase.
- Nested tags count separately (`#lore/deep` counts as `#lore/deep`, not as `#lore`).

## Global options

| Option | Meaning |
|---|---|
| `--vault PATH` | Vault folder |
| `--max-chars N` | Output budget, default 4000, minimum 200 |
| `--json` | JSON output (see each command) |

### Budget rule

Text output never exceeds `--max-chars` characters, counting the final footer line. When output must be cut:
- List commands keep whole lines and end with `… <k> more lines (raise --max-chars)`.
- `read` and `section` cut the content and end with `… truncated at char <c> of <n>; next: --offset <c>` (where `c` and `n` are offsets in the note/section content, not the output).
JSON output is never cut by `--max-chars`, but list commands in JSON honour `--limit` where they have one.

## Commands

Exit codes: 0 success (including "no matches"), 1 note/heading not found or ambiguous, 2 usage or vault error. Errors go to stderr prefixed `vault-lens: `.

Empty results: list commands with nothing to list print exactly `(none)` (search keeps `No matches.`); JSON prints `[]`.

If stdout is closed early (for example piped into `head`), exit 0 quietly.

### `search QUERY [--path FOLDER] [--limit N] [--context] [--case] [--total]`

- QUERY is split into terms by whitespace; `"quoted phrases"` are one term. A note matches when every term occurs in its file name (without `.md`) or its full text (frontmatter included). Case-insensitive unless `--case`.
- `--path` limits to notes under that vault-relative folder.
- Score = total occurrences of all terms in the text + 10 if every term occurs in the file name.
- Order: score descending, then path ascending. `--limit` default 10.
- Text output: `<path>\t<score>` per note. With `--context`: after each note line, up to 3 lines `  <line number>: <snippet>` for the first 3 lines containing any term. A snippet is the line trimmed of surrounding whitespace; if longer than 160 characters it is cut to a 160-character window that contains the first match on that line, with `…` replacing the removed parts (the result including `…` characters is at most 160 characters).
- If more notes matched than `--limit`: final line `… <k> more notes (raise --limit)`.
- No matches: `No matches.`
- `--total`: print only the number of matching notes.
- JSON: `{"total": n, "results": [{"path", "score", "snippets": [{"line", "text"}]}]}` (snippets only with `--context`, else empty list).

### `read NOTE [--offset N]`

Prints the note content (after decoding/normalising) from character offset N (default 0), cut by the budget rule. JSON: `{"path", "chars", "offset", "content", "truncated": bool, "next_offset": int|null}` — JSON content is cut at `--max-chars` too for `read` and `section` (they are the commands whose purpose is the budget), and `next_offset` says where to continue. An offset greater than the content length exits 2 with `vault-lens: offset <N> is past the end (<n> chars)`; an offset equal to the length prints nothing (empty output) with exit 0. The same applies to `section --offset`.

### `outline NOTE`

One line per heading (ATX headings `#`–`######` outside code; setext not required): `<hashes> <heading text>\t<line>\t<chars>` where `chars` is the length of that section including its subsections (from the heading line to before the next heading of the same or higher level, or end of note). JSON: list of `{"level", "text", "line", "chars"}`.

### `section NOTE HEADING [--offset N]`

HEADING matches a heading's text case-insensitively, after trimming. It may also be a path `Parent > Child` that must match nested headings in order. First match wins. Output: the section text (heading line included, through the end of its subsections), cut by the budget rule. Not found: exit 1, stderr `vault-lens: heading not found: <HEADING>` then `Headings: ` and the heading texts joined by `; ` (cut to 500 characters). JSON like `read` plus `"heading"`.

### `links NOTE`

One line per distinct link target in order of first appearance: `<target>\t<resolved path or UNRESOLVED>`, where `<target>` is the link text as written before any `|` alias and `#` fragment, trimmed (markdown links: the target after URL-decoding and removing `<>`). `[[Alpha]]` and `[[Alpha#Usage]]` are one target. JSON: list of `{"target", "path"}` (`path` null when unresolved).

### `backlinks NOTE [--counts]`

Notes linking to NOTE (excluding NOTE itself), one path per line sorted by path; with `--counts`, `<path>\t<count>` sorted by count descending then path. JSON: list of `{"path", "count"}`.

### `unresolved [--counts]`

Distinct unresolved targets, one per line sorted alphabetically (case-insensitive), as `<target>\t<first source path>`; with `--counts`, `<target>\t<count>\t<first source path>` sorted by count descending then target. "First source" is the first by path order. JSON: list of `{"target", "count", "source"}`.

### `orphans`

Notes with no incoming link from any other note, one path per line sorted. JSON: list of paths.

### `tags [--counts]`

Tags sorted by number of notes using them (descending) then name: `#tag\t<notes>` (always with counts; `--counts` accepted for Obsidian-CLI familiarity). JSON: list of `{"tag", "notes"}`.

### `changed [--since SPEC] [--limit N]`

Notes modified since SPEC, newest first: `<YYYY-MM-DD HH:MM>\t<path>\t<chars>` (local time; chars = character count). SPEC is `<n>d`, `<n>h`, `<n>m` (minutes), or `YYYY-MM-DD` (local midnight). Default `--since 1d`, `--limit` default 20; footer `… <k> more notes (raise --limit)`. JSON: list of `{"modified" (ISO 8601 local, minutes), "path", "chars"}`.

### `files [--path FOLDER] [--all]`

Notes (or with `--all`, notes and attachments) one path per line sorted. JSON: list of paths.

### `stats`

```
vault	<absolute vault path>
notes	<n>
attachments	<n>
excluded_items	<excluded files plus pruned folders, each pruned folder counted once>
scope	<.vault-lens|none>
obsidian_filters	<n>
```

JSON: object with those keys (`vault`, `notes`, `attachments`, `excluded_items`, `scope`, `obsidian_filters`).

## Performance

On the measured vault (28,131 files, 738 notes, 16 GB) with a scope file excluding code folders, `stats` and `search` must each finish in under 3 seconds on a laptop. Do not read attachment contents; do not stat files you will not report.

## Output stability

Output formats above are an interface; conformance tests compare them exactly.
