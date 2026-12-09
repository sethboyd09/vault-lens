"""Unit tests; load by filename so discovery also works with Python's -I flag."""

from datetime import datetime, timedelta
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import ntpath
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("vault_lens", ROOT / "vault_lens.py")
vl = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(vl)


class VaultCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def write(self, path, content=""):
        destination = self.root / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content.encode("utf-8"))
        return destination

    def cli(self, *args, prefix=()):
        return subprocess.run(
            [sys.executable, "-I", str(ROOT / "vault_lens.py"), *prefix,
             "--vault", str(self.root), *args],
            capture_output=True, encoding="utf-8", check=False,
        )

    def invoke(self, *args):
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            code = vl.main(["--vault", str(self.root), *args])
        return code, output.getvalue(), errors.getvalue()


class ScopeTests(VaultCase):
    def test_globs_reinclude_and_pruning(self):
        self.write(".vault-lens", "# comment\n\nrepos/\n*.LOG\n!keep.log\nArchive/\n!Archive/\n")
        for path in ("A.MD", "deep/repos/no.md", "repos/no.md", "node_modules/no.md",
                     ".hidden/no.md", "deep/.secret.md", "debug.log", "keep.log", "Archive/yes.md"):
            self.write(path)
        walked = []
        real_scandir = os.scandir

        def tracking_scandir(path):
            walked.append(os.path.relpath(path, vl.fs_path(self.root)).replace(os.sep, "/"))
            return real_scandir(path)

        with patch.object(vl.os, "scandir", tracking_scandir):
            files, notes, stats = vl.scan_vault(self.root)
        self.assertIn(".", walked)  # The tracker really saw the walk.
        self.assertEqual(files, ["A.MD", "Archive/yes.md", "keep.log"])
        self.assertEqual(notes, ["A.MD", "Archive/yes.md"])
        self.assertEqual(stats["excluded_items"], 7)
        self.assertNotIn("repos", walked)
        self.assertNotIn("deep/repos", walked)
        self.assertNotIn("node_modules", walked)

    def test_path_globs_and_later_rules_win(self):
        self.write(".vault-lens", "area/*/\n*.md\n!KEEP.md\nKEEP.md\n!area/Keep.MD\n")
        for path in ("area/Keep.MD", "Keep.md", "area/nested/no.md", "other/yes.txt"):
            self.write(path)
        files, _, _ = vl.scan_vault(self.root)
        self.assertEqual(files, ["area/Keep.MD", "other/yes.txt"])

    def test_obsidian_prefix_folder_regex_and_invalid_regex(self):
        filters = ["Archive/", "Draft", r"/secret\d/", "/[/"]
        self.write(".obsidian/app.json", json.dumps({"userIgnoreFilters": filters}))
        self.write(".vault-lens", "!Archive/\n!Draft.md\n")
        for path in ("Archive/no.md", "Archive2/yes.md", "Draft.md", "Drafts/no.md",
                     "private/secret3/no.md", "private/secretX/yes.md"):
            self.write(path)
        _, notes, stats = vl.scan_vault(self.root)
        self.assertEqual(notes, ["Archive2/yes.md", "private/secretX/yes.md"])
        self.assertEqual(stats["obsidian_filters"], 4)

    def test_missing_or_malformed_obsidian_settings(self):
        self.write("a.md")
        for value in (None, "{", "[]", '{"userIgnoreFilters": null}'):
            if value is not None:
                self.write(".obsidian/app.json", value)
            self.assertEqual(vl.scan_vault(self.root)[1], ["a.md"])

    def test_links_and_junctions_are_pruned_and_not_listed(self):
        for path in ("loop/no.md", "junction/no.md", "keep/yes.md", "file.md", "alias.md"):
            self.write(path)
        real_scandir = os.scandir

        class Entry:
            def __init__(self, entry):
                self._entry, self.name, self.path = entry, entry.name, entry.path

            def is_dir(self, follow_symlinks=True):
                return self._entry.is_dir(follow_symlinks=follow_symlinks)

            def is_symlink(self):
                return self.name in {"loop", "alias.md"}

            def is_junction(self):
                return self.name == "junction"

        class Listing:
            def __init__(self, path):
                self.items = [Entry(e) for e in real_scandir(path)]

            def __enter__(self):
                return iter(self.items)

            def __exit__(self, *exc):
                return False

        with patch.object(vl.os, "scandir", Listing):
            files, notes, _ = vl.scan_vault(self.root)
        self.assertEqual(files, ["file.md", "keep/yes.md"])
        self.assertEqual(notes, files)

    def test_legacy_windows_reparse_detection(self):
        with patch.dict(vl.os.path.__dict__), patch.object(vl.os, "name", "nt"), \
             patch.object(vl.os.path, "islink", return_value=False), \
             patch.object(vl.os, "lstat", return_value=SimpleNamespace(
                 st_file_attributes=0x400, st_reparse_tag=0xA0000003)):
            vl.os.path.__dict__.pop("isjunction", None)
            self.assertTrue(vl.is_link("C:\\vault\\junction"))
            vl.os.lstat.return_value.st_reparse_tag = 0x9000601A  # OneDrive online-only file
            self.assertFalse(vl.is_link("C:\\vault\\cloud.md"))
            vl.os.lstat.return_value.st_file_attributes = 0
            self.assertFalse(vl.is_link("C:\\vault\\ordinary.md"))

    def test_legacy_windows_entry_reparse_detection(self):
        # Python < 3.12 DirEntry has no is_junction(); the cached reparse attribute decides.
        def stat_with(attributes, tag):
            return lambda follow_symlinks: SimpleNamespace(st_file_attributes=attributes,
                                                           st_reparse_tag=tag)

        entry = SimpleNamespace(is_symlink=lambda: False, stat=stat_with(0x400, 0xA0000003))
        with patch.object(vl.os, "name", "nt"):
            self.assertTrue(vl.entry_is_link(entry))  # junction
            entry.stat = stat_with(0x400, 0x9000601A)  # OneDrive online-only: still a file
            self.assertFalse(vl.entry_is_link(entry))
            entry.stat = stat_with(0, 0)
            self.assertFalse(vl.entry_is_link(entry))

    def test_windows_extended_paths(self):
        with patch.object(vl.os, "name", "nt"), patch.object(vl.os, "path", ntpath):
            self.assertEqual(vl.fs_path("C:\\vault\\a.md"), "\\\\?\\C:\\vault\\a.md")
            self.assertEqual(vl.fs_path("\\\\server\\share\\a.md"),
                             "\\\\?\\UNC\\server\\share\\a.md")
            self.assertEqual(vl.fs_path("\\\\?\\C:\\vault\\a.md"), "\\\\?\\C:\\vault\\a.md")

    def test_root_anchors_and_reinclusion(self):
        self.write(".vault-lens", "/top/\n/root.md\n/keep.md\n!/keep.md\n")
        for path in ("top/no.md", "deep/top/yes.md", "root.md", "deep/root.md", "keep.md"):
            self.write(path)
        self.assertEqual(vl.scan_vault(self.root)[1],
                         ["deep/root.md", "deep/top/yes.md", "keep.md"])

    def test_walk_error_is_warned_and_skipped(self):
        self.write("good.md")
        self.write("blocked/hidden.md")
        real_scandir = os.scandir

        def scandir(path):
            if os.path.basename(path) == "blocked":
                raise PermissionError(13, "permission denied", path)
            return real_scandir(path)

        with patch.object(vl.os, "scandir", scandir):
            code, output, errors = self.invoke("files")
        self.assertEqual((code, output), (0, "good.md\n"))
        self.assertIn("vault-lens: skipped blocked: ", errors)
        self.assertEqual(len(errors.split("\n")), 2)


class ParsingTests(unittest.TestCase):
    def test_fence_lengths_characters_and_inline_runs(self):
        text = (
            "---\nlinks: '[[Front]]'\ntags: front\n---\n"
            "# Visible\n[[Before]]\n"
            "````python\n[[Hidden]] #hidden\n```\n# Still hidden\n"
            "~~~~\n[[Also hidden]]\n`````\n"
            "~~~\n[[Tilde hidden]]\n~~\n## Hidden\n~~~~\n"
            "`[[Inline]]` ``literal ` [[Inline too]]`` [[After|label]]\n"
        )
        self.assertEqual(list(vl.parse_links(text)), [("Before", False), ("After", False)])
        self.assertEqual([h["text"] for h in vl.headings(text)], ["Visible"])
        self.assertEqual(vl.parse_tags(text), {"front"})
        masked = vl.body_without_code(text)
        self.assertEqual(len(masked), len(text))
        self.assertEqual(masked.count("\n"), text.count("\n"))

    def test_link_forms_alias_fragments_embeds_urls(self):
        text = (
            "[[Alpha]] [[Alpha#Usage|alias]] ![[Beta#^block]] [[#heading]]\n"
            "[space](Some%20Note.md#part) ![alt](<pics/My%20Pic.png#fragment>)\n"
            "[relative](../Note.md) [web](https://example.com) [mail](mailto:x@y)\n"
            "[fragment](#Title) [paren](file(1).png) `[[No]]`\n"
        )
        self.assertEqual(list(vl.parse_links(text)), [
            ("Alpha", False), ("Alpha", False), ("Beta", False),
            ("Some Note.md", True), ("pics/My Pic.png", True),
            ("../Note.md", True), ("file(1).png", True),
        ])

    def test_huge_inline_images_parse_fast(self):
        # Regression (Claude): a 17 MB note of base64 data: images took 6.6 s to parse.
        image = "![](data:image/png;base64," + "QUJD" * 600000 + ")"
        text = (image + "[[Real]]\n") * 4 + "[open](" + "x" * 2000000 + "\n"
        start = __import__("time").perf_counter()
        self.assertEqual(list(vl.parse_links(text)), [("Real", False)] * 4)
        self.assertLess(__import__("time").perf_counter() - start, 2.0)

    def test_headings_sizes_and_nested_selection(self):
        text = "---\n# Not a heading\n---\n# Parent\nIntro\n### Child\nText\n## End\nDone\n"
        outline = vl.headings(text)
        self.assertEqual([(h["text"], h["line"]) for h in outline],
                         [("Parent", 4), ("Child", 6), ("End", 8)])
        self.assertEqual(outline[0]["chars"], len(text[text.index("# Parent"):]))
        self.assertEqual(vl.find_section(text, " PARENT > child "), "### Child\nText\n")
        self.assertEqual(vl.find_section(text, "Parent"), text[text.index("# Parent"):])
        with self.assertRaisesRegex(vl.VaultError, "heading not found"):
            vl.find_section(text, "Child > End")

    def test_inline_tag_boundaries_and_numbers(self):
        text = "# Heading\n#2026 #a2026 #lore/deep #LÖRE x#no (#no)\n`#code`\n~~~\n#hidden\n~~~\n`x`#adjacent\n"
        self.assertEqual(vl.parse_tags(text), {"a2026", "lore/deep", "löre"})

    def test_frontmatter_tag_forms(self):
        for declaration in (
            "tags: [One, '#Two', THREE/deep]",
            "tag: One, '#Two' THREE/deep",
            'tags: "One, #Two THREE/deep"',
            "tags:\n  - One\n  - '#Two'\n  - THREE/deep",
        ):
            with self.subTest(declaration=declaration):
                text = "---\n" + declaration + "\nother: ignored\n---\n#ONE\n"
                self.assertEqual(vl.parse_tags(text), {"one", "two", "three/deep"})

    def test_only_lf_ends_lines(self):
        separators = "\f\v\x85\u2028\u2029"
        text = "first" + separators + "# Hidden\n# Visible\nneedle\n"
        self.assertEqual([(h["text"], h["line"]) for h in vl.headings(text)], [("Visible", 2)])
        self.assertEqual("".join(vl.lf_lines(text)), text)
        self.assertEqual(len(vl.body_without_code(text)), len(text))
        self.assertEqual(vl.frontmatter_end("---\fnot a delimiter\n---\n"), 0)
        self.assertEqual(vl.frontmatter_end("---\na: b\f---\n---\n"), len("---\na: b\f---\n---\n"))

    def test_backticks_pair_within_paragraph_and_unmatched_are_text(self):
        text = "Press ` key\n\n# Visible\n[[Yes]] #tag\n\nEnd `\n"
        self.assertEqual(list(vl.parse_links(text)), [("Yes", False)])
        self.assertEqual(vl.parse_tags(text), {"tag"})
        self.assertEqual([h["text"] for h in vl.headings(text)], ["Visible"])
        self.assertEqual(list(vl.parse_links("`[[No]]\n[[Also no]]` [[Yes]]")), [("Yes", False)])
        self.assertEqual(list(vl.parse_links("`[[One]]\n \t\n[[Two]]`")),
                         [("One", False), ("Two", False)])
        # Many distinct unmatched lengths used to rescan all remaining runs.
        text = " ".join("`" * n for n in range(1, 1600)) + " [[Yes]]"
        start = __import__("time").perf_counter()
        self.assertEqual(list(vl.parse_links(text)), [("Yes", False)])
        self.assertLess(__import__("time").perf_counter() - start, 2.0)

    def test_escaped_wikilink_alias_pipe(self):
        self.assertEqual(list(vl.parse_links("| [[Note\\|alias]] | ![[Other#part\\|alias]] |")),
                         [("Note", False), ("Other", False)])

    def test_markdown_link_titles(self):
        text = ('[a](Note.md "title") [b](Note.md \'title\') [c](Note.md (title)) '
                '[d](<Some%20Note.md#part> "title") [e](file(1).png) '
                '[url](https://example.com "title") [self](#part "title")')
        self.assertEqual(list(vl.parse_links(text)),
                         [("Note.md", True)] * 3 + [("Some Note.md", True), ("file(1).png", True)])

    def test_yaml_comments_and_inline_tag_cleanup(self):
        text = ("---\ntags:\n  - One  # comment\n  - '#Two' # another comment\n"
                "---\n#-- #___ #/ #123 #ok/ #nested/deep/// #_a #1-\n")
        self.assertEqual(vl.parse_tags(text), {"one", "two", "ok", "nested/deep", "_a", "1-"})
        self.assertEqual(vl.parse_tags("---\ntag: One, #Two THREE/deep\n---\n"), {"one"})
        self.assertEqual(vl.parse_tags('---\ntags: [one, two] # comment\n---\n'), {"one", "two"})

    def test_snippet_windows_start_middle_end(self):
        for position in (0, 1, 60, 159, 1000, 1994):
            line = "a" * position + "needle" + "b" * (2000 - position - 6)
            result = vl.snippet("  " + line + "  ", ["needle"])
            with self.subTest(position=position):
                self.assertLessEqual(len(result), 160)
                self.assertIn("needle", result)
                self.assertEqual(result.startswith("…"), position > 60)
                self.assertEqual(result.endswith("…"), position < 1841)
        self.assertEqual(vl.snippet("  short Needle  ", ["needle"]), "short Needle")
        self.assertIsNone(vl.snippet("Needle", ["needle"], case=True))
        expanded = vl.snippet("İ" * 1000 + "needle" + "b" * 1000, ["needle"])
        self.assertIn("needle", expanded)
        self.assertLessEqual(len(expanded), 160)
        phrase = "long phrase " * 10
        window = vl.snippet("a" * 1000 + phrase + "b" * 1000, [phrase])
        self.assertIn(phrase, window)
        self.assertLessEqual(len(window), 160)

    def test_query_phrases(self):
        self.assertEqual(vl.query_terms('DRAGON "deep lore"'), ["dragon", "deep lore"])
        self.assertEqual(vl.query_terms('DRAGON "deep lore"', True), ["DRAGON", "deep lore"])


class ResolutionTests(unittest.TestCase):
    def test_nested_note_with_md_suffix(self):
        self.assertEqual(vl.resolve_note("Solo.MD", ["sub/Solo.md"]), "sub/Solo.md")

    def test_dotted_note_fallback_and_full_name_priority(self):
        for markdown in (False, True):
            with self.subTest(markdown=markdown):
                index = vl.link_index(["sub/Note.v2.md", "sub/Start.md"])
                self.assertEqual(vl.resolve_link("Note.v2", "sub/Start.md", index, markdown),
                                 "sub/Note.v2.md")
                index = vl.link_index(["sub/Note.v2.md", "assets/Note.v2"])
                self.assertEqual(vl.resolve_link("Note.v2", "sub/Start.md", index, markdown),
                                 "assets/Note.v2")
                self.assertIsNone(vl.resolve_link("Missing.v2", "Start.md", index, markdown))

    def test_exact_path_precedes_duplicate_basename(self):
        notes = ["Alpha.md", "Projects/Alpha.md", "a/Twin.md", "b/Twin.md"]
        self.assertEqual(vl.resolve_note("Alpha", notes), "Alpha.md")
        self.assertEqual(vl.resolve_note("projects\\ALPHA", notes), "Projects/Alpha.md")
        with self.assertRaisesRegex(vl.VaultError, '"Twin" matches 2 notes'):
            vl.resolve_note("Twin", notes)
        with self.assertRaisesRegex(vl.VaultError, "note not found"):
            vl.resolve_note("Missing", notes)

    def test_link_ties_folder_length_then_codepoint(self):
        index = vl.link_index(["Note.md", "a/Note.md", "z/Note.md", "A/Note.md", "src/Note.md"])
        self.assertEqual(vl.resolve_link("Note", "src/Start.md", index), "src/Note.md")
        self.assertEqual(vl.resolve_link("Note", "else/Start.md", index), "Note.md")
        index = vl.link_index(["aa/Note.md", "Z/Note.md", "a/Note.md"])
        self.assertEqual(vl.resolve_link("Note", "else/Start.md", index), "Z/Note.md")

    def test_markdown_relative_root_and_fallback(self):
        index = vl.link_index(["Note.md", "src/Note.md", "deep/Target.md", "assets/pic.png"])
        self.assertEqual(vl.resolve_link("Note.md", "src/Start.md", index, True), "src/Note.md")
        self.assertEqual(vl.resolve_link("../Note.md", "src/Start.md", index, True), "Note.md")
        self.assertEqual(vl.resolve_link("Note.md", "src/sub/Start.md", index, True), "Note.md")
        self.assertEqual(vl.resolve_link("Target", "src/Start.md", index, True), "deep/Target.md")
        self.assertEqual(vl.resolve_link("pic.png", "src/Start.md", index), "assets/pic.png")
        self.assertIsNone(vl.resolve_link("../../Note.md", "src/Start.md", index, True))
        self.assertIsNone(vl.resolve_link("excluded.md", "src/Start.md", index))


class BudgetTests(unittest.TestCase):
    def test_list_footer_whole_lines_and_exact_omission_count(self):
        lines = ["line {} ".format(i) + "x" * 45 for i in range(20)]
        output = vl.limited_lines(lines, 200)
        self.assertLessEqual(len(output), 200)
        kept = output.splitlines()[:-1]
        self.assertEqual(kept, lines[:len(kept)])
        self.assertEqual(output.splitlines()[-1],
                         "… {} more lines (raise --max-chars)".format(20 - len(kept)))
        self.assertEqual(vl.limited_lines(["x" * 1000], 200),
                         "… 1 more lines (raise --max-chars)\n")
        self.assertEqual(vl.limited_lines(["a", "b"], 200), "a\nb\n")

    def test_read_footers_and_offsets_reconstruct_content(self):
        text = "a\nbcdef\n" * 250
        offset = 0
        parts = []
        while offset < len(text):
            output, truncated, next_offset = vl.budget_content(text, offset, 200)
            self.assertLessEqual(len(output), 200)
            self.assertTrue(output.endswith("\n"))
            if not truncated:
                parts.append(output)
                break
            size = next_offset - offset
            parts.append(output[:size])
            self.assertEqual(output[:size], text[offset:next_offset])
            self.assertIn("… truncated at char {} of {}; next: --offset {}".format(
                next_offset, len(text), next_offset), output)
            self.assertGreater(next_offset, offset)
            offset = next_offset
        self.assertEqual("".join(parts), text)

    def test_json_content_budget_and_final_newline(self):
        chunk, truncated, next_offset = vl.budget_content("x" * 300, 20, 200, True)
        self.assertEqual((len(chunk), truncated, next_offset), (200, True, 220))
        self.assertEqual(vl.budget_content("one\n\n", 0, 200), ("one\n\n", False, None))
        self.assertEqual(vl.budget_content("one", 0, 200), ("one\n", False, None))
        self.assertEqual(vl.budget_content("one", 3, 200), ("", False, None))
        with self.assertRaisesRegex(vl.VaultError, "offset 99 is past the end \\(3 chars\\)") as error:
            vl.budget_content("one", 99, 200)
        self.assertEqual(error.exception.code, 2)


class SinceTests(unittest.TestCase):
    def test_relative_units_and_local_date(self):
        now = datetime(2026, 12, 9, 12, 30)
        for value, delta in (("2d", timedelta(days=2)), ("3h", timedelta(hours=3)),
                             ("15m", timedelta(minutes=15)), ("0m", timedelta())):
            self.assertEqual(vl.parse_since(value, now), (now - delta).timestamp())
        self.assertEqual(vl.parse_since("2026-12-01", now), datetime(2026, 12, 1).timestamp())

    def test_invalid_since(self):
        for value in ("soon", "-1d", "1.5h", "1w", "2026-02-30", "2026-1-01", "999999999999999d"):
            with self.subTest(value=value), self.assertRaises(vl.VaultError) as error:
                vl.parse_since(value)
            self.assertEqual(error.exception.code, 2)


class CommandTests(VaultCase):
    def test_unreadable_notes_are_skipped_in_every_reader(self):
        self.write("bad.md", "needle [[Missing]] #bad")
        self.write("good.md", "needle #good\n# Heading\n")
        real_read = vl.read_text

        def read(path):
            if Path(path).name == "bad.md":
                raise PermissionError("permission denied")
            return real_read(path)

        commands = [("search", "needle"), ("changed",), ("tags",),
                    ("backlinks", "good"), ("unresolved",), ("orphans",)]
        targets = [("read", "bad"), ("outline", "bad"), ("section", "bad", "Heading"), ("links", "bad")]
        with patch.object(vl, "read_text", side_effect=read):
            for command in commands:
                with self.subTest(command=command):
                    code, output, errors = self.invoke(*command)
                    self.assertEqual(code, 0)
                    self.assertEqual(errors, "vault-lens: skipped bad.md: permission denied\n")
                    self.assertNotIn("bad.md", output)
                    self.assertNotIn("Missing", output)
            # The note named on the command line is an error, not a silent empty answer.
            for command in targets:
                with self.subTest(command=command):
                    code, output, errors = self.invoke(*command)
                    self.assertEqual((code, output), (2, ""))
                    self.assertEqual(errors, "vault-lens: cannot read bad.md: permission denied\n")

    def test_stat_error_and_warning_limit(self):
        for i in range(23):
            self.write("bad{:02}.md".format(i))
        real_stat = vl.os.stat

        def stat(path, *args, **kwargs):
            if Path(path).name.startswith("bad"):
                raise PermissionError("stat denied")
            return real_stat(path, *args, **kwargs)

        with patch.object(vl.os, "stat", side_effect=stat):
            code, output, errors = self.invoke("changed")
        self.assertEqual((code, output), (0, "(none)\n"))
        self.assertEqual(len(errors.rstrip("\n").split("\n")), 21)
        self.assertTrue(errors.endswith("vault-lens: skipped 3 more\n"))

    def test_search_counts_only_lf_lines(self):
        self.write("a.md", "page\fmore\u2028text\nneedle\n")
        code, output, errors = self.invoke("search", "needle", "--context")
        self.assertEqual((code, errors), (0, ""))
        self.assertIn("  2: needle\n", output)

    def test_closed_stdout_exits_quietly(self):
        for size in (1, 100000):
            with self.subTest(size=size):
                self.write("a.md", "x" * size)
                process = subprocess.Popen(
                    [sys.executable, "-I", str(ROOT / "vault_lens.py"),
                     "--vault", str(self.root), "read", "a", "--max-chars", "200000"],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                process.stdout.close()
                process.stdout = None
                _, errors = process.communicate(timeout=10)
                self.assertEqual((process.returncode, errors), (0, b""))

    def test_empty_lists_and_offsets(self):
        self.write("a.md", "# Title\n")
        for command in (("files", "--path", "missing"), ("links", "a"), ("backlinks", "a"),
                        ("unresolved",), ("tags",), ("changed", "--since", "0m")):
            with self.subTest(command=command):
                self.assertEqual(self.invoke(*command)[:2], (0, "(none)\n"))
                self.assertEqual(self.invoke("--json", *command)[:2], (0, "[]\n"))
        for command in (("read", "a"), ("section", "a", "Title")):
            with self.subTest(command=command):
                self.assertEqual(self.invoke(*command, "--offset", "8")[:2], (0, ""))
                code, _, errors = self.invoke(*command, "--offset", "9")
                self.assertEqual(code, 2)
                self.assertEqual(errors, "vault-lens: offset 9 is past the end (8 chars)\n")

    def test_no_vault_discovery_and_explicit_precedence(self):
        # Mock the directory tree: this checkout itself lives inside a real vault.
        current = unittest.mock.MagicMock()
        current.resolve.return_value = current
        current.parents = []
        (current / ".obsidian").is_dir.return_value = False
        with patch.dict(os.environ, {}, clear=True), patch.object(vl.Path, "cwd", return_value=current), \
             patch.object(vl.Path, "is_dir", return_value=False):
            with self.assertRaisesRegex(vl.VaultError, "no vault found") as error:
                vl.find_vault()
        self.assertEqual(error.exception.code, 2)
        with patch.dict(os.environ, {"VAULT_LENS_VAULT": str(self.root / "absent")}):
            self.assertEqual(vl.find_vault(str(self.root)), self.root)

    def test_globals_before_after_and_mixed(self):
        self.write("Alpha.md", "hello")
        result = self.cli("--json", "files", "--max-chars", "200")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), ["Alpha.md"])
        result = self.cli("files", "--json", prefix=("--max-chars", "200"))
        self.assertEqual(json.loads(result.stdout), ["Alpha.md"])

    def test_normalization_and_raw_utf8_lf_output(self):
        self.write("Café.md", "\ufeff# Café\r\ntext\rfinal\ufffd")
        result = subprocess.run([sys.executable, "-I", str(ROOT / "vault_lens.py"),
                                 "--vault", str(self.root), "read", "Café.md"], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "# Café\ntext\nfinal\ufffd\n".encode("utf-8"))

    def test_link_dedup_but_backlinks_count_occurrences(self):
        self.write("Target.md", "[[Target]]")
        self.write("Source.md", "[[Target]] [[Target#part]] [again](Target.md) [[Gone]] [[Gone]]")
        self.assertEqual(self.cli("links", "Source").stdout,
                         "Target\tTarget.md\nTarget.md\tTarget.md\nGone\tUNRESOLVED\n")
        self.assertEqual(self.cli("backlinks", "Target", "--counts").stdout, "Source.md\t3\n")
        unresolved = json.loads(self.cli("--json", "unresolved").stdout)
        self.assertEqual(unresolved, [dict(target="Gone", count=2, source="Source.md")])
        self.assertEqual(self.cli("orphans").stdout, "Source.md\n")

    def test_json_lists_ignore_budget_but_obey_limit(self):
        for index in range(20):
            self.write("note{:02}.md".format(index), "needle\n")
        result = self.cli("--json", "--max-chars", "200", "search", "needle", "--limit", "3", "--context")
        data = json.loads(result.stdout)
        self.assertEqual(data["total"], 20)
        self.assertEqual(len(data["results"]), 3)
        self.assertGreater(len(result.stdout), 200)

    def test_invalid_arguments_exit_two(self):
        for args in (("read", "a", "--offset", "-1"), ("--max-chars", "199", "files"),
                     ("changed", "--since", "no"), ("search", "a", "--limit", "-2")):
            with self.subTest(args=args):
                result = self.cli(*args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("vault-lens:", result.stderr)


if __name__ == "__main__":
    unittest.main()
