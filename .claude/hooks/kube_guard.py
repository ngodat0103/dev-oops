#!/usr/bin/env python3
"""Claude Code PreToolUse hook: Kubernetes tools may only talk to the home lab cluster.

Works out which API server a kubectl, helm, velero, k9s or stern command would use, from
its flags, KUBECONFIG and the current context, and blocks it unless the server is listed
in ALLOWED_SERVERS. The address is compared, not the context name, because a name can be
reused for another cluster. Commands that never contact a cluster are allowed.

It guards against mistakes, not a determined bypass: it cannot see a cluster call made
inside another program, or a context switched in another terminal after the check.

Exit code 2 blocks the tool call and shows stderr to Claude.
"""
import json
import os
import re
import subprocess
import sys

ALLOWED_SERVERS = {
    "https://192.168.1.185:6443",
    "https://192.168.1.180:6443",
    "https://192.168.1.181:6443",
    "https://192.168.1.182:6443",
}

TOOL = re.compile(r"(?:kubectl(?:-[\w-]+)?|helm|velero|k9s|stern)\Z")
MENTION = re.compile(r"(?<![\w./-])(?:[\w.~/-]*/)?(?:kubectl(?:-[\w-]+)?|helm|velero|k9s|stern)(?![\w.-]|/)")
OVERRIDE = re.compile(
    r"--(?:kube-?)?context\b|--kubeconfig\b|--cluster\b|--server\b|--kube-apiserver\b"
    r"|\bKUBECONFIG\b|\bHELM_KUBE\w+|\buse-context\b")
SWITCH = re.compile(
    r"\bkubectx\b|\bminikube\s+(?:start|profile|update-context)\b|\bk(?:ind|3d)\s+(?:cluster\s+)?create\b"
    r"|\bkubeconfig\s+(?:save|merge|write)\b|\bupdate-kubeconfig\b|\bget-credentials\b")

CONTEXT_FLAGS = {"--context", "--kube-context", "--kubecontext"}
SERVER_FLAGS = {"--server", "--kube-apiserver"}
KUBECONFIG_ENV = {"KUBECONFIG", "HELM_KUBECONTEXT", "HELM_KUBEAPISERVER"}
OWN_TESTS = os.path.realpath(os.path.join(os.path.dirname(__file__), "../../scripts/test_kube_guard.py"))

LOCAL = {
    "kubectl": {"completion", "kustomize", "help", "options", "plugin"},
    "helm": {"completion", "create", "dependency", "dep", "env", "help", "lint", "package", "plugin", "pull",
             "push", "registry", "repo", "search", "show", "inspect", "verify", "version"},
    "velero": {"completion", "help"},
}
CONFIG_READ = {"view", "get-contexts", "get-clusters", "get-users", "current-context"}
HELP = {"--help", "-h"}
REMOTE = {"ssh", "docker", "podman", "nerdctl", "lxc", "pct", "vagrant"}
OTHER_USER = {"sudo", "doas", "su", "runuser"}
MAX_DEPTH = 8
MAX_SCRIPT = 1_000_000

shell = None


class Blocked(Exception):
    """The command would reach, or may reach, another cluster."""


def literal(value, what):
    value = os.path.expandvars(os.path.expanduser(value))
    if "$" in value or shell.SUBSTITUTION in value:
        raise Blocked(f"{what} is only known when the command runs, so write it out")
    return value


def server_for(target, env, cwd):
    """The API server that a tool with these overrides would contact."""
    if "server" in target:
        return target["server"]
    command = ["kubectl", "config", "view", "-o", "json"]
    if "kubeconfig" in target:
        command.append("--kubeconfig=" + target["kubeconfig"])
    result = subprocess.run(command, capture_output=True, text=True, timeout=8, check=False,
                            cwd=cwd if os.path.isdir(cwd) else None, env={**os.environ, **env})
    if result.returncode:
        raise Blocked("kubectl cannot read the kubeconfig")
    config = json.loads(result.stdout)
    context = target.get("context") or config.get("current-context") or ""
    cluster = target.get("cluster")
    if not cluster:
        entry = next((c for c in config.get("contexts") or [] if c["name"] == context), None)
        if not entry:
            raise Blocked(f"the context '{context}' does not exist" if context else "no context is selected")
        cluster = entry["context"].get("cluster")
    entry = next((c for c in config.get("clusters") or [] if c["name"] == cluster), None)
    if not entry:
        raise Blocked(f"the cluster '{cluster}' does not exist")
    return entry["cluster"].get("server", "")


def require_home_lab(target, env, cwd):
    server = server_for(target, env, cwd).rstrip("/")
    if server not in ALLOWED_SERVERS:
        raise Blocked(f"it would use the API server {server or '(none)'}, which is not the home lab cluster")


def parse_flags(name, args):
    """Split a tool's arguments into cluster overrides, positional words and flags."""
    target, words, flags, i = {}, [], set(), 0
    while i < len(args) and args[i] != "--":
        arg = args[i]
        option, has_value, value = arg.partition("=")
        if name.startswith("kubectl") and re.match(r"-s(?!-)", arg):
            option, has_value, value = "--server", len(arg) > 2, arg[2:].lstrip("=")
        kind = ("context" if option in CONTEXT_FLAGS else "server" if option in SERVER_FLAGS
                else {"--cluster": "cluster", "--kubeconfig": "kubeconfig"}.get(option))
        if kind:
            if not has_value:
                i += 1
                value = args[i] if i < len(args) else ""
            target[kind] = literal(value, option)
        elif arg.startswith("-"):
            flags.add(option)
        else:
            words.append(arg)
        i += 1
    return target, words, flags


def check_tool(name, args, env, cwd):
    if name == "k9s" and not args:
        args = ["run"]
    target, words, flags = parse_flags(name, args)
    if name == "helm":
        if "HELM_KUBECONTEXT" in env:
            target.setdefault("context", env["HELM_KUBECONTEXT"])
        if "HELM_KUBEAPISERVER" in env:
            target.setdefault("server", env["HELM_KUBEAPISERVER"])
    verb = words[0] if words else ""

    if name == "kubectl" and verb == "config":
        action = words[1] if len(words) > 1 else ""
        if action in CONFIG_READ or not action:
            return
        if action in ("use-context", "use"):
            target = {k: v for k, v in target.items() if k == "kubeconfig"}
            target["context"] = literal(words[2] if len(words) > 2 else "", "the context")
            return require_home_lab(target, env, cwd)
        if action == "set-context" and "cluster" not in target:
            return
        raise Blocked(f"'kubectl config {action}' can change which cluster kubectl uses")

    if flags & HELP or verb in LOCAL.get(name, ()) or (not verb and name != "k9s" and name != "stern"):
        return
    if verb == "version" and flags & {"--client", "--client-only"}:
        return
    if name == "helm" and verb == "template" and "--validate" not in flags and "--dry-run" not in flags:
        return
    require_home_lab(target, env, cwd)


class Checker:
    def __init__(self, cwd):
        self.cwd = cwd
        self.env = {k: os.environ[k] for k in KUBECONFIG_ENV if k in os.environ}

    def loose(self, text):
        """Check text that is not plain shell: only the default cluster can be verified."""
        if not MENTION.search(text):
            return
        if OVERRIDE.search(text):
            raise Blocked("it selects a cluster in a way this check cannot read")
        require_home_lab({}, self.env, self.cwd)

    def check(self, text, depth=0, remote=False):
        if not MENTION.search(text) and not self.may_run_script(text):
            return
        if depth > MAX_DEPTH:
            raise ValueError("nested too deeply")
        commands, nested = shell.parse(text)
        if SWITCH.search(text) and any(self.tool_in(c.words) for c in commands):
            raise Blocked("it switches the cluster in the same command")
        for inner in nested:
            self.check(inner, depth + 1, remote)
        for command in commands:
            self.check_command(command, commands, depth, remote)

    @staticmethod
    def may_run_script(text):
        return bool(re.search(r"[/.]|\b(?:ba|z|da|k)?sh\b", text))

    @staticmethod
    def tool_in(words):
        return any(TOOL.match(os.path.basename(w)) for w in words)

    def assign(self, words, env):
        for word in words:
            match = re.match(r"(\w+)=(.*)", word, re.DOTALL)
            if match and match[1] in KUBECONFIG_ENV:
                env[match[1]] = literal(match[2], match[1])

    def check_file(self, path, commands, depth):
        name = os.path.basename(path)
        if any(os.path.basename(out) == name for c in commands for out in c.outputs):
            for command in commands:
                for body in command.bodies:
                    self.check_script(body, depth)
            return
        full = os.path.join(self.cwd, os.path.expanduser(path))
        if os.path.realpath(full) == OWN_TESTS:
            return
        if not os.path.isfile(full) or os.path.getsize(full) > MAX_SCRIPT:
            return
        with open(full, "rb") as handle:
            data = handle.read()
        if b"\0" in data[:1024]:
            return
        script = data.decode("utf-8", "replace")
        first = script.split("\n", 1)[0]
        if first.startswith("#!") and not re.search(r"\b(?:ba|z|da|k)?sh\b", first):
            return self.loose(script)
        self.check_script(script, depth)

    def check_script(self, script, depth):
        if not MENTION.search(script):
            return
        try:
            self.check(script, depth + 1)
        except (ValueError, IndexError):
            self.loose(script)

    def check_command(self, command, commands, depth, remote):
        words = shell.unwrap(command.words)
        prefix = command.words[:len(command.words) - len(words)]
        env = dict(self.env)
        self.assign(prefix, env)
        if not words:
            self.env = env
            return
        name, args = os.path.basename(words[0]), words[1:]
        if name in ("export", "declare", "typeset"):
            return self.assign(args, self.env)
        if name == "unset":
            for key in KUBECONFIG_ENV & set(args):
                self.env[key] = ""
            return None

        if TOOL.match(name):
            if remote:
                raise Blocked("it runs on another machine or in a container, whose cluster cannot be checked")
            if OTHER_USER & {os.path.basename(w) for w in prefix}:
                raise Blocked("it runs as another user, whose kubeconfig cannot be checked")
            return check_tool(name, args, env, self.cwd)
        if name == "cd":
            if args and "$" not in args[0] and shell.SUBSTITUTION not in args[0]:
                self.cwd = os.path.join(self.cwd, os.path.expanduser(args[0]))
            return None
        if name == "minikube" and "kubectl" in args:
            raise Blocked("minikube is not the home lab cluster")

        outer, self.env = self.env, env
        try:
            self.check_other(command, name, words[0], args, commands, depth, remote)
        finally:
            self.env = outer
        return None

    def check_other(self, command, name, program, args, commands, depth, remote):
        if name in shell.SHELLS:
            self.check_shell(command, args, commands, depth, remote)
        elif name == "eval":
            self.check(" ".join(args), depth + 1, remote)
        elif name in ("source", "."):
            if args:
                self.check_file(args[0], commands, depth)
        elif name == "alias":
            for arg in args:
                self.loose(arg.partition("=")[2])
        elif re.fullmatch(r"python[\d.]*|perl|ruby|node", name):
            for text in args + command.bodies:
                if re.search(r"\s|\(", text):
                    self.loose(text)
            if args and not args[0].startswith("-"):
                self.check_file(args[0], commands, depth)
        elif name in shell.TEXT_ONLY:
            return
        elif "$" in program or shell.SUBSTITUTION in program:
            if MENTION.search(" ".join(w for c in commands for w in c.words)):
                raise Blocked("the program name is only known when the command runs")
        else:
            if "/" in program and not remote:
                self.check_file(program, commands, depth)
            remote = remote or name in REMOTE
            for i, arg in enumerate(args):
                if re.search(r"\s", arg):
                    self.check(arg, depth + 1, remote)
                elif TOOL.match(os.path.basename(arg)) and self.runs_argument(name, args, i):
                    if remote:
                        raise Blocked("it runs on another machine or in a container, "
                                      "whose cluster cannot be checked")
                    return check_tool(os.path.basename(arg), args[i + 1:], self.env, self.cwd)
            if name in REMOTE:
                for body in command.bodies:
                    self.check(body, depth + 1, True)

    @staticmethod
    def runs_argument(name, args, i):
        """Whether args[i] is a program to run, not just a word such as a package name."""
        if name in ("find", "fd"):
            return args[i - 1] in ("-exec", "-execdir", "-ok", "-x", "-X")
        return name in REMOTE or name in ("watch", "parallel", "script", "strace", "flock", "entr", "unbuffer")

    def check_shell(self, command, args, commands, depth, remote):
        i = 0
        while i < len(args) and args[i][:1] in ("-", "+"):
            if not args[i].startswith("--") and "c" in args[i][1:]:
                rest = [a for a in args[i + 1:] if not a.startswith("-")]
                return self.check(rest[0], depth + 1, remote) if rest else None
            if args[i] == "-s":
                args = []
                break
            i += 2 if args[i] in ("-o", "+o", "-O", "--rcfile", "--init-file") else 1
        if i < len(args):
            return self.check_file(args[i], commands, depth)
        for path in command.inputs:
            self.check_file(path, commands, depth)
        for text in command.bodies or [w for c in commands for w in c.words if re.search(r"\s", w)]:
            self.check_script(text, depth)
        return None


def block(reason):
    print(
        f"Blocked by the project's Kubernetes check: {reason}.\n"
        "Claude may only use the home lab cluster here. Do not reword the command or work around this. "
        "If the current context is wrong, ask the user to switch it. If the user wants to work on another "
        "cluster, give them the command to run themselves.",
        file=sys.stderr,
    )
    sys.exit(2)


def main():
    global shell
    raw = sys.stdin.read()
    text = raw
    try:
        event = json.loads(raw)
        text = (event.get("tool_input") or {}).get("command") or ""
        import ansible_guard
        shell = ansible_guard
        Checker(event.get("cwd") or os.getcwd()).check(text)
    except Blocked as reason:
        block(reason)
    except Exception as error:
        if MENTION.search(text):
            block(f"could not understand this command ({type(error).__name__}: {error})")


if __name__ == "__main__":
    main()
