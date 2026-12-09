"""Token benchmark: find one fact in a vault with and without vault-lens.

Each task is a random line from a random heading section of a random note.
The query is the line's three longest words. Both ways must return the line.

  without: grep for the words (file list), then read the whole note that holds
           the line (generous: assumes the agent picks the right note first).
  with:    vault-lens search --context, outline of the note, then that section.

Tokens are estimated as characters / 4. Run: python -I bench/token_bench.py VAULT [N] [SEED]
"""
import json
import random
import re
import statistics
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
TOOL = [sys.executable, "-I", str(HERE / "vault_lens.py")]
READ_LINE_CAP = 2000  # a whole-file read in an agent (Claude Code Read default)


def run(vault, *args):
    out = subprocess.run(TOOL + list(args) + ["--vault", str(vault)],
                         capture_output=True, text=True, encoding="utf-8")
    return out.stdout


def tokens(text):
    return len(text) / 4


def words(line):
    found = re.findall(r"[A-Za-z][A-Za-z0-9]{4,}", line)
    return sorted(set(found), key=lambda w: (-len(w), w))[:3]


def sections(text, outline):
    """(path, own lines) per heading: up to the next heading of any level, so each
    line belongs to its innermost heading, the one an agent picks from the outline."""
    lines = text.split("\n")
    result, stack = [], []
    for i, h in enumerate(outline):
        stack = [s for s in stack if s["level"] < h["level"]] + [h]
        end = outline[i + 1]["line"] - 1 if i + 1 < len(outline) else len(lines)
        result.append((" > ".join(s["text"] for s in stack), lines[h["line"]:end]))
    return result


def main():
    vault = Path(sys.argv[1]).resolve()
    count = int(sys.argv[2]) if len(sys.argv) > 2 else 40
    rng = random.Random(int(sys.argv[3]) if len(sys.argv) > 3 else 7)
    notes = json.loads(run(vault, "files", "--json", "--max-chars", "10000000"))
    texts = {p: (vault / p).read_text(encoding="utf-8", errors="replace") for p in notes}
    lower = {p: t.lower() for p, t in texts.items()}
    rng.shuffle(notes)
    rows = []
    for note in notes:
        if len(rows) == count:
            break
        text = texts[note]
        outline = json.loads(run(vault, "outline", note, "--json", "--max-chars", "1000000"))
        candidates = [(path, line.strip()) for path, body in sections(text, outline)
                      for line in body if len(line.strip()) >= 40 and len(words(line)) == 3
                      and not line.strip().startswith(("|", "```", "#"))]
        if not candidates:
            continue
        heading, answer = rng.choice(candidates)
        query = " ".join(words(answer))

        # Without vault-lens: grep file list + whole note.
        hits = sorted(p for p in notes if all(w.lower() in lower[p] for w in query.split()))
        listing = "\n".join(hits)
        whole = "\n".join(text.split("\n")[:READ_LINE_CAP])
        without = tokens(listing) + tokens(whole)

        # With vault-lens. Both sides get the same oracle for picking the note out
        # of a list; vault-lens pays for paging further down its ranked list.
        search = run(vault, "search", query, "--context", "--limit", "5")
        if note not in search:
            search += run(vault, "search", query, "--limit", "200")
        found = note in search
        outline_text = run(vault, "outline", note) if found else ""
        section, offset = "", 0
        while found:  # page with --offset until the line shows, like an agent would
            page = run(vault, "section", note, heading, "--offset", str(offset), "--json")
            data = json.loads(page)
            section += data["content"]
            if answer[:60] in section or data["next_offset"] is None:
                break
            offset = data["next_offset"]
        ok = found and answer[:60] in section
        with_lens = tokens(search) + tokens(outline_text) + tokens(section)
        # Stop rule: when a search snippet already shows the line, the agent stops there.
        head = run(vault, "search", query, "--context", "--limit", "5")
        shown = answer[:50] in head or answer[-50:] in head
        with_rule = tokens(head) if shown else with_lens
        rows.append(dict(note=note, chars=len(text), query=query, ok=ok, shown=shown,
                         without=round(without), with_lens=round(with_lens),
                         with_rule=round(with_rule)))
        print("{:>6} {:>6} {:>4} {}".format(round(without), round(with_lens),
                                            "ok" if ok else "MISS", note[:70]), flush=True)

    good = [r for r in rows if r["ok"]]
    print("\ntasks {}  found by vault-lens {}".format(len(rows), len(good)))
    if good:
        w = [r["without"] for r in good]
        v = [r["with_lens"] for r in good]
        saved = [1 - b / a for a, b in zip(w, v) if a]
        print("average tokens without {:.0f}, with {:.0f}".format(statistics.mean(w), statistics.mean(v)))
        print("median  tokens without {:.0f}, with {:.0f}".format(statistics.median(w), statistics.median(v)))
        print("total saved {:.0%}; per task: median {:.0%}, notes where vault-lens cost more: {}".format(
            1 - sum(v) / sum(w), statistics.median(saved), sum(1 for a, b in zip(w, v) if b > a)))
        r = [x["with_rule"] for x in good]
        print("stopping at the snippet when it shows the line ({} of {} tasks):".format(
            sum(x["shown"] for x in good), len(good)))
        print("  average {:.0f}, total saved {:.0%}, median per task {:.0%}, cost more: {}".format(
            statistics.mean(r), 1 - sum(r) / sum(w), statistics.median([1 - b / a for a, b in zip(w, r)]),
            sum(1 for a, b in zip(w, r) if b > a)))
        for lo, hi, name in [(0, 4000, "under 4K chars"), (4000, 15000, "4K-15K chars"), (15000, 10**12, "over 15K chars")]:
            b = [x for x in good if lo <= x["chars"] < hi]
            if b:
                bw, bv = sum(x["without"] for x in b), sum(x["with_rule"] for x in b)
                print("  {:15} {:3} tasks: without {:6.0f}, with {:6.0f}, saved {:.0%}".format(
                    name, len(b), bw / len(b), bv / len(b), 1 - bv / bw))
    out = HERE / "bench" / "results.json"
    out.write_text(json.dumps(rows, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
