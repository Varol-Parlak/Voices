"""Match and apply text edits in memory before the caller writes once."""

import re
from bisect import bisect_left
from difflib import SequenceMatcher

NEWLINES = re.compile(r"\r\n|\r|\n")
HUNK = re.compile(r"@@ -(\d{1,8})(?:,(\d{1,8}))? \+(\d{1,8})(?:,(\d{1,8}))? @@(?: .*)?")


def normalize_newlines(text):
    return NEWLINES.sub("\n", text)


def exact_matches(text, old, replace_all):
    positions = []
    start = 0
    while (index := text.find(old, start)) >= 0:
        positions.append((index, index + len(old)))
        start = index + (len(old) if replace_all else 1)
    return positions


def line_matches(text, old, trim):
    # Linear matching over normalized lines keeps large files and patterns bounded.
    lines = text.split("\n")
    needle = [trim(line) for line in old.removesuffix("\n").split("\n")]
    failure = [0] * len(needle)
    cursor = 0
    for index in range(1, len(needle)):
        while cursor and needle[index] != needle[cursor]:
            cursor = failure[cursor - 1]
        if needle[index] == needle[cursor]:
            cursor += 1
        failure[index] = cursor

    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line) + 1)
    matches = []
    cursor = 0
    for index, line in enumerate(lines):
        value = trim(line)
        while cursor and value != needle[cursor]:
            cursor = failure[cursor - 1]
        if value == needle[cursor]:
            cursor += 1
        if cursor == len(needle):
            end = offsets[index + 1] - (0 if old.endswith("\n") else 1)
            if end <= len(text):
                matches.append((offsets[index - cursor + 1], end))
            cursor = failure[cursor - 1]
    return matches


def indent_of(line):
    return line[:len(line) - len(line.lstrip(" \t"))]


def adjust_indentation(new, old, actual):
    def base(value):
        return next((indent_of(line) for line in value.split("\n") if line.strip()), "")
    before, after = base(old), base(actual)
    if before == after:
        return new
    lines = []
    for line in new.split("\n"):
        if not line.strip():
            lines.append(line)
        elif line.startswith(before):
            lines.append(after + line[len(before):])
        else:
            indent = indent_of(line)
            delta = len(after) - len(before)
            lines.append((" " * delta + line) if delta > 0 else line[min(len(indent), -delta):])
    return "\n".join(lines)


def closest_match(text, old):
    lines, target = text.split("\n"), old.split("\n")
    anchor = next((line.strip()[:200] for line in target if line.strip()), "") or old[:200]
    if not lines or not anchor:
        return ""
    ranked = sorted(range(len(lines)), key=lambda index: (
        anchor not in lines[index], abs(len(lines[index].strip()) - len(anchor)), index,
    ))[:80]
    sample = "\n".join(target[:15])[:1200]
    anchor_offset = next((index for index, line in enumerate(target) if line.strip()), 0)
    best = max((max(0, index - anchor_offset) for index in ranked),
               key=lambda index: SequenceMatcher(None, sample, "\n".join(lines[index:index + 15])[:1200]).ratio())
    return "\n".join(f"{index + 1}: {lines[index][:160]}" for index in range(
        max(0, best - 1), min(len(lines), best + min(len(target) + 3, 14))))


def apply_unified_diff(original, patch, relative):
    """Apply a single-file unified diff with exact context and original line endings."""
    entries = normalize_newlines(patch).removesuffix("\n").split("\n")
    if entries[0] == f"diff --git a/{relative} b/{relative}":
        entries = entries[1:]
        if entries and entries[0].startswith("index "):
            entries = entries[1:]
        if not entries or not entries[0].startswith("--- "):
            raise ValueError("Expected file headers after the Git diff header.")
    if entries[0].startswith("--- "):
        if (len(entries) < 3 or entries[0] not in (f"--- a/{relative}", f"--- {relative}")
                or entries[1] not in (f"+++ b/{relative}", f"+++ {relative}")):
            raise ValueError("Patch headers must name the selected file. Use write_file to create files.")
        entries = entries[2:]

    parts = re.split(r"(\r\n|\r|\n)", original)
    source = [text + ending for text, ending in zip(parts[::2], parts[1::2])]
    if parts[-1]:
        source.append(parts[-1])
    newline = max(dict.fromkeys(parts[1::2]), key=parts[1::2].count, default="\n")
    updated = []
    index = cursor = 0
    while index < len(entries):
        header = HUNK.fullmatch(entries[index])
        if not header:
            raise ValueError("Expected a unified-diff hunk header for the selected file.")
        old_at, old_count, new_at, new_count = (int(value) if value is not None else 1
                                               for value in header.groups())
        start = old_at - bool(old_count)
        if not cursor <= start <= len(source) or (not old_count and not new_count):
            raise ValueError("Patch has an invalid or overlapping hunk. Read the file again.")
        updated.extend(source[cursor:start])
        if new_at - bool(new_count) != len(updated):
            raise ValueError("Patch has an inconsistent new-file line number.")
        cursor = start
        index += 1
        removed = added = 0
        while index < len(entries) and not entries[index].startswith("@@"):
            line = entries[index]
            marker = line[:1]
            if marker not in (" ", "+", "-"):
                raise ValueError("Each hunk line must start with a space, plus, or minus.")
            index += 1
            no_newline = index < len(entries) and entries[index] == r"\ No newline at end of file"
            if no_newline:
                index += 1
            expected = line[1:] + ("" if no_newline else "\n")
            if marker == "+":
                updated.append(line[1:] + ("" if no_newline else newline))
                added += 1
                continue
            if cursor >= len(source) or normalize_newlines(source[cursor]) != expected:
                sample = "".join(source[max(0, cursor - 1):cursor + 2])[:480]
                raise ValueError(f"Patch context differs at line {cursor + 1}. Current text:\n{sample}")
            if marker == " ":
                updated.append(source[cursor])
                added += 1
            cursor += 1
            removed += 1
        if (removed, added) != (old_count, new_count):
            raise ValueError("Hunk line counts do not match its header.")
    updated.extend(source[cursor:])
    if any(not line.endswith(("\n", "\r")) for line in updated[:-1]):
        raise ValueError("Only the last line can omit its newline.")
    return "".join(updated)


def apply_edit(original, old_text, new_text, replace_all=False):
    old, new = normalize_newlines(old_text), normalize_newlines(new_text)
    text = normalize_newlines(original)
    if not old:
        if not text:
            return new, "exact", 1
        raise ValueError("old_text must contain existing text. Use write_file to replace the whole file.")

    tier = "exact"
    positions = exact_matches(text, old, replace_all)
    if not positions:
        tier = "trailing_whitespace"
        positions = line_matches(text, old, lambda line: line.rstrip(" \t"))
    if not positions:
        tier = "indentation"
        positions = line_matches(text, old, lambda line: line.strip(" \t"))
    if not positions:
        closest = closest_match(text, old)
        raise ValueError("old_text did not match. Copy the exact text without line numbers. Closest match:\n"
                         + closest if closest else "old_text did not match. Read the file again before retrying.")
    if len(positions) > 1 and not replace_all:
        lines = ", ".join(str(text.count("\n", 0, start) + 1) for start, _ in positions[:15])
        suffix = ", …" if len(positions) > 15 else ""
        raise ValueError(f"old_text matches multiple times at lines {lines}{suffix}. "
                         "Add surrounding context or use replace_all.")
    if any(end > following for (_, end), (following, _) in zip(positions, positions[1:])):
        raise ValueError("Matches overlap. Add surrounding context to select distinct replacements.")

    endings = {}
    crlf = []
    extra = 0
    for match in NEWLINES.finditer(original):
        ending = match[0]
        endings[ending] = endings.get(ending, 0) + 1
        if ending == "\r\n":
            crlf.append(match.start() - extra)
            extra += 1
    newline = max(endings, key=endings.get) if endings else "\n"
    updated = []
    previous = 0
    for start, end in positions:
        replacement = adjust_indentation(new, old, text[start:end]) if tier == "indentation" else new
        original_start = start + bisect_left(crlf, start)
        original_end = end + bisect_left(crlf, end)
        updated.extend((original[previous:original_start], replacement.replace("\n", newline)))
        previous = original_end
    updated.append(original[previous:])
    return "".join(updated), tier, len(positions)
