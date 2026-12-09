"""Read-only, budgeted queries over an Obsidian vault. Standard library only."""

import argparse
import errno
from collections import Counter, defaultdict
from datetime import datetime, timedelta
import fnmatch
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import sys
from urllib.parse import unquote


EXCLUDED_DIRS = {
    ".git", ".obsidian", ".trash", "node_modules", "__pycache__", ".venv",
    "venv", ".tox", ".mypy_cache", ".pytest_cache",
}
LINK_PATTERN = re.compile(
    r"!?\[\[(?P<wiki>[^\]\n]+)\]\]|"
    # Unrolled loop: plain runs, then "(...)" groups. Linear time even on multi-MB
    # base64 image targets (a per-character alternation took 6.6 s on a 17 MB note).
    r"!?\[[^\]\n]*\]\((?P<markdown>\s*<[^>\n]*>\s*|[^()\n]*(?:\([^()\n]*\)[^()\n]*)*)\)"
)


class VaultError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "vault-lens: " + message + "\n")


def read_text(path):
    with open(fs_path(path), encoding="utf-8-sig", errors="replace", newline=None) as stream:
        return stream.read()


def fs_path(path):
    """Use Windows extended paths internally; keep public paths unprefixed."""
    path = os.fspath(path)
    if os.name == "nt" and os.path.isabs(path) and not path.startswith("\\\\?\\"):
        return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path
    return path


class SkipWarnings:
    def __init__(self, root):
        self.root = root
        self.count = 0

    def warn(self, path, error):
        self.count += 1
        if self.count <= 20:
            # Error strings and filenames can themselves contain line separators.
            reason = error_reason(error)
            path = str(path).replace("\r", " ").replace("\n", " ")
            sys.stderr.write("vault-lens: skipped {}: {}\n".format(path, reason))

    def finish(self):
        if self.count > 20:
            sys.stderr.write("vault-lens: skipped {} more\n".format(self.count - 20))


def error_reason(error):
    """Short reason without the internal extended-length path; output paths stay vault-relative."""
    reason = getattr(error, "strerror", None) or str(error)
    return reason.replace("\r", " ").replace("\n", " ")


# Only these reparse points are links. Others (OneDrive online-only files, dedup) are files.
LINK_REPARSE_TAGS = {0xA0000003, 0xA000000C}  # IO_REPARSE_TAG_MOUNT_POINT, IO_REPARSE_TAG_SYMLINK


def is_reparse_link(stat_result):
    if not getattr(stat_result, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    return getattr(stat_result, "st_reparse_tag", 0) in LINK_REPARSE_TAGS


def is_link(path):
    path = fs_path(path)
    if os.path.islink(path) or getattr(os.path, "isjunction", lambda _: False)(path):
        return True
    return os.name == "nt" and not hasattr(os.path, "isjunction") and is_reparse_link(os.lstat(path))


def entry_is_link(entry):
    """Symlink or Windows junction, from cached DirEntry data."""
    if entry.is_symlink() or getattr(entry, "is_junction", lambda: False)():
        return True
    return (os.name == "nt" and not hasattr(entry, "is_junction") and
            is_reparse_link(entry.stat(follow_symlinks=False)))


def read_target(root, path):
    """The note named on the command line: unreadable is an error, not a silent skip."""
    try:
        full = fs_path(root / path)
        if is_link(full):
            raise VaultError("cannot read {}: it is a link".format(path), 2)
        return read_text(full)
    except OSError as error:
        raise VaultError("cannot read {}: {}".format(path, error_reason(error)), 2)


def safe_note(root, path, skips, stat_only=False):
    """The single boundary for note reads and stats; None means skipped."""
    try:
        full = fs_path(root / path)
        if is_link(full):
            return None
        return os.stat(full) if stat_only else read_text(full)
    except OSError as error:
        skips.warn(path, error)
        return None


def find_vault(explicit=None):
    selected = explicit if explicit is not None else os.environ.get("VAULT_LENS_VAULT")
    if selected is not None:
        root = Path(selected).expanduser().resolve()
        if not Path(fs_path(root)).is_dir():
            raise VaultError("vault is not a directory: " + str(selected), 2)
        return root
    root = Path.cwd().resolve()
    for candidate in (root, *root.parents):
        if Path(fs_path(candidate / ".obsidian")).is_dir():
            return candidate
    raise VaultError("no vault found (use --vault or VAULT_LENS_VAULT)", 2)


def optional_text(root, path, skips):
    try:
        full = fs_path(root / path)
        if is_link(full):
            return None
        return read_text(full)
    except FileNotFoundError:
        return None
    except OSError as error:
        skips.warn(path, error)
        return None


def load_scope(root, skips):
    try:
        config_text = (None if is_link(root / ".obsidian") else
                       optional_text(root, ".obsidian/app.json", skips))
        config = json.loads(config_text or "{}")
        filters = config.get("userIgnoreFilters", []) if isinstance(config, dict) else []
        if not isinstance(filters, list):
            filters = []
        filters = [entry for entry in filters if isinstance(entry, str)]
    except (OSError, ValueError):
        filters = []
    ignores = []
    for entry in filters:
        if len(entry) >= 2 and entry.startswith("/") and entry.endswith("/"):
            try:
                ignores.append(("regex", re.compile(entry[1:-1])))
            except re.error:
                pass
        else:
            ignores.append(("folder" if entry.endswith("/") else "prefix", entry.rstrip("/")))
    scope_text = optional_text(root, ".vault-lens", skips)
    rules = []
    if scope_text is not None:
        for line in scope_text.split("\n"):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            include = line.startswith("!")
            pattern = line[1:] if include else line
            if pattern:
                rules.append((include, pattern.lower()))
    return ignores, rules, len(filters), scope_text is not None


def excluded(path, is_dir, ignores, rules):
    name = path.rsplit("/", 1)[-1]
    if name.startswith(".") or (is_dir and name in EXCLUDED_DIRS):
        return True
    for kind, value in ignores:
        if kind == "regex" and value.search(path):
            return True
        if kind == "prefix" and path.startswith(value):
            return True
        if kind == "folder" and (path == value or path.startswith(value + "/")):
            return True
    result = False
    folded = path.lower()
    for include, pattern in rules:
        anchored = pattern.startswith("/")
        if anchored:
            pattern = pattern[1:]
        if pattern.endswith("/"):
            pattern = pattern[:-1]
            matches = is_dir and (fnmatch.fnmatchcase(folded, pattern) or
                                      (not anchored and "/" not in pattern and fnmatch.fnmatchcase(name.lower(), pattern)))
        else:
            matches = (fnmatch.fnmatchcase(folded, pattern) or
                       (not anchored and fnmatch.fnmatchcase(name.lower(), pattern)))
        if matches:
            result = not include
    return result


def scan_vault(root, skips=None):
    if skips is None:
        skips = SkipWarnings(root)
        try:
            return scan_vault(root, skips)
        finally:
            skips.finish()
    ignores, rules, filter_count, has_scope = load_scope(root, skips)
    files = []
    excluded_count = 0
    # scandir walk: DirEntry carries link/junction/dir info from the directory listing,
    # so no per-file stat (os.walk + islink/lstat cost 3 s on a 24k-file vault).
    pending = [(fs_path(root), "")]
    while pending:
        folder, prefix = pending.pop()
        try:
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError as error:
            skips.warn(prefix.rstrip("/") or ".", error)
            continue
        for entry in entries:
            path = prefix + entry.name
            try:
                directory = entry.is_dir(follow_symlinks=False)
                linked = entry_is_link(entry)
            except OSError as error:
                skips.warn(path, error)
                continue
            if excluded(path, directory, ignores, rules) or linked:
                excluded_count += 1
            elif directory:
                pending.append((entry.path, path + "/"))  # Excluded folders never get here.
            else:
                files.append(path)
    files.sort()
    notes = [path for path in files if path.lower().endswith(".md")]
    stats = dict(vault=str(root), notes=len(notes), attachments=len(files) - len(notes),
                 excluded_items=excluded_count, scope=".vault-lens" if has_scope else "none",
                 obsidian_filters=filter_count)
    return files, notes, stats


def resolve_note(note, notes):
    target = note.replace("\\", "/")
    if not target.lower().endswith(".md"):
        target += ".md"
    if target in notes:
        return target
    exact = [path for path in notes if path.lower() == target.lower()]
    if exact:
        return exact[0]
    name = note[:-3] if note.lower().endswith(".md") else note
    matches = [path for path in notes if posixpath.basename(path)[:-3].lower() == name.lower()]
    if len(matches) > 1:
        raise VaultError('"{}" matches {} notes:\n{}'.format(note, len(matches), "\n".join(matches)))
    if matches:
        return matches[0]
    raise VaultError("note not found: " + note)


def lf_lines(text):
    """Split only on LF, retaining terminators without adding a phantom line."""
    parts = text.split("\n")
    return [part + "\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def frontmatter_end(text):
    lines = lf_lines(text)
    if not lines or lines[0].rstrip("\n") != "---":
        return 0
    offset = len(lines[0])
    for line in lines[1:]:
        offset += len(line)
        if line.rstrip("\n") == "---":
            return offset
    return 0


def blank(text):
    return re.sub(r"[^\n]", " ", text)


def body_without_code(text):
    """Mask frontmatter and code, preserving character offsets and line numbers."""
    end = frontmatter_end(text)
    masked = [blank(text[:end])]
    fence = None
    for line in lf_lines(text[end:]):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line.rstrip("\n"))
        if fence:
            masked.append(blank(line))
            if (marker and marker[1][0] == fence[0] and len(marker[1]) >= fence[1]
                    and not marker[2].strip()):
                fence = None
        elif marker:
            fence = (marker[1][0], len(marker[1]))
            masked.append(blank(line))
        else:
            masked.append(line)
    body = "".join(masked)
    runs = list(re.finditer(r"`+|\n[ \t]*\n", body))
    # Precompute the next equal-length run in each paragraph in one reverse pass.
    following = {}
    closings = {}
    for index in range(len(runs) - 1, -1, -1):
        run = runs[index]
        if run[0].startswith("\n"):
            following.clear()
        else:
            length = len(run[0])
            if length in following:
                closings[index] = following[length]
            following[length] = index
    pieces = []
    cursor = 0
    index = 0
    while index < len(runs):
        closing = closings.get(index)
        if closing is None:
            index += 1
            continue
        start, stop = runs[index].start(), runs[closing].end()
        pieces.extend((body[cursor:start], blank(body[start:stop])))
        cursor = stop
        index = closing + 1
    pieces.append(body[cursor:])
    return "".join(pieces)


def headings(text):
    found = []
    offset = 0
    for number, line in enumerate(lf_lines(body_without_code(text)), 1):
        match = re.match(r"^ {0,3}(#{1,6})(?:[ \t]+(.*)|[ \t]*$)", line.rstrip("\n"))
        if match:
            title = re.sub(r"[ \t]+#+[ \t]*$", "", match[2] or "").strip()
            found.append(dict(level=len(match[1]), text=title, line=number, start=offset))
        offset += len(line)
    stack = []
    for heading in found:
        while stack and stack[-1]["level"] >= heading["level"]:
            previous = stack.pop()
            previous["end"] = heading["start"]
        stack.append(heading)
    for heading in stack:
        heading["end"] = len(text)
    for heading in found:
        heading["chars"] = heading["end"] - heading["start"]
    return found


def find_section(text, requested):
    outline = headings(text)
    wanted = [part.strip().lower() for part in requested.split(">")]
    ancestors = []
    for heading in outline:
        while ancestors and ancestors[-1]["level"] >= heading["level"]:
            ancestors.pop()
        ancestors.append(heading)
        # A heading path may begin below the top level and skip intermediate levels.
        if heading["text"].lower() != wanted[-1]:
            continue
        index = 0
        for ancestor in ancestors:
            if ancestor["text"].lower() == wanted[index]:
                index += 1
                if index == len(wanted):
                    return text[heading["start"]:heading["end"]]
    names = "; ".join(heading["text"] for heading in outline)
    raise VaultError("heading not found: " + requested + "\nHeadings: " + names[:500])


def parse_links(text):
    for match in LINK_PATTERN.finditer(body_without_code(text)):
        markdown = match["markdown"] is not None
        if markdown:
            target = match["markdown"].strip()
            # Inspect the final delimiter, then scan backward once for its opener.
            if target and target[-1] in "\"')":
                opening = "(" if target[-1] == ")" else target[-1]
                start = target.rfind(opening, 0, len(target) - 1)
                if start > 0 and target[start - 1].isspace():
                    target = target[:start].rstrip()
            if target.startswith("<"):
                target = target[1:-1]
            target = unquote(target).split("#", 1)[0].strip()
            if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target):
                continue
        else:
            target = match["wiki"].replace("\\|", "|").split("|", 1)[0].split("#", 1)[0].strip()
        if target:
            yield target, markdown


def link_index(files):
    index = defaultdict(list)
    for path in files:
        index[posixpath.basename(path).lower()].append(path)
    return index


def resolve_link(target, source, index, markdown=False, fallback=True):
    target = target.replace("\\", "/")
    extension = posixpath.splitext(target)[1].lower()
    if not extension:
        target += ".md"
    candidates = index.get(posixpath.basename(target).lower(), [])
    if markdown:
        for base in (posixpath.dirname(source), ""):
            path = posixpath.normpath(posixpath.join(base, target))
            if path == ".." or path.startswith("../") or path.startswith("/"):
                continue
            matches = [item for item in candidates if item.lower() == path.lower()]
            if matches:
                return min(matches)
    candidates = [item for item in candidates if item.lower() == target.lower()
                  or item.lower().endswith("/" + target.lower())]
    if not candidates:
        if fallback and extension and extension != ".md":
            return resolve_link(target + ".md", source, index, markdown, False)
        return None
    return min(candidates, key=lambda item: (
        posixpath.dirname(item).lower() != posixpath.dirname(source).lower(), len(item), item))


def parse_tags(text):
    tags = set()
    end = frontmatter_end(text)
    if end:
        collecting = False
        for line in text[:end].rstrip("\n").split("\n")[1:-1]:
            key = re.match(r"^(?:tags|tag):\s*(.*)$", line, re.I)
            if key:
                collecting = True
                value = key[1]
            elif collecting and re.match(r"^\s*-\s+", line):
                value = re.sub(r"^\s*-\s+", "", line)
            else:
                if line.strip():
                    collecting = False
                continue
            value = strip_yaml_comment(value).strip().strip("[]").strip("\"'")
            for token in re.split(r"[,\s]+", value):
                token = token.strip("\"'").lstrip("#").lower()
                if token:
                    tags.add(token)
    for match in re.finditer(r"(?<!\S)#([\w/-]+)", body_without_code(text)):
        boundary = match.start() == 0 or text[match.start() - 1].isspace()
        tag = match[1].rstrip("/")
        if (boundary and any(not character.isdigit() for character in tag)
                and any(character not in "-_/" for character in tag)):
            tags.add(tag.lower())
    return tags


def strip_yaml_comment(value):
    quote = None
    escaped = False
    for index, character in enumerate(value):
        if escaped:
            escaped = False
        elif quote == '"' and character == "\\":
            escaped = True
        elif quote:
            if character == quote:
                quote = None
        elif character in "\"'":
            quote = character
        elif character == "#" and index > 0 and value[index - 1].isspace():
            return value[:index]
    return value


def query_terms(query, case=False):
    terms = re.findall(r'"([^"]+)"|(\S+)', query)
    result = [phrase or term for phrase, term in terms]
    if not result:
        raise VaultError("query must contain a search term", 2)
    return result if case else [term.lower() for term in result]


def snippet(line, terms, case=False):
    line = line.strip()
    compared = line if case else line.lower()
    matches = [(compared.find(term), len(term)) for term in terms if term in compared]
    if not matches:
        return None
    if len(line) <= 160:
        return line
    first, match_size = min(matches)
    stop = first + match_size
    if len(compared) != len(line):
        # Unicode lowercasing can expand a character, e.g. İ becomes i + ◌̇.
        position = 0
        original_first, original_stop = first, stop
        for index, character in enumerate(line):
            next_position = position + len(character.lower())
            if position <= original_first < next_position:
                first = index
            if position < original_stop <= next_position:
                stop = index + 1
                break
            position = next_position
    start = max(0, min(first - 60, len(line) - 159))
    if stop - first <= 158:
        start = max(start, stop - 158)
    capacity = 160 - (start > 0)
    end = min(len(line), start + capacity)
    if end < len(line):
        end -= 1
    return ("…" if start else "") + line[start:end] + ("…" if end < len(line) else "")


def under_path(path, folder):
    if not folder:
        return True
    folder = folder.replace("\\", "/").strip("/")
    return path == folder or path.startswith(folder + "/") or folder == "."


def search(root, notes, args, skips):
    terms = query_terms(args.query, args.case)
    results = []
    for path in notes:
        if not under_path(path, args.path):
            continue
        text = safe_note(root, path, skips)
        if text is None:
            continue
        name = posixpath.basename(path)[:-3]
        compared = text if args.case else text.lower()
        name = name if args.case else name.lower()
        if not all(term in name or term in compared for term in terms):
            continue
        score = sum(compared.count(term) for term in terms)
        score += 10 * all(term in name for term in terms)
        snippets = []
        if args.context and not args.total:
            for number, line in enumerate(text.split("\n"), 1):
                window = snippet(line, terms, args.case)
                if window is not None:
                    snippets.append(dict(line=number, text=window))
                    if len(snippets) == 3:
                        break
        results.append(dict(path=path, score=score, snippets=snippets))
    results.sort(key=lambda item: (-item["score"], item["path"]))
    return results


def parse_since(spec, now=None):
    now = datetime.now() if now is None else now
    match = re.fullmatch(r"([0-9]+)([dhm])", spec)
    try:
        if match:
            seconds = int(match[1]) * {"d": 86400, "h": 3600, "m": 60}[match[2]]
            return (now - timedelta(seconds=seconds)).timestamp()
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", spec):
            return datetime.strptime(spec, "%Y-%m-%d").timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    raise VaultError("invalid --since: " + spec, 2)


def limited_lines(lines, budget):
    """Keep the longest prefix of complete lines that leaves room for its footer."""
    lengths = [len(line) + 1 for line in lines]
    if sum(lengths) <= budget:
        return "\n".join(lines) + "\n" if lines else "\n"
    used = sum(lengths)
    count = len(lines)
    while True:
        footer = "… {} more lines (raise --max-chars)\n".format(len(lines) - count)
        if used + len(footer) <= budget:
            return "".join(line + "\n" for line in lines[:count]) + footer
        count -= 1
        used -= lengths[count]


def budget_content(content, offset, budget, json_output=False):
    if offset > len(content):
        raise VaultError("offset {} is past the end ({} chars)".format(offset, len(content)), 2)
    remaining = content[offset:]
    if not remaining:
        return "", False, None
    if json_output:
        chunk = remaining[:budget]
        truncated = len(chunk) < len(remaining)
        return chunk, truncated, offset + len(chunk) if truncated else None
    full = remaining if remaining.endswith("\n") else remaining + "\n"
    if len(full) <= budget:
        return full, False, None
    size = min(len(remaining), budget)
    while True:
        next_offset = offset + size
        chunk = remaining[:size]
        separator = "" if chunk.endswith("\n") else "\n"
        footer = "… truncated at char {} of {}; next: --offset {}\n".format(
            next_offset, len(content), next_offset)
        overflow = len(chunk) + len(separator) + len(footer) - budget
        if overflow <= 0:
            return chunk + separator + footer, True, next_offset
        size -= overflow


def stdout_call(method, *args):
    try:
        return getattr(sys.stdout, method)(*args)
    except OSError as error:
        # Windows CRT reports a closed pipe as EINVAL on some Python builds.
        if os.name == "nt" and error.errno == errno.EINVAL:
            raise BrokenPipeError() from error
        raise


def emit(data, lines, args):
    if args.json:
        stdout_call("write", json.dumps(data, ensure_ascii=False) + "\n")
    else:
        stdout_call("write", limited_lines(lines or ["(none)"], args.max_chars))


def limit_footer(lines, total, limit):
    if total > limit:
        lines.append("… {} more notes (raise --limit)".format(total - limit))
    return lines


def execute(args):
    root = find_vault(args.vault)
    skips = SkipWarnings(root)
    try:
        return execute_vault(root, args, skips)
    finally:
        skips.finish()


def execute_vault(root, args, skips):
    files, notes, stats = scan_vault(root, skips)
    command = args.command
    if command == "stats":
        return emit(stats, ["{}\t{}".format(key, value) for key, value in stats.items()], args)
    if command == "files":
        paths = [path for path in (files if args.all else notes) if under_path(path, args.path)]
        return emit(paths, paths, args)
    if command == "search":
        results = search(root, notes, args, skips)
        if args.total:
            return emit(len(results), [str(len(results))], args)
        selected = results[:args.limit]
        lines = []
        for item in selected:
            lines.append("{}\t{}".format(item["path"], item["score"]))
            lines.extend("  {}: {}".format(s["line"], s["text"]) for s in item["snippets"])
        limit_footer(lines, len(results), args.limit)
        return emit(dict(total=len(results), results=selected), lines or ["No matches."], args)
    if command == "changed":
        since = parse_since(args.since)
        changed = []
        for path in notes:
            info = safe_note(root, path, skips, stat_only=True)
            if info is None:
                continue
            modified = info.st_mtime
            if modified >= since:
                changed.append((modified, path))
        changed.sort(key=lambda item: (-item[0], item[1]))
        data = []
        lines = []
        failed = 0
        for stamp, path in changed:
            if len(data) >= args.limit:
                break
            content = safe_note(root, path, skips)
            if content is None:
                failed += 1
                continue
            modified = datetime.fromtimestamp(stamp)
            chars = len(content)
            data.append(dict(modified=modified.isoformat(timespec="minutes"), path=path, chars=chars))
            lines.append("{}\t{}\t{}".format(modified.strftime("%Y-%m-%d %H:%M"), path, chars))
        return emit(data, limit_footer(lines, len(changed) - failed, args.limit), args)
    if command == "tags":
        counts = Counter()
        for path in notes:
            content = safe_note(root, path, skips)
            if content is not None:
                counts.update(parse_tags(content))
        data = [dict(tag=tag, notes=count) for tag, count in
                sorted(counts.items(), key=lambda item: (-item[1], item[0]))]
        return emit(data, ["#{}\t{}".format(item["tag"], item["notes"]) for item in data], args)

    path = resolve_note(args.note, notes) if hasattr(args, "note") else None
    if command in ("read", "section", "outline"):
        content = read_target(root, path)
        if command == "outline":
            data = [{key: h[key] for key in ("level", "text", "line", "chars")}
                    for h in headings(content)]
            lines = ["{} {}\t{}\t{}".format("#" * h["level"], h["text"], h["line"], h["chars"])
                     for h in data]
            return emit(data, lines, args)
        if command == "section":
            content = find_section(content, args.heading)
        output, truncated, next_offset = budget_content(content, args.offset, args.max_chars, args.json)
        if args.json:
            data = dict(path=path, chars=len(content), offset=args.offset, content=output,
                        truncated=truncated, next_offset=next_offset)
            if command == "section":
                data["heading"] = args.heading
            return emit(data, [], args)
        stdout_call("write", output)
        return

    index = link_index(files)
    if command == "links":
        data = []
        seen = set()
        content = read_target(root, path)
        for target, markdown in parse_links(content):
            if target not in seen:
                seen.add(target)
                data.append(dict(target=target, path=resolve_link(target, path, index, markdown)))
        return emit(data, ["{}\t{}".format(item["target"], item["path"] or "UNRESOLVED")
                           for item in data], args)

    incoming = Counter()
    backlinks = Counter()
    unresolved = {}
    readable = []
    for source in notes:
        content = safe_note(root, source, skips)
        if content is None:
            continue
        readable.append(source)
        for target, markdown in parse_links(content):
            destination = resolve_link(target, source, index, markdown)
            if destination is None:
                item = unresolved.setdefault(target, dict(target=target, count=0, source=source))
                item["count"] += 1
            elif destination != source:
                incoming[destination] += 1
                if destination == path:
                    backlinks[source] += 1
    if command == "orphans":
        data = [note for note in readable if not incoming[note]]
        return emit(data, data, args)
    if command == "backlinks":
        order = sorted(backlinks, key=lambda name: (-backlinks[name], name) if args.counts else (name,))
        data = [dict(path=name, count=backlinks[name]) for name in order]
        lines = ["{}\t{}".format(name, backlinks[name]) if args.counts else name for name in order]
        return emit(data, lines, args)
    data = sorted(unresolved.values(), key=lambda item: (
        (-item["count"], item["target"].lower(), item["target"]) if args.counts
        else (item["target"].lower(), item["target"])))
    lines = ["{}\t{}\t{}".format(item["target"], item["count"], item["source"]) if args.counts
             else "{}\t{}".format(item["target"], item["source"]) for item in data]
    return emit(data, lines, args)


def nonnegative(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be nonnegative")
    return number


def add_globals(parser, defaults=False):
    default = None if defaults else argparse.SUPPRESS
    parser.add_argument("--vault", default=default, help="vault directory")
    parser.add_argument("--max-chars", type=int, default=4000 if defaults else argparse.SUPPRESS,
                        help="output budget (minimum 200; default 4000)")
    parser.add_argument("--json", action="store_true", default=False if defaults else argparse.SUPPRESS,
                        help="emit JSON")


def build_parser():
    parser = ArgumentParser(prog="vault-lens", description=__doc__)
    add_globals(parser, defaults=True)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("search", "read", "outline", "section", "links", "backlinks", "unresolved",
                    "orphans", "tags", "changed", "files", "stats"):
        sub = commands.add_parser(command)
        add_globals(sub)
        if command in ("read", "outline", "section", "links", "backlinks"):
            sub.add_argument("note", metavar="NOTE")
        if command == "section":
            sub.add_argument("heading", metavar="HEADING")
        if command in ("read", "section"):
            sub.add_argument("--offset", type=nonnegative, default=0)
        if command in ("backlinks", "unresolved", "tags"):
            sub.add_argument("--counts", action="store_true")
        if command in ("search", "files"):
            sub.add_argument("--path", metavar="FOLDER")
        if command in ("search", "changed"):
            sub.add_argument("--limit", type=nonnegative, default=10 if command == "search" else 20)
        if command == "search":
            sub.add_argument("query", metavar="QUERY")
            for flag in ("context", "case", "total"):
                sub.add_argument("--" + flag, action="store_true")
        if command == "changed":
            sub.add_argument("--since", default="1d", metavar="SPEC")
        if command == "files":
            sub.add_argument("--all", action="store_true")
    return parser


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.max_chars < 200:
        parser.error("--max-chars must be at least 200")
    try:
        execute(args)
        stdout_call("flush")
    except BrokenPipeError:
        # Avoid a second error during interpreter shutdown, including buffered I/O.
        try:
            descriptor = os.open(os.devnull, os.O_WRONLY)
            try:
                os.dup2(descriptor, sys.stdout.fileno())
            finally:
                os.close(descriptor)
        except (OSError, ValueError, AttributeError):
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        return 0
    except VaultError as error:
        sys.stderr.write("vault-lens: " + str(error) + "\n")
        return error.code
    except OSError as error:
        sys.stderr.write("vault-lens: " + str(error) + "\n")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
