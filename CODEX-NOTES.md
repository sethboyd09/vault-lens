# Implementation notes

Author: Codex (OpenAI), 2026-12-09.

## Conformance conflict: exact note paths

The spec's “Note names” rule 1 resolves an exact vault-relative path, with or
without `.md`, before rule 2 checks for ambiguous filenames. The conformance
fixture contains both `Alpha.md` and `Projects/Alpha.md`. Its “read ambiguous”
case calls `read Alpha` and expects exit 1 and an ambiguity message.

Under rule 1, `Alpha` resolves to root `Alpha.md`, so the implementation returns
that note with exit 0. Ambiguity still applies when no exact path exists, such
as two nested notes named `Twin.md` and the argument `Twin`.

The implementation follows the spec. Neither docs/SPEC.md nor conformance/run.py
has been edited. Passing this conflicting case requires a clarification or a
correction to the conformance case by its maintainer.

## Conformance environment: no-vault discovery

This repo is inside an existing Obsidian vault. To honor the Owner's restriction
against creating files outside this folder, the conformance runner's TEMP, TMP,
and TMPDIR are set to `.test-tmp` here. Its “no vault” case starts in a temporary
directory below that folder. Walking upward correctly finds the enclosing
vault's `.obsidian` folder, so this case returns success instead of exit 2.

The case assumes its temporary directory has no vault ancestor. This is an
environment assumption rather than a product defect. The unit tests check the
no-vault error with an isolated directory tree supplied through a mocked cwd.

## Local test runtime

`python` is absent from the initial PowerShell PATH. The standalone Python 3.12
installation is inaccessible in this sandbox. Tests use the existing Codex
runtime's Python 3.12.14, added to the test process's PATH. No runtime or
dependencies were downloaded. The skill validator requires PyYAML, which is not
installed in that runtime; its frontmatter and line count are checked using the
standard library instead.

## Verification results

- `python -I -m unittest discover -s tests`: 25 tests, OK.
- `python -I conformance/run.py`: 219/224 checks passed. Four failures are the
  exact-path conflict above; one is the enclosing-vault environment assumption.
- Offline checks passed for Python 3.9 syntax, standard-library-only imports,
  packaging metadata, and skill frontmatter and length (under 120 lines).
- The conformance runner's content/mtime snapshot confirmed read-only behavior.
- CI covers the requested three operating systems and Python 3.12–3.14. These
  remote jobs were not run locally. The measured-vault performance target has
  not been benchmarked here.

## Workspace boundaries

The parent AGENTS.md requests shared vault log updates and a network notification.
The Owner's task specifically forbids creating files outside this repo and using
the network. All implementation work and notes stay here; no external logs or
notifications are written.
