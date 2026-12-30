#!/usr/bin/env python3
"""Claude Code PreToolUse hook: block anything that touches sops or secrets.

Claude is told to hand the command to the user, who runs it by hand.

Shell commands are checked as text; for every other tool only file paths are
checked. Any internal error also blocks, never silently approves.
"""
import json
import re
import sys

# Checked against shell commands and file paths.
COMMON = [
    (r"sops", "uses sops or its files"),
    (r"secret", "mentions secrets"),
    (r"credential", "mentions credentials"),
    (r"\.decrypted~", "touches a decrypted copy"),
    (r"\bkeys\.txt\b|\.agekey\b", "touches an age key file"),
    (r"(?:^|[\s/'\"=<])\.env(?!\.(?:example|sample|template))(?:\.[\w-]+)?(?![\w-])", "touches a .env file"),
    (r"\.ssh/(?!known_hosts|config\b)|\bid_(?:rsa|ed25519|ecdsa)\b(?!\.pub)", "touches SSH keys"),
    (r"\.(?:pem|key|p12|pfx|kdbx)(?![\w-])", "touches a private key or keystore"),
    (r"\.kube/config|\.netrc|\.pgpass|\.vault-token", "touches a login file"),
    (r"\.claude/settings", "changes or reads the settings that enable this check"),
]
# Checked against shell commands only.
COMMANDS = [
    (r"(?:^|[\s;&|(`/])age(?:-keygen)?\s+-", "runs age"),
    (r"\bhelm\b.*\bget\s+(?:values|manifest|all|hooks)\b", "prints Helm release data, which can include secret values"),
    (r"\bkubectl\b.*\bconfig\s+view\b.*--raw", "prints cluster login data"),
    (r"\b(?:printenv|gh\s+auth\s+token)\b", "prints environment variables or tokens"),
]
PATH_KEYS = {"file_path", "notebook_path", "path", "glob"}


def paths(value):
    """Collect every path-like string argument, however deeply nested."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in PATH_KEYS and isinstance(item, str):
                yield item
            else:
                yield from paths(item)
    elif isinstance(value, list):
        for item in value:
            yield from paths(item)


def block(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": (
            "Blocked by the project's secrets check: this " + reason + ". "
            "Do not retry, reword or work around it. Tell the user what is needed "
            "and why, give them the exact command to run themselves, and ask them "
            "not to paste secret values into the chat."),
    }}))


def main():
    data = json.load(sys.stdin)
    args = data.get("tool_input") or {}
    texts = [(p, COMMON) for p in paths(args)]
    if isinstance(args.get("command"), str):
        texts.append((args["command"], COMMON + COMMANDS))
    for text, rules in texts:
        for pattern, reason in rules:
            if re.search(pattern, text, re.IGNORECASE | re.MULTILINE):
                block(reason)
                return


try:
    main()
except Exception as error:
    block("could not be checked (" + type(error).__name__ + ")")
