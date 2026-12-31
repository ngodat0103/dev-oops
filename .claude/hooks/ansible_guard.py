#!/usr/bin/env python3
"""Claude Code PreToolUse hook: Ansible may only do dry runs.

Blocks ansible-playbook and ansible unless both --check and --diff are given.
Commands that run no tasks (--syntax-check, --list-*, --version, --help) and the
read-only ad-hoc modules ping and setup are allowed.

It guards against mistakes, not a determined bypass: it cannot see Ansible that is
started from inside another program, such as a Python script. Tasks marked
"check_mode: false" run for real even with --check.

Exit code 2 blocks the tool call and shows stderr to Claude.
"""
import json
import os
import re
import sys

GUARDED = {"ansible", "ansible-playbook", "ansible-pull", "ansible-console"}
READ_ONLY_MODULES = {"ping", "setup"}
NO_TASKS = {"--syntax-check", "--list-hosts", "--list-tasks", "--list-tags", "--version", "--help"}

# Options that take a value, so "-e --check" is not mistaken for a dry run.
SHORT_WITH_VALUE = set("eiltucTfM")
ADHOC_SHORT_WITH_VALUE = SHORT_WITH_VALUE | set("maBP")
LONG_WITH_VALUE = {
    "--extra-vars", "--inventory", "--inventory-file", "--limit", "--tags", "--skip-tags",
    "--user", "--connection", "--timeout", "--forks", "--module-path", "--private-key",
    "--key-file", "--vault-id", "--vault-password-file", "--vault-pass-file",
    "--start-at-task", "--become-method", "--become-user", "--become-password-file",
    "--become-pass-file", "--connection-password-file", "--conn-pass-file",
    "--ssh-common-args", "--ssh-extra-args", "--sftp-extra-args", "--scp-extra-args",
    "--module-name", "--args", "--background", "--poll", "--tree", "--playbook-dir",
    "--task-timeout",
}

SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "time"}
# Programs that run the command given in their arguments, with their options that take a value.
WRAPPERS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-T", "-D", "-R", "--user", "--group", "--chdir"},
    "doas": {"-u", "-C"},
    "env": {"-u", "-C", "--unset", "--chdir"},
    "timeout": {"-k", "-s", "--kill-after", "--signal"},
    "nice": {"-n", "--adjustment"},
    "ionice": {"-c", "-n", "-p"},
    "stdbuf": {"-i", "-o", "-e"},
    "xargs": {"-I", "-n", "-P", "-L", "-d", "-a", "-s", "-E"},
    "nohup": set(), "setsid": set(), "exec": {"-a"}, "command": set(), "builtin": set(),
    "uvx": {"--from", "--with", "-p", "--python"},
}
RUNNERS = {"uv", "poetry", "pipx", "pipenv"}  # "<runner> run <command>"
# Programs whose arguments are only text or file names.
TEXT_ONLY = {
    "echo", "printf", "grep", "egrep", "fgrep", "rg", "ugrep", "cat", "head", "tail", "less",
    "sed", "awk", "ls", "which", "type", "whereis", "man", "git", "gh", "cd", "mkdir", "touch",
    "cp", "mv", "ln", "wc", "diff", "stat", "file", "test", "[", "[[", "export", "declare",
    "local", "readonly", "apt-cache", "dpkg", "pip", "pgrep", "tee", "jq", "history", "for",
    "case", "select", "ansible-doc", "ansible-lint", "ansible-galaxy", "ansible-config",
    "ansible-inventory", "ansible-vault",
}
SUBSTITUTION = "\0"  # stands for $(...) and `...` inside a word
MAX_DEPTH = 8
MAX_SCRIPT = 1_000_000

RISKY_NAME = re.compile(r"ansible-(?:playbook|pull|console)")
MENTION = re.compile(
    r"ansible-(?:playbook|pull|console)"
    r"|(?:^|[;&|(\n])\s*ansible\s+[^;&|\s]"
    r"|=[\"']?[^\s\"']*\bansible[\"']?(?=\s|;|$)"
)
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")


class Blocked(Exception):
    """The command may change something."""


class Command:
    def __init__(self):
        self.words = []
        self.inputs = []    # files read with <
        self.outputs = []   # files written with >
        self.bodies = []    # heredocs and here-strings


def closing_paren(text, start):
    """Index of the ")" that closes the "(" just before start."""
    depth, i = 1, start
    while i < len(text):
        c = text[i]
        if c == "\\":
            i += 1
        elif c == "'":
            i = text.index("'", i + 1)
        elif c == '"':
            i += 1
            while text[i] != '"':
                if text[i] == "\\":
                    i += 1
                elif text.startswith("$(", i):
                    i = closing_paren(text, i + 2)
                i += 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise ValueError("unbalanced parentheses")


def closing_backtick(text, start):
    i = start
    while text[i] != "`":
        i += 2 if text[i] == "\\" else 1
    return i


def substitutions(text):
    """The commands inside $(...) and `...` of a text the shell expands."""
    found, i = [], 0
    while i < len(text):
        if text[i] == "\\":
            i += 1
        elif text.startswith("$(", i):
            end = closing_paren(text, i + 2)
            found.append(text[i + 2:end])
            i = end
        elif text[i] == "`":
            end = closing_backtick(text, i + 1)
            found.append(text[i + 1:end])
            i = end
        i += 1
    return found


def parse(text):
    """Split shell text into simple commands and the commands nested in them."""
    commands, nested, pending = [], [], []
    cmd, word, redirect = Command(), None, None
    i, n = 0, len(text)

    def end_word():
        nonlocal word, redirect
        if word is None:
            return
        if redirect == "<<":
            pending.append((cmd, word[0], word[1], word[2]))
        elif redirect == "<<<":
            cmd.bodies.append(word[0])
        elif redirect == "<":
            cmd.inputs.append(word[0])
        elif redirect == ">":
            cmd.outputs.append(word[0])
        else:
            cmd.words.append(word[0])
        word, redirect = None, None

    def end_command():
        nonlocal cmd
        end_word()
        if cmd.words or cmd.outputs or cmd.bodies or any(p[0] is cmd for p in pending):
            commands.append(cmd)
        cmd = Command()

    def add(chars, quoted=False):
        nonlocal word
        if word is None:
            word = ["", False, strip_tabs]
        word[0] += chars
        word[1] = word[1] or quoted

    strip_tabs = False
    while i < n:
        c = text[i]
        if c == "\\":
            if text.startswith("\\\n", i):
                i += 2
                continue
            add(text[i + 1:i + 2], quoted=True)
            i += 2
        elif c == "'":
            end = text.index("'", i + 1)
            add(text[i + 1:end], quoted=True)
            i = end + 1
        elif c == '"':
            add("", quoted=True)
            i += 1
            while text[i] != '"':
                if text[i] == "\\" and text[i + 1] in '"\\$`\n':
                    add("" if text[i + 1] == "\n" else text[i + 1])
                    i += 2
                elif text.startswith("$(", i):
                    end = closing_paren(text, i + 2)
                    nested.append(text[i + 2:end])
                    add(SUBSTITUTION)
                    i = end + 1
                elif text[i] == "`":
                    end = closing_backtick(text, i + 1)
                    nested.append(text[i + 1:end])
                    add(SUBSTITUTION)
                    i = end + 1
                else:
                    add(text[i])
                    i += 1
            i += 1
        elif text.startswith(("$(", "<(", ">("), i):
            end = closing_paren(text, i + 2)
            nested.append(text[i + 2:end])
            add(SUBSTITUTION)
            i = end + 1
        elif c == "`":
            end = closing_backtick(text, i + 1)
            nested.append(text[i + 1:end])
            add(SUBSTITUTION)
            i = end + 1
        elif c == "#" and word is None:
            while i < n and text[i] != "\n":
                i += 1
        elif c in "<>" or (c == "&" and text.startswith("&>", i)):
            if word is not None and word[0].isdigit() and not word[1]:
                word = None  # file descriptor, as in 2>file
            end_word()
            if c == "&":
                i += 1
                c = ">"
            strip_tabs = False
            if text.startswith("<<<", i):
                redirect, i = "<<<", i + 3
            elif text.startswith("<<", i):
                redirect, i = "<<", i + 2
                if text.startswith("-", i):
                    strip_tabs, i = True, i + 1
            else:
                redirect, i = c, i + 1
                while i < n and text[i] in "<>&|":
                    i += 1
        elif c in " \t":
            end_word()
            i += 1
        elif c in ";&|()":
            end_command()
            i += 1
        elif c == "\n":
            end_command()
            i += 1
            for owner, delimiter, quoted, tabs in pending:
                lines = []
                while i < n:
                    end = text.find("\n", i)
                    end = n if end < 0 else end
                    line = text[i:end]
                    i = end + 1
                    if (line.lstrip("\t") if tabs else line) == delimiter:
                        break
                    lines.append(line)
                body = "\n".join(lines)
                owner.bodies.append(body)
                if not quoted:
                    nested.extend(substitutions(body))
            pending.clear()
        else:
            add(c)
            i += 1
    end_command()
    return commands, nested


def check_ansible(name, args):
    """Raise Blocked unless this Ansible command is a dry run or read-only."""
    if name in ("ansible-pull", "ansible-console"):
        raise Blocked(f"{name} can change servers")
    adhoc = name == "ansible"
    with_value = ADHOC_SHORT_WITH_VALUE if adhoc else SHORT_WITH_VALUE
    flags, module, i = set(), "command", 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            break
        if arg.startswith("--"):
            option, has_value, value = arg.partition("=")
            if option in LONG_WITH_VALUE:
                if not has_value:
                    i += 1
                    value = args[i] if i < len(args) else ""
                if option == "--module-name":
                    module = value
            elif not has_value:
                flags.add(option)
        elif arg.startswith("-"):
            for position, letter in enumerate(arg[1:], start=2):
                if letter in with_value:
                    value = arg[position:]
                    if not value:
                        i += 1
                        value = args[i] if i < len(args) else ""
                    if adhoc and letter == "m":
                        module = value
                    break
                flags.add({"C": "--check", "D": "--diff", "h": "--help"}.get(letter, letter))
        i += 1

    if flags & NO_TASKS or {"--check", "--diff"} <= flags:
        return
    if adhoc and re.sub(r"^ansible\.(builtin|legacy)\.", "", module) in READ_ONLY_MODULES:
        return
    missing = [flag for flag in ("--check", "--diff") if flag not in flags]
    raise Blocked(f"{name} without {' and '.join(missing)}")


def unwrap(words):
    """Drop shell keywords, assignments and wrappers in front of the real command."""
    while words:
        name = os.path.basename(words[0])
        if words[0] in KEYWORDS or ASSIGNMENT.match(words[0]):
            words = words[1:]
        elif name in RUNNERS and "run" in words[1:3]:
            words = words[words.index("run") + 1:]
            while words and words[0].startswith("-"):
                words = words[1:]
        elif name in WRAPPERS:
            if name == "command" and words[1:2] and words[1] in ("-v", "-V"):
                return []  # only looks the command up
            rest = words[1:]
            while rest and rest[0].startswith("-"):
                rest = rest[2:] if rest[0] in WRAPPERS[name] else rest[1:]
            words = rest[1:] if name == "timeout" else rest
        else:
            break
    return words


class Checker:
    def __init__(self, cwd):
        self.cwd = cwd

    def check(self, text, depth=0):
        if depth > MAX_DEPTH:
            raise ValueError("nested too deeply")
        commands, nested = parse(text)
        for inner in nested:
            self.check(inner, depth + 1)
        for command in commands:
            self.check_command(command, commands, text, depth)

    def check_file(self, path, commands, depth):
        """Check a script that is about to run."""
        name = os.path.basename(path)
        if any(os.path.basename(out) == name for c in commands for out in c.outputs):
            self.check_all_text(commands, depth)  # written by this same command
        full = os.path.join(self.cwd, os.path.expanduser(path))
        if not os.path.isfile(full) or os.path.getsize(full) > MAX_SCRIPT:
            if any(MENTION.search(t) for c in commands for t in c.words + c.bodies):
                raise ValueError(f"cannot read {path}")
            return
        with open(full, "rb") as handle:
            data = handle.read()
        if b"\0" in data[:1024]:
            return
        script = data.decode("utf-8", "replace")
        first = script.split("\n", 1)[0]
        if first.startswith("#!") and not re.search(r"\b(ba|z|da|k)?sh\b", first):
            return  # another language
        if MENTION.search(script) or RISKY_NAME.search(script):
            self.check(script, depth + 1)

    def check_all_text(self, commands, depth):
        """Check every text that could end up as shell input."""
        for command in commands:
            for text in command.bodies + [w for w in command.words if re.search(r"\s", w)]:
                if MENTION.search(text):
                    self.check(text, depth + 1)

    def check_shell(self, command, args, commands, depth):
        i = 0
        while i < len(args) and args[i][:1] in "-+" and args[i]:
            if not args[i].startswith("--") and "c" in args[i][1:]:
                rest = [a for a in args[i + 1:] if not a.startswith("-")]
                return self.check(rest[0], depth + 1) if rest else None
            if args[i] == "-s":
                args = []
                break
            i += 2 if args[i] in ("-o", "+o", "-O", "--rcfile", "--init-file") else 1
        if i < len(args):
            return self.check_file(args[i], commands, depth)
        for path in command.inputs:
            self.check_file(path, commands, depth)
        return self.check_all_text(commands, depth)  # reads its commands from stdin

    def check_command(self, command, commands, text, depth):
        words = unwrap(command.words)
        if not words:
            return
        program, args = words[0], words[1:]
        name = os.path.basename(program)

        if name in GUARDED:
            check_ansible(name, args)
        elif "$" in program or SUBSTITUTION in program:
            if MENTION.search(text):
                raise ValueError("the program name is only known when it runs")
        elif name in SHELLS:
            self.check_shell(command, args, commands, depth)
        elif name == "eval":
            self.check(" ".join(args), depth + 1)
        elif name in ("source", "."):
            if args:
                self.check_file(args[0], commands, depth)
        elif re.fullmatch(r"python[\d.]*", name):
            self.check_python(args)
        elif name in TEXT_ONLY:
            if name == "cd" and args and "$" not in args[0] and SUBSTITUTION not in args[0]:
                self.cwd = os.path.join(self.cwd, os.path.expanduser(args[0]))
        else:
            if "/" in program:
                self.check_file(program, commands, depth)
            for i, arg in enumerate(args):
                if RISKY_NAME.fullmatch(os.path.basename(arg)):
                    check_ansible(os.path.basename(arg), args[i + 1:])
                    break
                if re.search(r"\s", arg) and MENTION.search(arg):
                    self.check(arg, depth + 1)  # as in: ssh host "ansible-playbook ..."

    @staticmethod
    def check_python(args):
        for i, arg in enumerate(args):
            if arg == "-c":
                return
            if arg == "-m":
                module, rest = (args[i + 1:i + 2] or [""])[0], args[i + 2:]
                if module == "ansible" and rest:
                    module, rest = "ansible.cli." + rest[0], rest[1:]
                if module.startswith("ansible.cli."):
                    command = module.rsplit(".", 1)[1]
                    name = "ansible" if command == "adhoc" else "ansible-" + command
                    if name in GUARDED:
                        check_ansible(name, rest)
                return
            if not arg.startswith("-"):
                if os.path.basename(arg) in GUARDED:
                    check_ansible(os.path.basename(arg), args[i + 1:])
                return


def block(reason):
    print(
        f"Blocked by the project's Ansible check: {reason}.\n"
        "Claude may only do dry runs here. A human reviews and runs every Ansible command that "
        "can change a server.\n"
        "Do not reword the command or work around this. You may run it with both --check and "
        "--diff to show what would change. Then give the user the exact command to run "
        "themselves, and say what it will change.",
        file=sys.stderr,
    )
    sys.exit(2)


def main():
    raw = sys.stdin.read()
    text = raw
    try:
        event = json.loads(raw)
        text = (event.get("tool_input") or {}).get("command") or ""
        cwd = event.get("cwd") or os.getcwd()
        Checker(cwd).check(text)
    except Blocked as reason:
        block(reason)
    except Exception as error:  # fail closed, but only when Ansible is involved
        if MENTION.search(text):
            block(f"could not understand this command ({error})")


if __name__ == "__main__":
    main()
