"""vault-lens conformance suite (written by Claude (Anthropic) from docs/SPEC.md).

Builds a fixture vault in a temporary folder, runs vault_lens.py against it and
checks every case. Run: python -I conformance/run.py [path/to/vault_lens.py]
Exit code 0 when every case passes.
"""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "..", "vault_lens.py"))

INDEX = """---
tags: [hub, Meta]
---
# Index

Start at [[Alpha]] and [[Projects/Beta|the beta]].
See [[Missing Note]] and [[Alpha#Usage]].
![[pic.png]]
[md link](Projects/Beta.md) and [web](https://example.com) and [frag](#Index)
`[[InlineCode]]` #hub
```
[[NotALink]] #nottag
```
## Areas
### Sub
Text #area/sub
## Rules
"""

ALPHA = """# Alpha

Dragon lore lives here. dragon dragon.

## Usage
Use it well.
### Detail
Deep detail.
## Notes
Final #lore #lore/deep #2026
"""

BIG_LINE = "a" * 3000 + " needle " + "b" * 3000
FILES = {
    "index.md": INDEX,
    "Alpha.md": ALPHA,
    "Projects/Alpha.md": "# Project Alpha\nNo dragons here? dragons once.\n",
    "Projects/Beta.md": "# Beta\nLinks to [[Alpha]] and [[Lonely Gone]].\n",
    "Projects/Dragon.md": "Only one dragon.\n",
    "Big.md": "# Big\n" + BIG_LINE + "\n",
    "Lonely.md": "# Lonely\nnobody links here\n",
    "Café.md": "naïve café text #Unicode\n",
    "crlf.md": "﻿# CRLF\r\nline two dragon\r\n",
    "Notes/Recent.md": "# Recent\nfresh\n",
    "Notes/Twin.md": "one twin\n",
    "Projects/Twin.md": "other twin\n",
    # excluded
    "Archive/Old.md": "dragon dragon dragon dragon\n",
    "private/secret1/x.md": "dragon\n",
    "repos/code/readme.md": "dragon dragon dragon dragon dragon\n",
    "deep/repos/y.md": "dragon\n",
    "node_modules/pkg/readme.md": "dragon\n",
    "debug.log": "dragon\n",
    # attachments
    "keep.log": "kept\n",
    ".obsidian/app.json": json.dumps({"userIgnoreFilters": ["Archive/", "/secret\\d/"]}),
    ".vault-lens": "# scope\nrepos/\n*.log\n!keep.log\n",
}
BINARY = {"attachments/pic.png": b"\x89PNG\r\n\x1a\n\x00\x00"}
NOTES = ["Alpha.md", "Big.md", "Café.md", "Lonely.md", "Notes/Recent.md", "Notes/Twin.md", "Projects/Alpha.md",
         "Projects/Beta.md", "Projects/Dragon.md", "Projects/Twin.md", "crlf.md", "index.md"]


def build(root):
    old = time.time() - 10 * 86400
    for rel, text in FILES.items():
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
    for rel, data in BINARY.items():
        p = os.path.join(root, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(data)
    for dirpath, _, names in os.walk(root):
        for n in names:
            os.utime(os.path.join(dirpath, n), (old, old))
    now = time.time()
    os.utime(os.path.join(root, "Notes", "Recent.md"), (now, now))


def snapshot(root):
    out = {}
    for dirpath, _, names in os.walk(root):
        for n in names:
            p = os.path.join(dirpath, n)
            with open(p, "rb") as f:
                out[os.path.relpath(p, root)] = (hashlib.sha256(f.read()).hexdigest(), os.stat(p).st_mtime)
    return out


def run(vault, args, env_extra=None, cwd=None, use_vault=True):
    env = dict(os.environ)
    env.pop("VAULT_LENS_VAULT", None)
    env.update(env_extra or {})
    cmd = [sys.executable, "-I", TOOL] + (["--vault", vault] if use_vault else []) + args
    p = subprocess.run(cmd, capture_output=True, cwd=cwd or vault, env=env)
    return p.returncode, p.stdout.decode("utf-8"), p.stderr.decode("utf-8")


def section_chars(text, start_line, level):
    lines = text.split("\n")
    end = len(lines)
    for i in range(start_line, len(lines)):
        s = lines[i]
        if s.startswith("#"):
            hashes = len(s) - len(s.lstrip("#"))
            if s[hashes:hashes + 1] == " " and hashes <= level:
                end = i
                break
    return len("\n".join(lines[start_line - 1:end]) + ("\n" if end < len(lines) else ""))


def main():
    failures = []
    count = 0

    def check(name, cond, detail=""):
        nonlocal count
        count += 1
        if not cond:
            failures.append(f"{name}: {detail}")

    with tempfile.TemporaryDirectory() as tmp:
        vault = os.path.join(tmp, "vault")
        os.makedirs(vault)
        build(vault)
        before = snapshot(vault)

        def case(name, args, code=0, out=None, contains=(), absent=(), err=(), max_chars=4000, **kw):
            rc, so, se = run(vault, args, **kw)
            check(name + " exit", rc == code, f"exit {rc}, stderr {se[:300]!r}")
            check(name + " budget", len(so) <= max_chars, f"{len(so)} chars > {max_chars}")
            check(name + " lf", "\r" not in so, "CR in output")
            if so:
                check(name + " one newline", so.endswith("\n") and not so.endswith("\n\n"), repr(so[-20:]))
            if out is not None:
                check(name + " exact", so.rstrip("\n") == out.rstrip("\n"), f"got {so!r}")
            for c in contains:
                check(name + f" has {c!r}", c in so, f"got {so[:600]!r}")
            for a in absent:
                check(name + f" lacks {a!r}", a not in so, f"got {so[:600]!r}")
            for e in err:
                check(name + f" stderr {e!r}", e in se, f"stderr {se[:400]!r}")
            return so

        # --- scope and stats (L5)
        case("files", ["files"], out="\n".join(NOTES))
        case("files all", ["files", "--all"], out="\n".join(sorted(NOTES + ["attachments/pic.png", "keep.log"])))
        case("files path", ["files", "--path", "Projects"], out="Projects/Alpha.md\nProjects/Beta.md\nProjects/Dragon.md\nProjects/Twin.md")
        so = case("stats", ["stats"], contains=["notes\t12", "attachments\t2", "scope\t.vault-lens", "obsidian_filters\t2", "excluded_items\t"])
        rc, so, _ = run(vault, ["--json", "stats"])
        try:
            st = json.loads(so)
            check("stats json", st["notes"] == 12 and st["attachments"] == 2 and st["scope"] == ".vault-lens", so)
        except Exception as e:  # noqa: BLE001
            check("stats json parse", False, f"{e}: {so[:200]!r}")

        # --- search (L4, L6)
        case("search rank", ["search", "dragon"],
             out="Projects/Dragon.md\t11\nAlpha.md\t3\nProjects/Alpha.md\t2\ncrlf.md\t1")
        case("search excluded never", ["search", "dragon", "--limit", "50"],
             absent=["Archive", "secret1", "repos", "node_modules", "debug.log"])
        case("search limit", ["search", "dragon", "--limit", "2"],
             out="Projects/Dragon.md\t11\nAlpha.md\t3\n… 2 more notes (raise --limit)")
        case("search and", ["search", "dragon lore"], out="Alpha.md\t6")
        case("search phrase", ["search", '"lore lives"'], out="Alpha.md\t1")
        case("search path", ["search", "dragon", "--path", "Projects"], out="Projects/Dragon.md\t11\nProjects/Alpha.md\t2")
        case("search case", ["search", "Dragon", "--case"], out="Projects/Dragon.md\t10\nAlpha.md\t1")
        case("search none", ["search", "zzzz"], out="No matches.")
        case("search total", ["search", "dragon", "--total"], out="4")
        case("search unicode", ["search", "naïve"], out="Café.md\t1")
        so = case("search context", ["search", "needle", "--context"])
        lines = so.rstrip("\n").split("\n")
        check("context head", lines[0] == "Big.md\t1", repr(lines[:2]))
        snip = lines[1] if len(lines) > 1 else ""
        body = snip.split(": ", 1)[1] if ": " in snip else ""
        check("context line no", snip.startswith("  2: "), repr(snip[:20]))
        check("context snippet", "needle" in body and len(body) <= 160 and body.startswith("…") and body.endswith("…"),
              f"{len(body)} chars {body[:40]!r}...{body[-40:]!r}")
        so = case("search context max3", ["search", "dragon", "--context", "--path", "Alpha.md"])
        rc, so, _ = run(vault, ["--json", "search", "dragon"])
        try:
            js = json.loads(so)
            check("search json", js["total"] == 4 and js["results"][0]["path"] == "Projects/Dragon.md"
                  and js["results"][0]["score"] == 11 and js["results"][0]["snippets"] == [], so[:200])
        except Exception as e:  # noqa: BLE001
            check("search json parse", False, f"{e}: {so[:200]!r}")

        # --- read and names (L3, L4)
        case("read path ci", ["read", "projects/beta"], out=FILES["Projects/Beta.md"])
        case("read crlf bom", ["read", "crlf"], out="# CRLF\nline two dragon\n")
        case("read root path wins", ["read", "Alpha"], out=ALPHA)
        case("read ambiguous", ["read", "Twin"], code=1, err=['matches 2 notes', "Notes/Twin.md", "Projects/Twin.md"])
        case("read missing", ["read", "Nope"], code=1, err=["note not found: Nope"])
        so = case("read budget", ["--max-chars", "500", "read", "Big.md"], max_chars=500,
                  contains=["… truncated at char ", "next: --offset "])
        try:
            c = int(so.rsplit("truncated at char ", 1)[1].split(" ", 1)[0])
            body = so.rsplit("\n… truncated", 1)[0]
            full = FILES["Big.md"]
            check("read budget prefix", full.startswith(body) and len(body) == c, f"c={c} len={len(body)}")
            so2 = case("read offset", ["--max-chars", "500", "read", "Big.md", "--offset", str(c)], max_chars=500)
            body2 = so2.rsplit("\n… truncated", 1)[0]
            check("read offset continues", full[c:].startswith(body2) and len(body2) > 0, repr(body2[:40]))
        except Exception as e:  # noqa: BLE001
            check("read budget parse", False, f"{e}: {so[-200:]!r}")
        rc, so, _ = run(vault, ["--json", "--max-chars", "500", "read", "Big.md"])
        try:
            js = json.loads(so)
            check("read json", js["path"] == "Big.md" and js["truncated"] is True and js["next_offset"] == len(js["content"])
                  and js["chars"] == len(FILES["Big.md"]), so[:200])
        except Exception as e:  # noqa: BLE001
            check("read json parse", False, f"{e}: {so[:200]!r}")

        # --- outline and section (L3)
        exp = []
        for ln, lvl, txt in [(1, 1, "Alpha"), (5, 2, "Usage"), (7, 3, "Detail"), (9, 2, "Notes")]:
            exp.append(f"{'#' * lvl} {txt}\t{ln}\t{section_chars(ALPHA, ln, lvl)}")
        case("outline", ["outline", "Alpha.md"], out="\n".join(exp))
        case("outline code ignored", ["outline", "index"], out=None,
             contains=["# Index\t4\t", "## Areas\t14\t", "### Sub\t15\t", "## Rules\t17\t"], absent=["NotALink"])
        case("section", ["section", "Alpha.md", "usage"], out="## Usage\nUse it well.\n### Detail\nDeep detail.\n")
        case("section path", ["section", "Alpha.md", "Usage > Detail"], out="### Detail\nDeep detail.\n")
        case("section missing", ["section", "Alpha.md", "Nope"], code=1,
             err=["heading not found: Nope", "Headings: Alpha; Usage; Detail; Notes"])

        # --- links (L5 scope, resolution)
        case("links", ["links", "index"], out="Alpha\tAlpha.md\nProjects/Beta\tProjects/Beta.md\nMissing Note\tUNRESOLVED\n"
             "pic.png\tattachments/pic.png\nProjects/Beta.md\tProjects/Beta.md")
        case("links same folder", ["links", "Projects/Beta"], out="Alpha\tProjects/Alpha.md\nLonely Gone\tUNRESOLVED")
        case("backlinks", ["backlinks", "Alpha.md"], out="index.md")
        case("backlinks counts", ["backlinks", "Alpha.md", "--counts"], out="index.md\t2")
        case("backlinks project alpha", ["backlinks", "Projects/Alpha.md"], out="Projects/Beta.md")
        case("unresolved", ["unresolved"], out="Lonely Gone\tProjects/Beta.md\nMissing Note\tindex.md")
        case("unresolved counts", ["unresolved", "--counts"], out="Lonely Gone\t1\tProjects/Beta.md\nMissing Note\t1\tindex.md")
        case("orphans", ["orphans"], out="Big.md\nCafé.md\nLonely.md\nNotes/Recent.md\nNotes/Twin.md\nProjects/Dragon.md\nProjects/Twin.md\ncrlf.md\nindex.md")
        case("tags", ["tags"], out="#area/sub\t1\n#hub\t1\n#lore\t1\n#lore/deep\t1\n#meta\t1\n#unicode\t1")

        # --- changed (L6)
        so = case("changed", ["changed", "--since", "2d"])
        lines = so.rstrip("\n").split("\n")
        check("changed one", len(lines) == 1 and lines[0].split("\t")[1:] == ["Notes/Recent.md", str(len(FILES["Notes/Recent.md"]))],
              repr(lines))
        case("changed limit", ["changed", "--since", "30d", "--limit", "3"], contains=["… 9 more notes (raise --limit)"])
        case("changed bad", ["changed", "--since", "soon"], code=2)

        # --- budget on lists (L4)
        so = case("list budget", ["--max-chars", "200", "search", "e", "--context", "--limit", "50"], max_chars=200, contains=["more lines (raise --max-chars)"])
        case("budget minimum", ["--max-chars", "50", "files"], code=2)

        # --- vault discovery (L1, L2)
        sub = os.path.join(vault, "Projects")
        rc, so, _ = run(vault, ["files", "--path", "Projects"], cwd=sub, use_vault=False)
        check("discover from subfolder", rc == 0 and "Projects/Beta.md" in so, f"{rc} {so[:200]!r}")
        rc, so, _ = run(vault, ["stats"], env_extra={"VAULT_LENS_VAULT": vault}, cwd=tmp, use_vault=False)
        check("discover env", rc == 0 and "notes\t12" in so, f"{rc} {so[:200]!r}")
        rc, so, se = run(vault, ["stats"], cwd=tmp, use_vault=False)
        check("no vault", rc == 2 and "no vault found" in se, f"{rc} {se[:200]!r}")

        # --- read-only
        after = snapshot(vault)
        check("read-only", before == after, "vault files changed or were added")

        # --- second vault: review findings (Claude, 2026-12-09)
        v2 = os.path.join(tmp, "v2")
        files2 = {
            ".obsidian/app.json": "{}",
            ".vault-lens": "/top/\n",
            "bt.md": "Press the ` key.\n\n# Setup\n\nSee #todo and [[Other]]\n\n## Usage\n\nThe end `\n",
            "Other.md": "x\n",
            "sub/Solo.md": "# Solo\nhello\n",
            "table.md": "| a | b |\n|---|---|\n| x | [[Solo\\|alias]] |\n[t](sub/Solo.md \"Title\") [[Note.v2]]\n",
            "Note.v2.md": "dotted\n",
            "ff.md": "page1\x0cpage2\nline2 x more\n# Head\ntarget here\n",
            "fm.md": "---\ntags:\n  - one  # comment\nrelated: \"[[Ghost]]\"\n---\nbody #-- #ok/ #real\n",
            "top/x.md": "hidden\n",
            "deep/top/y.md": "visible\n",
        }
        for rel, text in files2.items():
            p = os.path.join(v2, *rel.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8", newline="") as f:
                f.write(text)
        outside = os.path.join(tmp, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "secret.md"), "w", encoding="utf-8") as f:
            f.write("outside secret\n")
        linked = False
        for name, target in (("loop", v2), ("ext", outside)):
            link = os.path.join(v2, "sub", name)
            try:
                if os.name == "nt":
                    r = subprocess.run(["cmd", "/c", "mklink", "/J", link, target], capture_output=True)
                    linked = linked or r.returncode == 0
                else:
                    os.symlink(target, link, target_is_directory=True)
                    linked = True
            except OSError:
                pass

        def case2(name, args, code=0, out=None, contains=(), absent=(), err=()):
            rc, so, se = run(v2, args)
            check(name + " exit", rc == code, f"exit {rc}, stderr {se[:300]!r}")
            if out is not None:
                check(name + " exact", so.rstrip("\n") == out.rstrip("\n"), f"got {so!r}")
            for c in contains:
                check(name + f" has {c!r}", c in so, f"got {so[:600]!r}")
            for a in absent:
                check(name + f" lacks {a!r}", a not in so, f"got {so[:600]!r}")
            for e in err:
                check(name + f" stderr {e!r}", e in se, f"stderr {se[:400]!r}")
            return so

        case2("stray backtick outline", ["outline", "bt"], contains=["# Setup\t3\t", "## Usage\t7\t"])
        case2("stray backtick links", ["links", "bt"], out="Other\tOther.md")
        case2("stray backtick tags", ["tags"], contains=["#todo\t1"])
        case2("name with .md nested", ["read", "Solo.md"], out="# Solo\nhello\n")
        case2("escaped pipe, title, dotted", ["links", "table"],
              out="Solo\tsub/Solo.md\nsub/Solo.md\tsub/Solo.md\nNote.v2\tNote.v2.md")
        case2("formfeed line numbers", ["search", "target", "--context"], contains=["  4: target here"])
        case2("formfeed outline", ["outline", "ff"], contains=["# Head\t3\t"])
        case2("yaml comment and odd tags", ["tags"], contains=["#one\t1", "#ok\t1", "#real\t1"], absent=["#comment", "#--", "#ok/\t"])
        case2("frontmatter links ignored", ["unresolved"], absent=["Ghost"])
        case2("offset at end", ["read", "Other", "--offset", "2"], out="")
        case2("offset past end", ["read", "Other", "--offset", "3"], code=2, err=["offset 3 is past the end (2 chars)"])
        case2("empty list", ["files", "--path", "nowhere"], out="(none)")
        case2("anchored scope", ["files"], contains=["deep/top/y.md"], absent=["\ntop/x.md", "outside"])
        if linked:
            so = case2("links not followed", ["files"], absent=["loop/", "ext/", "secret"])
            case2("no outside read", ["read", "secret"], code=1)
        else:
            print("NOTE: could not create a junction/symlink; link-following cases skipped")

    for f in failures:
        print("FAIL", f)
    print(f"{count - len(failures)}/{count} checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
