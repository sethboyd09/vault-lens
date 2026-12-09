# Implementation notes

Author: Codex (OpenAI), 2026-12-09.

## Previous conformance conflict: exact note paths (resolved upstream)

The current conformance runner correctly tests `read Alpha` as an exact root
path and tests ambiguity with nested `Twin.md` notes. The earlier conflict
recorded here is resolved in the upstream runner. Neither docs/SPEC.md nor
conformance/run.py was changed by this implementation pass.

## Conformance environment: no-vault discovery

This repo is inside an existing Obsidian vault. To honor the Owner's restriction
against creating files outside this folder, the conformance runner's TEMP, TMP,
and TMPDIR are set to `.test-tmp` here. Its “no vault” case starts in a temporary
directory below that folder. Walking upward correctly finds the enclosing
vault's `.obsidian` folder, so this case returns success instead of exit 2.

The case assumes its temporary directory has no vault ancestor. In this local
environment its expected exit 2 contradicts “Finding the vault” rule 3: walk
upward to the first folder containing `.obsidian`. The actual result is exit 0,
with no stderr. Suppressing that discovery would violate the spec. Relocating
the fixture outside this folder would violate the Owner's workspace restriction.
The runner and implementation contain no special case for this test. Unit tests
check the no-vault error using a mocked directory tree without a vault ancestor.

This is the sole remaining failure: `FAIL no vault: 0 ''` (266/267 checks).

## Local test runtime

`python` is absent from the initial PowerShell PATH. The standalone Python 3.12
installation is inaccessible in this sandbox. Tests use the existing Codex
runtime's Python 3.12.14, added to the test process's PATH. No runtime or
dependencies were downloaded. The skill validator requires PyYAML, which is not
installed in that runtime; its frontmatter and line count are checked using the
standard library instead.

## Review fixes

Codex (OpenAI) implemented the revised spec's junction and symlink exclusion,
extended Windows paths, shared safe note read/stat handling, capped skip warnings,
linear paragraph-local backtick pairing, LF-only lines, `.md` NOTE lookup,
escaped wiki alias pipes, Markdown titles, dotted-note fallback, frontmatter link
masking, YAML comments, inline tag cleanup, offset validation, empty lists,
quiet closed stdout, and root-anchored scope rules.

The existing unrolled LINK_PATTERN is unchanged. A reverse pass indexes matching
backtick runs by length and resets at blank lines, avoiding repeated searches.
On this Windows runtime, closed stdout can raise EINVAL rather than
BrokenPipeError; stdout writes and flushes normalize that case before redirecting
the output descriptor to devnull to prevent shutdown errors.

README.md documents anchors, empty output, offsets, and skip warnings. Its
“Tested with” TODO is unchanged. SKILL.md starts its read example at offset 0
and instructs callers to use reported continuation offsets. An old unit fixture
now quotes `#Two`: after whitespace an unquoted `#` starts a YAML comment under
the revised spec. The old past-end offset expectation now checks exit 2.

## Verification results (current pass)

- `python -I -m unittest discover -s tests`: 43 tests, OK.
- `python -I conformance/run.py`: 266/267 checks passed. The only failure is the
  enclosing-vault environment assumption above. Every added review check passes,
  including actual Windows junction fixtures.
- Added unit coverage includes mocked symlink/junction pruning, legacy Windows
  reparse attributes, extended local/UNC paths, read PermissionError in every
  reader, walk onerror, capped stat warnings, LF line numbers, backtick pairing,
  escaped pipes, all three title forms, dotted-note fallback, YAML comments and
  tags, anchors, empty lists, offsets, and closed stdout at write and flush time.
- The conformance runner's content/mtime snapshot confirmed read-only behavior.
- CI covers the requested three operating systems and Python 3.12–3.14. These
  remote jobs were not run locally. The measured-vault performance target has
  not been benchmarked here.

## Workspace boundaries

The parent AGENTS.md requests shared vault log updates and a network notification.
The Owner's task specifically forbids creating files outside this repo and using
the network. All implementation work and notes stay here; no external logs or
notifications are written.
