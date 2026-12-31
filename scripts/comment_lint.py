#!/usr/bin/env python3
"""Allow only comments that describe a trap or point to a reference.

    # Trap: what goes wrong, on one or more lines.
    # Source: https://example.com/docs or path/in/this/repo

    # Reference: https://example.com/docs or path/in/this/repo

Usage:
    comment_lint.py [paths]   check the given files, or every tracked file
    comment_lint.py --staged  check staged content (git pre-commit)
    comment_lint.py --hook    check the file in a Claude Code hook event on stdin
    comment_lint.py --fix     delete invalid comments, then check again

Tool directives (shebang, noqa, yaml-language-server, ...) and license headers are
allowed. Comments inside YAML block scalars and heredocs are data that ends up on a
server, so --fix reports them but leaves them alone.
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import tokenize
from dataclasses import dataclass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SKIP = re.compile(
    r"\.(?:md|json|lock|lock\.hcl|txt|png|jpe?g|svg|ico|pdf|sql|creds|age)$"
    r"|\.enc\.ya?ml$|(?:^|/)LICENSE$", re.IGNORECASE)
DIRECTIVE = re.compile(
    r"!|yaml-language-server:|noqa\b|shellcheck\s|type:\s*ignore|pylint:|fmt:\s|syntax=|escape="
    r"|tflint-ignore|trivy:|checkov:|nosec\b|nosemgrep|pragma:|renovate:|-\*-", re.IGNORECASE)
LICENSE = re.compile(r"\bCopyright\b|SPDX-License-Identifier", re.IGNORECASE)
LABEL = re.compile(r"(trap|source|reference)\b:?\s*(.*)", re.IGNORECASE)
URL = re.compile(r"https?://[^\s/]+\.[^\s]+")


@dataclass
class Comment:
    first: int
    last: int
    start: int
    end: int
    text: str
    full: bool
    data: bool = False


def hash_lines(lines, markers="#"):
    """Formats where a comment always takes the whole line."""
    for n, line in enumerate(lines):
        body = line.strip()
        if body and body[0] in markers:
            yield Comment(n, n, line.index(body[0]), len(line.rstrip()), body.lstrip(markers), True)


BLOCK_SCALAR = re.compile(r"(?:^|[:-]\s+)(?:[!&]\S+\s+)*[|>][-+0-9]*\s*$")


def yaml_comments(lines):
    scalar = quote = None
    template = None
    for n, line in enumerate(lines):
        body = line.strip()
        indent = len(line) - len(line.lstrip(" "))
        if template:
            if "*/" in line:
                yield Comment(template[0], n, template[1], len(line.rstrip()), "\n".join(
                    [*template[2], line.split("*/")[0]]), True)
                template = None
            else:
                template[2].append(line)
            continue
        if scalar is not None:
            if not body:
                continue
            if indent > scalar:
                if body.startswith("#"):
                    yield Comment(n, n, indent, len(line.rstrip()), body.lstrip("#"), True, True)
                continue
            scalar = None
        opened = re.match(r"\s*\{\{-?\s*/\*", line)
        if opened and quote is None:
            if "*/" in line:
                yield Comment(n, n, indent, len(line.rstrip()),
                              line[opened.end():].split("*/")[0], True)
            else:
                template = (n, indent, [line[opened.end():]])
            continue
        code, i = line.rstrip("\r\n"), 0
        spans_lines = quote is not None
        while i < len(code):
            char = code[i]
            if quote:
                if char == "\\" and quote == '"':
                    i += 1
                elif char == quote:
                    quote, spans_lines = None, False
            elif char in "\"'" and (i == 0 or code[i - 1] in " \t[{(,:=!~"):
                quote = char
                spans_lines = bool(re.search(r"(?:^|[:-]\s)\s*$", code[:i]))
            elif char == "#" and (i == 0 or code[i - 1] in " \t"):
                yield Comment(n, n, i, len(code.rstrip()), code[i:].lstrip("#"), not code[:i].strip())
                code = code[:i]
                break
            i += 1
        if quote and not spans_lines:
            quote = None
        if quote is None and BLOCK_SCALAR.search(code):
            lead = re.match(r" *(?:- +)*", code)[0]
            scalar = lead.rindex("-") if re.search(r"- +[|>][-+0-9]*\s*$", code) and "-" in lead else len(lead)


HEREDOC = re.compile(r"(?<!<)<<[-~]?\s*[\"']?([A-Za-z_]\w*)[\"']?")


def code_comments(lines, markers, quotes, blocks=False, heredocs=True):
    """Languages with quoted strings, optional heredocs and /* */ comments."""
    quote = ending = opened = None
    for n, line in enumerate(lines):
        code = line.rstrip("\r\n")
        if ending:
            body = code.strip()
            if body == ending:
                ending = None
            elif body.startswith("#"):
                yield Comment(n, n, code.index("#"), len(code.rstrip()), body.lstrip("#"), True, True)
            continue
        i = 0
        if opened:
            if "*/" not in code:
                opened[2].append(code)
                continue
            i = code.index("*/") + 2
            yield Comment(opened[0], n, opened[1], i, "\n".join([*opened[2], code[:i - 2]]),
                          opened[3] and not code[i:].strip())
            opened = None
        while i < len(code):
            char = code[i]
            if quote:
                if char == "\\" and quote == '"':
                    i += 1
                elif char == quote:
                    quote = None
            elif char == "\\":
                i += 1
            elif char in quotes:
                quote = char
            elif blocks and code.startswith("/*", i):
                close = code.find("*/", i + 2)
                full = not code[:i].strip()
                if close < 0:
                    opened = (n, i, [code[i + 2:]], full)
                    break
                yield Comment(n, n, i, close + 2, code[i + 2:close], full and not code[close + 2:].strip())
                i = close + 1
            elif any(code.startswith(m, i) for m in markers) and (i == 0 or code[i - 1] in " \t;()"):
                yield Comment(n, n, i, len(code.rstrip()), code[i:].lstrip("#/"), not code[:i].strip())
                code = code[:i]
                break
            i += 1
        if heredocs and not quote:
            found = HEREDOC.search(code)
            ending = found[1] if found else None


def python_comments(lines):
    for token in tokenize.generate_tokens(io.StringIO("".join(lines)).readline):
        if token.type == tokenize.COMMENT:
            row, col = token.start
            yield Comment(row - 1, row - 1, col, token.end[1], token.string.lstrip("#"),
                          not token.line[:col].strip())


def enclosed_comments(lines, pattern):
    text = "".join(lines)
    for match in re.finditer(pattern, text, re.DOTALL):
        first, last = text.count("\n", 0, match.start()), text.count("\n", 0, match.end())
        start = match.start() - (text.rfind("\n", 0, match.start()) + 1)
        end = match.end() - (text.rfind("\n", 0, match.end()) + 1)
        full = not lines[first][:start].strip() and not lines[last][end:].strip()
        yield Comment(first, last, start, end, match[1], full)


def extract(path, lines):
    name = os.path.basename(path).lower()
    jinja = []
    if name.endswith(".j2"):
        jinja = list(enclosed_comments(lines, r"\{#(.*?)#\}"))
        name = name[:-3]
    ext = os.path.splitext(name)[1]
    if ext in (".yaml", ".yml"):
        found = yaml_comments(lines)
    elif ext in (".tf", ".tfvars", ".hcl"):
        found = code_comments(lines, ("#", "//"), '"', blocks=True)
    elif ext == ".alloy":
        found = code_comments(lines, ("//",), '"`', blocks=True, heredocs=False)
    elif ext == ".py":
        found = python_comments(lines)
    elif ext == ".tpl":
        found = enclosed_comments(lines, r"\{\{-?\s*/\*(.*?)\*/\s*-?\}\}")
    elif ext in (".html", ".css"):
        found = enclosed_comments(lines, r"(?:<!--|/\*)(.*?)(?:-->|\*/)")
    elif ext == ".toml":
        found = code_comments(lines, ("#",), "\"'", heredocs=False)
    elif ext in (".ini", ".cfg"):
        found = hash_lines(lines, "#;")
    elif ext == ".sh" or lines and re.match(r"#!.*\b(?:ba|da|z|k)?sh\b", lines[0]):
        found = code_comments(lines, ("#",), "\"'")
    elif lines and re.match(r"#!.*\bpython", lines[0]):
        found = python_comments(lines)
    elif jinja or path.endswith(".j2") or ext in (".conf", ".example", ".env") or name.endswith("ignore") \
            or name in ("dockerfile", ".gitmodules", ".envrc"):
        found = hash_lines(lines)
    else:
        return []
    return sorted([*jinja, *found], key=lambda c: (c.first, c.start))


def has_source(text):
    if URL.search(text):
        return True
    path = re.sub(r"(?:#.*|:\d+(?:-\d+)?)$", "", (text.split() or [""])[0].strip("`.,()"))
    return bool(path) and not os.path.isabs(path) and os.path.exists(os.path.join(ROOT, path))


def problem(text):
    """Return why a comment block is invalid, or None."""
    lines = [line.strip(" \t*#/") if not URL.search(line) else line.strip() for line in text.splitlines()]
    current, sourced = None, True
    for line in filter(None, lines):
        label = LABEL.match(line)
        if not label:
            if current == "trap":
                continue
            return "is neither a 'Trap:' with a 'Source:' nor a 'Reference:'"
        kind, rest = label[1].lower(), label[2]
        if kind == "trap":
            if not sourced:
                return "has a 'Trap:' without a 'Source:'"
            if not re.search(r"\w", re.split(r"\bsource:", rest, flags=re.IGNORECASE)[0]):
                return "has an empty 'Trap:'"
            inline = re.search(r"\bsource:\s*(.*)", rest, re.IGNORECASE)
            sourced = bool(inline and has_source(inline[1]))
        else:
            if kind == "source" and current not in ("trap", "source"):
                return "has a 'Source:' without a 'Trap:'"
            if not has_source(rest):
                return f"has a '{kind.capitalize()}:' that is not a URL or an existing repo path"
            sourced = True
        current = kind
    if current is None:
        return "is empty"
    return None if sourced else "has a 'Trap:' without a 'Source:'"


def blocks(comments):
    """Group full-line comments on adjacent lines; directives stand alone."""
    group = []
    for comment in comments:
        if DIRECTIVE.match(comment.text.strip()):
            continue
        if group and comment.full and group[-1].full and comment.first == group[-1].last + 1 \
                and comment.start == group[-1].start and comment.data == group[-1].data:
            group.append(comment)
            continue
        if group:
            yield group
        group = [comment]
    if group:
        yield group


def violations(path, content):
    lines = content.splitlines(keepends=True)
    for group in blocks(extract(path, lines)):
        text = "\n".join(c.text for c in group)
        if LICENSE.search(text):
            continue
        reason = problem(text)
        if reason:
            yield group, reason


def remove(content, groups):
    lines = content.splitlines(keepends=True)
    gone = set()
    for comment in (c for group in groups for c in group if not c.data):
        if comment.full:
            gone.update(range(comment.first, comment.last + 1))
        elif comment.first == comment.last:
            line = lines[comment.first]
            ending = line[len(line.rstrip("\r\n")):]
            rest = line[comment.end:].strip()
            lines[comment.first] = (line[:comment.start].rstrip() + (" " + rest if rest else "")) + ending
    kept = []
    for n, line in enumerate(lines):
        if n in gone:
            continue
        after_removed = n - 1 in gone
        if after_removed and not line.strip() and (not kept or not kept[-1].strip()):
            gone.add(n)
            continue
        kept.append(line)
    if gone and len(lines) - 1 in gone:
        while kept and not kept[-1].strip():
            kept.pop()
    return "".join(kept)


def git(*args):
    return subprocess.run(["git", "-C", ROOT, *args], check=True, capture_output=True).stdout


def read(path):
    with open(os.path.join(ROOT, path), encoding="utf-8", newline="") as file:
        return file.read()


def check(path, content):
    found = list(violations(path, content))
    for group, reason in found:
        place = " (inside a string or script, edit by hand)" if group[0].data else ""
        print(f"{path}:{group[0].first + 1}: comment {reason}{place}", file=sys.stderr)
    return found


def main():
    parser = argparse.ArgumentParser(description="Allow only trap and reference comments.")
    parser.add_argument("paths", nargs="*")
    parser.add_argument("--staged", action="store_true")
    parser.add_argument("--hook", action="store_true")
    parser.add_argument("--fix", action="store_true")
    args = parser.parse_args()

    if args.hook:
        event = json.load(sys.stdin)
        target = (event.get("tool_input") or {}).get("file_path")
        paths = [target] if target else []
    elif args.staged:
        paths = git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").decode().split("\0")
    elif args.paths:
        paths = args.paths
    else:
        paths = git("ls-files", "-z").decode().split("\0")

    bad = 0
    for given in filter(None, paths):
        base = ROOT if args.staged or not args.paths else os.getcwd()
        full = os.path.realpath(os.path.join(base, given))
        path = os.path.relpath(full, ROOT)
        if path.startswith("..") or SKIP.search(path) or os.path.isdir(full):
            continue
        if not args.staged and (os.path.islink(os.path.join(base, given)) or not os.path.exists(full)):
            continue
        try:
            content = git("show", ":" + path).decode() if args.staged else read(path)
        except UnicodeDecodeError:
            continue
        if args.fix:
            fixed = remove(content, [group for group, _ in violations(path, content)])
            if fixed != content:
                with open(full, "w", encoding="utf-8", newline="") as file:
                    file.write(fixed)
                content = fixed
        bad += len(check(path, content))

    if bad:
        print(f"\n{bad} invalid comment(s). Delete them, or use 'Trap: ...' with 'Source: <URL or repo path>', "
              "or 'Reference: <URL or repo path>'.", file=sys.stderr)
        sys.exit(2 if args.hook else 1)


if __name__ == "__main__":
    main()
