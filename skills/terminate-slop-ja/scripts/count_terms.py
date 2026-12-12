"""Count literal term variants in Markdown prose."""
import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
import json
import os
from pathlib import Path
import re
import stat
import string
import sys


SKIP_NAMES = {".git", "node_modules"}
LIST_PREFIX = re.compile(r"[ \t]*(?:(?:[-+*]|[0-9]{1,9}[.)])[ \t]+)+")
FENCE = re.compile(r"(?P<indent>[ \t]*)(?P<marker>`{3,}|~{3,})(?P<tail>[^\n]*)")
REFERENCE = re.compile(
    r"""[ \t]{0,3}\[(?!\^)((?:\\.|[^\[\]\\\n])+)\]:[ \t]*(?:\n[ \t]*)?"""
    r"""(?:<[^<>\n]*>|[^\s<>]+)(?:(?:[ \t]+|[ \t]*\n[ \t]*)"""
    r"""(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?[ \t]*$""",
    re.MULTILINE,
)
INLINE = re.compile(
    r"(?P<escape>\\[" + re.escape(string.punctuation) + r"])"
    r"|(?P<ticks>`+)|(?P<bracket>[\[\]])"
    r"""|(?P<autolink><(?:[a-z][a-z0-9+.-]{1,31}:[^<>\s]+|[^<>\s@]+@[^<>\s@]+)>)"""
    r"""|(?P<url>(?<![a-z0-9_+.-])(?:[a-z][a-z0-9+.-]*://|mailto:|www\.)"""
    r"""(?:\[[0-9a-f:.]+\][^\s<>"`\[\]、。！？「」『』（）【】]*|[^\s<>"`\[\]、。！？「」『』（）【】]+))""",
    re.IGNORECASE,
)
REFERENCE_LABEL = re.compile(r"\[((?:\\.|[^\[\]\\])*)\]")
ANGLE_TARGET = re.compile(r"<(?:\\.|[^<>\n\\])*>")
LINK_TITLE = re.compile(
    r"""\s*(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\((?:\\.|[^()\\])*\))?\s*\)"""
)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate term label: {key!r}")
        result[key] = value
    return result


def load_terms(path):
    terms = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)
    if not isinstance(terms, dict):
        raise ValueError("terms must be a JSON object")
    patterns = {}
    for label, variants in sorted(terms.items()):
        if not label or not isinstance(variants, list) or not variants or any(
            not isinstance(variant, str) or not variant for variant in variants
        ):
            raise ValueError(f"expected a non-empty label and a list of non-empty strings: {label!r}")
        ordered = sorted(set(variants), key=lambda variant: (-len(variant), variant))
        patterns[label] = re.compile("|".join(map(re.escape, ordered)))
    return patterns


def input_stat(path):
    # Check ancestors before examining a path that could traverse a symlink.
    for component in [*reversed(path.parents), path]:
        if component.name in SKIP_NAMES:
            return None
        info = component.lstat()
        if stat.S_ISLNK(info.st_mode):
            return None
    return info


def raise_walk_error(error):
    raise error


def collect_files(inputs):
    candidates = []
    for path in inputs:
        info = input_stat(path)
        if info is None:
            continue
        if stat.S_ISREG(info.st_mode):
            candidates.append((path, info))
        elif stat.S_ISDIR(info.st_mode):
            for directory, subdirs, names in os.walk(path, onerror=raise_walk_error):
                subdirs[:] = [name for name in subdirs if name not in SKIP_NAMES]
                for name in names:
                    if Path(name).suffix.lower() == ".md":
                        candidate = Path(directory) / name
                        info = candidate.lstat()
                        if stat.S_ISREG(info.st_mode):
                            candidates.append((candidate, info))
        else:
            raise ValueError(f"expected a regular file or directory: {path}")

    seen = set()
    for path, info in sorted(candidates, key=lambda item: item[0].as_posix()):
        identity = (info.st_dev, info.st_ino)
        if identity not in seen:
            seen.add(identity)
            yield path


def normalize_reference(label):
    return " ".join(label.split()).casefold()


def markdown_blocks(source):
    """Return prose blocks with source offsets and collect link definitions."""
    blocks = []
    references = set()
    start = 0
    fence = None
    list_indent = 0
    for line_match in re.finditer(r"[^\n]*\n|[^\n]+", source):
        line = line_match[0].removesuffix("\n")
        offset = line_match.start()
        if offset < start:
            continue
        leading = line[:len(line) - len(line.lstrip(" \t"))]
        indent = len(leading.expandtabs(4))
        if fence:
            char, size = fence
            if not line.strip() or indent >= list_indent:
                marker = FENCE.fullmatch(line)
                if (marker and indent - list_indent < 4
                        and marker["marker"][0] == char
                        and len(marker["marker"]) >= size and not marker["tail"].strip()):
                    fence = None
                start = line_match.end()
                continue
            fence = None

        if line.strip() and indent < list_indent:
            list_indent = 0
        # Indented code cannot interrupt an open paragraph.
        indented = indent - list_indent >= 4
        if indented and start == offset:
            start = line_match.end()
            continue
        prefix = None if indented else LIST_PREFIX.match(line)
        if prefix:
            list_indent = len(prefix[0].expandtabs(4))
        content_at = prefix.end() if prefix else len(leading)
        content = line[content_at:]
        marker = None if indented else FENCE.fullmatch(content)
        quote = not indented and content.startswith(">")
        heading = not indented and re.match(r"#{1,6}(?:[ \t]|$)", content)
        opens_fence = marker and (
            marker["marker"][0] == "~" or "`" not in marker["tail"]
        )
        definition = None
        if start == offset or prefix:
            definition = REFERENCE.match(source, offset + content_at)
        if heading or quote or opens_fence or definition or not line.strip():
            if start < offset:
                blocks.append((start, offset))
            start = line_match.end()
            if heading:
                blocks.append((offset, start))
            if opens_fence:
                fence = (marker["marker"][0], len(marker["marker"]))
            if definition:
                references.add(normalize_reference(definition[1]))
                start = min(definition.end() + 1, len(source))
        elif prefix and start < offset:
            blocks.append((start, offset))
            start = offset
    if start < len(source):
        blocks.append((start, len(source)))
    return blocks, references


def destination_end(text, start):
    """Return the end of a Markdown link target, or start for invalid syntax."""
    index = start + 1
    while index < len(text) and text[index].isspace():
        index += 1
    if text[index:index + 1] == "<":
        angle_target = ANGLE_TARGET.match(text, index)
        if not angle_target:
            return start
        index = angle_target.end()
        if text[index:index + 1] not in ("", ")") and not text[index].isspace():
            return start
        tail = LINK_TITLE.match(text, index)
        return tail.end() if tail else start

    depth = 0
    escaped = False
    for index in range(index, len(text)):
        char = text[index]
        if escaped:
            escaped = False
        elif char == "\\" and index + 1 < len(text) and text[index + 1] in string.punctuation:
            escaped = True
        elif char == "(":
            depth += 1
        elif char == ")":
            if depth == 0:
                return index + 1
            depth -= 1
        elif char.isspace():
            if depth == 0:
                tail = LINK_TITLE.match(text, index)
                return tail.end() if tail else start
            break
    return start


def url_end(token):
    value = token[0].rstrip(".,;:!?*_'")
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1].rstrip(".,;:!?*_'")
    return token.start() + len(value)


def prose_ranges(text, references):
    """Yield ranges of the original text after removing inline syntax."""
    tick_positions = defaultdict(list)
    for run in re.finditer(r"`+", text):
        tick_positions[len(run[0])].append(run.start())

    visible_start = cursor = 0
    brackets = []
    while token := INLINE.search(text, cursor):
        start, cursor = token.span()
        if token.lastgroup == "escape":
            continue
        if token.lastgroup == "ticks":
            size = len(token[0])
            positions = tick_positions[size]
            closing = bisect_left(positions, cursor)
            if closing == len(positions):
                continue
            cursor = positions[closing] + size
        elif token.lastgroup == "bracket":
            if token[0] == "[":
                brackets.append(cursor)
                continue
            if not brackets:
                continue
            label_start = brackets.pop()
            reference = REFERENCE_LABEL.match(text, cursor)
            start = cursor
            if text[cursor:cursor + 1] == "(":
                cursor = destination_end(text, cursor)
            elif reference:
                label = reference[1] or text[label_start:token.start()]
                if normalize_reference(label) in references:
                    cursor = reference.end()
            if cursor == start:
                continue
        elif token.lastgroup == "url":
            cursor = url_end(token)
        yield visible_start, start
        visible_start = cursor
    yield visible_start, len(text)


def count_terms(inputs, patterns):
    result = {"files": 0, "terms": {
        label: {"count": 0, "files": 0, "hits": []} for label in patterns
    }}
    for path in collect_files(inputs):
        source = path.read_text(encoding="utf-8")
        line_starts = [0] + [match.end() for match in re.finditer("\n", source)]
        blocks, references = markdown_blocks(source)
        found = set()
        result["files"] += 1
        for start, end in blocks:
            for left, right in prose_ranges(source[start:end], references):
                for label, pattern in patterns.items():
                    for match in pattern.finditer(source, start + left, start + right):
                        line = bisect_right(line_starts, match.start())
                        term = result["terms"][label]
                        term["hits"].append({
                            "path": path.as_posix(),
                            "line": line,
                            "column": match.start() - line_starts[line - 1] + 1,
                            "match": match[0],
                        })
                        term["count"] += 1
                        found.add(label)
        for label in found:
            result["terms"][label]["files"] += 1
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--terms", required=True, type=Path, help="JSON file of term variants")
    parser.add_argument("paths", nargs="+", type=Path, help="files or directories to scan")
    args = parser.parse_args()
    try:
        result = count_terms(args.paths, load_terms(args.terms))
        print(json.dumps(result, ensure_ascii=True))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
