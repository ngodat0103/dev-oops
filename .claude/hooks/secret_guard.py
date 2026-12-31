#!/usr/bin/env python3
"""Claude Code hook: mask secrets in tool output instead of blocking commands.

Register this one file for PreToolUse, PostToolUse and PostToolUseFailure.

PreToolUse   Blocks only: commands whose whole output is a secret, Terraform
             apply/destroy, changes to this check, and writing a mask into a file.
             Commands that read secrets are rewritten to pipe through --filter,
             because Claude Code cannot replace the output of a FAILED command.
PostToolUse  Replaces secret values in the output before Claude sees it. If only
             secrets are left, the whole output is withheld.

This prevents accidental leaks. It is not a sandbox: a command that deliberately
transforms a secret can still get it past pattern matching.
"""
import json
import os
import re
import shlex
import sys

# Pipe secret-reading commands through the masker, so failures are masked too.
# Allow rules such as Bash(sops *) may not match the rewritten command, so these
# commands can prompt. Set to False to avoid that and accept the leak on failure.
WRAP_RISKY = True

MASK = "<<MASKED>>"
ONLY_SECRETS = "[Output withheld: it contained only secret values. Do not try to get them another way.]"
FLAGS = re.IGNORECASE | re.MULTILINE

# ---------------------------------------------------------------- what to block

# Commands that print a bare secret with no key name, so there is nothing to mask by.
RAW = (
    r"(?:gh\s+auth\s+token"
    r"|gcloud\s+auth\s+(?:application-default\s+)?print-(?:access|identity)-token"
    r"|gcloud\s+secrets\s+versions\s+access"
    r"|aws\s+ecr(?:-public)?\s+get-login-password"
    r"|aws\s+secretsmanager\s+get-secret-value\b[^|;&\n]*--query"
    r"|aws\s+ssm\s+get-parameters?\b[^|;&\n]*--with-decryption[^|;&\n]*--query"
    r"|vault\s+(?:kv\s+get|read)\b[^|;&\n]*-field"
    r"|sops\b[^|;&\n]*--extract"
    r"|(?:terraform|tofu)\b[^|;&\n]*\boutput\b[^|;&\n]*-raw"
    r"|kubectl\b[^|;&\n]*\bget\s+secrets?\b[^|;&\n]*(?:jsonpath|go-template|custom-columns)"
    r"|kubectl\b[^|;&\n]*\bcreate\s+token\b"
    r"|op\s+read|pass\s+show|bw\s+get\s+(?:password|totp)"
    r"|(?:base64|xxd|od|hexdump)\s[^|;&\n]*(?:\.env\b|\.pem\b|\.key\b|\.agekey\b|\bkeys\.txt|\bid_(?:rsa|ed25519|ecdsa)\b(?!\.pub))"
    r")"
)
# Only when the value reaches the output: piping into `docker login --password-stdin`,
# using it in $(...), or redirecting it to a file is fine.
_REST = r"(?:2>\s*/dev/null|2>&1|[^|;&\n)>])*"
RAW_PRINTED = re.compile(
    r"(?<![\w-])" + RAW + _REST
    + r"(?:\|\s*(?:base64|cat|tr|head|tail|jq|tee|sed|awk|cut|xargs|openssl|xxd)\b" + _REST + r")*"
    + r"(?=$|[;\n]|&&|\|\|)", FLAGS)

TERRAFORM = re.compile(
    r"\b(?:terraform|tofu)\b(?:\\\n|[^\n;&|])*\s[\"']?(?:apply|destroy)\b", FLAGS)

GUARD = re.compile(r"\.claude/settings|" + re.escape(os.path.basename(__file__)), re.IGNORECASE)
GUARD_READ = re.compile(
    r"\s*(?:cat|head|tail|less|ls|jq|grep|rg|wc|stat|git\s+(?:diff|log|show|status|add))\b[^;&|<>`$\n]*\s*\Z")

# ------------------------------------------------- where secrets are likely to be

ENV_FILE = r"(?:^|[\s/'\"=<:])\.env(?!\.(?:example|sample|template))(?:\.[\w-]+)?(?![\w-])"
KEY_FILE = r"\.agekey\b|\bkeys\.txt\b|\bid_(?:rsa|ed25519|ecdsa)\b(?!\.pub)|\.(?:pem|key)(?![\w-])"
LOGIN_FILE = r"\.netrc\b|\.pgpass\b"
READERS = r"\b(?:cat|bat|less|more|head|tail|nl|tac|grep|egrep|rg|sed|awk|cut|sort|uniq|diff|strings|column|paste)\b"

# In these, every value is masked and only the keys stay readable.
STRICT_PATH = re.compile(ENV_FILE + r"|\.decrypted~", FLAGS)
STRICT_CMD = re.compile(
    READERS + r"[^;&\n]*(?:" + ENV_FILE + r"|\.decrypted~)"
    r"|\bsops\b[^;&\n]*(?:\s-d\b|\s--decrypt\b|\sdecrypt\b)"
    r"|(?:^|[\s;&|(`/])age\s[^;&\n]*(?:-d\b|--decrypt\b)", FLAGS)
KEY_PATH = re.compile(KEY_FILE, FLAGS)
LOGIN_PATH = re.compile(LOGIN_FILE, FLAGS)

RISKY = re.compile("|".join([
    STRICT_CMD.pattern, ENV_FILE, KEY_FILE, LOGIN_FILE, RAW,
    r"\bsops\b",
    r"\bkubectl\b[^;&\n]*\b(?:get|describe|edit)\s[^;&\n]*\bsecrets?\b",
    r"\bkubectl\b[^;&\n]*\bconfig\s+view\b[^;&\n]*--raw|\.kube/config",
    r"\bhelm\b[^;&\n]*\bget\s+(?:values|manifest|all|hooks)\b",
    r"\b(?:terraform|tofu)\b[^;&\n]*\s(?:output|show|state\s+(?:show|pull))\b",
    r"\bvault\s+(?:kv|read)\b|\baws\s+(?:secretsmanager|ssm)\b",
    r"\bprintenv\b|(?:^|[;&|]\s*)env\s*(?:$|[;&|])",
    r"\bdocker\b[^;&\n]*\b(?:inspect|config)\b",
    r"[\w./-]*(?:secret|credential)[\w-]*\.(?:ya?ml|json|toml|ini|txt|tfvars|env)\b",
    r"\.aws/credentials|\.vault-token",
]), FLAGS)

# ---------------------------------------------------------------------- masking

SENSITIVE = (
    r"(?:pass(?:word|wd|phrase)|(?<![a-z])pass|(?<![a-z])pwd|secret|token|credentials?"
    r"|(?:api|access|private|secret|encryption|signing|master|account|auth|shared)[_.-]?key"
    r"|key-data|connection[_-]?string)"
    r"(?:[_-]?(?:\d+|b64|base64|hash|value|prod|dev|staging|old|new))?"
)
KEY_NAME = re.compile(r"[\w.-]*?" + SENSITIVE + r"\Z", re.IGNORECASE)
# Names of Kubernetes objects, not secret values.
NOT_SECRET_KEY = re.compile(r"(?:existing|pull)[_-]?secrets?\Z", re.IGNORECASE)

ASSIGN = re.compile(
    r"(?P<key>(?<![\w.-])[\w.-]{2,100})(?P<q>\\?[\"']?)(?P<sep>[ \t]*(?:=>|:=|=|:)[ \t]*)"
    r"(?P<val>\\\"(?:[^\"\\]|\\[^\"])*\\\"|\"(?:[^\"\\\n]|\\.)*\"|'[^'\n]*'|[^\s\"',;]+)")
# One `key: value` or `KEY=value` per line, optionally with grep's file:line: prefix.
STRICT_LINE = re.compile(
    r"^(?P<head>(?:[^\s=:]*[:-]\d+[:-]|[^\s=:]*\.env[\w.-]*:|\d+[:-])?[ \t+<>-]*(?:export[ \t]+)?"
    r"[\"']?[\w./-]+[\"']?[ \t]*(?:=|:(?=[ \t]))[ \t]*)(?P<val>\S.*?)(?P<tail>,?[ \t\r]*)$", re.MULTILINE)
STRICT_ITEM = re.compile(r"^(?P<head>[ \t]*-[ \t]+)(?P<val>[^\s:=][^:=\n]*)$", re.MULTILINE)

PEM = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----.*?"
    r"(?:-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|\Z)", re.DOTALL)
CERT = re.compile(
    r"(-----BEGIN (?:CERTIFICATE|PUBLIC KEY)-----.*?-----END (?:CERTIFICATE|PUBLIC KEY)-----)", re.DOTALL)
TOKENS = re.compile(
    r"AGE-SECRET-KEY-1[0-9A-Z]{20,}"
    r"|\bgh[pousr]_[A-Za-z0-9]{20,}|\bgithub_pat_\w{20,}|\bglpat-[\w-]{16,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bAIza[\w-]{30,}"
    r"|\bsk-[\w-]{20,}|\b[sr]k_(?:live|test)_\w{16,}"
    r"|\bxox[abeoprs]-[\w-]{10,}|\bhv[sbr]\.[\w-]{20,}|\bdop_v1_[0-9a-f]{32,}"
    r"|\bnpm_[A-Za-z0-9]{30,}|\bpypi-[\w-]{30,}"
    r"|\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]*")
INLINE = [
    (re.compile(r"(\b[a-z][a-z0-9+.-]{0,20}://[^\s:/@]{0,200}:)([^\s/@]{1,500})(?=@)", re.IGNORECASE), 2),
    (re.compile(r"(\b(?:Bearer|Basic)\s+)([\w.~+/=-]{8,})", re.IGNORECASE), 2),
    (re.compile(r"(--?(?:password|passwd|token|secret|api-key)[= ]\s*)([^\s\"'-][^\s\"']*)", re.IGNORECASE), 2),
    (re.compile(r"(\"auth\"\s*:\s*\")([A-Za-z0-9+/=]{12,})", re.IGNORECASE), 2),
]
# Values that refer to a secret, or are code, rather than being one.
REFERENCE = re.compile(
    r"(?:\$|\{\{|<|%\(|ENC\[|var\.|local\.|data\.|module\.|process\.env|os\.)"
    r"|(?:true|false|null|none|nil|undefined|str|string|int|integer|number|bool|boolean|bytes|any"
    r"|optional|object|required|sensitive)\b\W*\Z|\(sensitive", re.IGNORECASE)


def unquote(value):
    for quote in ('\\"', '"', "'"):
        if len(value) >= 2 * len(quote) and value.startswith(quote) and value.endswith(quote):
            return quote, value[len(quote):-len(quote)]
    return "", value


def mask_assignments(text, found):
    def replace(match):
        key, sep, raw = match["key"], match["sep"], match["val"]
        if not KEY_NAME.match(key) or NOT_SECRET_KEY.search(key):
            return match[0]
        quote, value = unquote(raw)
        if not value.strip() or MASK in value or REFERENCE.match(value):
            return match[0]
        if value.startswith("/") and " " not in value and key.lower().endswith("file"):
            return match[0]
        if not quote:
            if value in ("|", "|-", ">", ">-", "=", "==") or re.search(r"[()\[\]{}]", value):
                return match[0]  # block scalar, comparison or code
            if KEY_NAME.match(value):  # password=password, token=self.token
                return match[0]
            # `x = y` is usually code; take it for a secret only if it looks like one.
            if sep != sep.strip() and "=" in sep and re.fullmatch(r"[A-Za-z_.]+", value):
                return match[0]
        found.add(value)
        return match["key"] + match["q"] + sep + quote + MASK + quote
    return ASSIGN.sub(replace, text)


def mask_strict(text, found):
    """Mask every value; keep keys, booleans and short numbers such as ports."""
    def replace(match):
        raw = match["val"].strip()
        quote, value = unquote(raw)
        if MASK in value or raw[:1] in "{[|>&#" or value.startswith("ENC["):
            return match[0]
        key = re.search(r"([\w.-]+)[\"']?[ \t]*[=:]?[ \t]*$", match["head"])
        if re.fullmatch(r"true|false|null|\d{1,5}", value, re.IGNORECASE) and not (
                key and KEY_NAME.match(key[1])):
            return match[0]
        found.add(value)
        tail = match["tail"] if "tail" in match.groupdict() else ""
        return match["head"] + quote + MASK + quote + tail
    return STRICT_ITEM.sub(replace, STRICT_LINE.sub(replace, text))


def mask_blocks(text, strict):
    """Mask YAML block scalars under secret keys, and data: in Kubernetes Secrets."""
    out = []
    for doc in re.split(r"(^---.*\n)", text, flags=re.MULTILINE):
        is_secret = re.search(r"^\s*(?:- )?kind:\s*[\"']?Secret\b", doc, re.MULTILINE)
        if is_secret or re.search(r"\"kind\"\s*:\s*\"Secret\"", doc):
            doc = re.sub(r"(\"(?:data|stringData)\"\s*:\s*)\{[^{}]*\}", r'\1{"' + MASK + '": ""}', doc)
        lines, data_indent, scalar_indent = [], None, None
        for line in doc.splitlines(keepends=True):
            body = line.strip()
            indent = len(line) - len(line.lstrip(" "))
            end = line[len(line.rstrip("\r\n")):]
            if body and scalar_indent is not None:
                if indent > scalar_indent:
                    lines.append(line[:indent] + MASK + end)
                    continue
                scalar_indent = None
            if body and data_indent is not None and indent <= data_indent:
                data_indent = None
            pair = re.match(r"\s*(?:- )?[\"']?([\w./-]+)[\"']?:\s*(.*)", line.rstrip("\r\n"))
            if pair:
                key, value = pair[1], pair[2]
                hot = strict or data_indent is not None or KEY_NAME.match(key)
                if hot and re.match(r"[|>][+-]?\d?\s*$", value):
                    scalar_indent = indent
                elif data_indent is not None and value and not value.startswith("ENC["):
                    line = line[:line.index(":") + 1] + " " + MASK + end
                elif is_secret and key in ("data", "stringData") and not value:
                    data_indent = indent
            lines.append(line)
        out.append("".join(lines))
    return "".join(out)


def mask(text, modes=()):
    found = set()
    text = PEM.sub(MASK, text)
    if "key" in modes:  # part of a key file, without its BEGIN line; certificates stay
        parts = CERT.split(text)
        parts[::2] = [re.sub(r"^[ \t]*[A-Za-z0-9+/=]{20,}[ \t]*$", MASK, p, flags=re.MULTILINE)
                      for p in parts[::2]]
        text = "".join(parts)
    if "login" in modes:
        text = re.sub(r"(\bpassword\s+)\S+", r"\1" + MASK, text)
        text = re.sub(r"^((?:[^:\s]*:){4})\S+$", r"\1" + MASK, text, flags=re.MULTILINE)
    text = TOKENS.sub(MASK, text)
    text = mask_blocks(text, "strict" in modes)
    for pattern, _ in INLINE:
        text = pattern.sub(lambda m: m[0] if REFERENCE.match(m[2]) else m[1] + MASK, text)
    if "strict" in modes:
        text = mask_strict(text, found)
    text = mask_assignments(text, found)
    # The same value may appear again without its key, or come from the environment.
    for name, value in os.environ.items():
        if KEY_NAME.match(name) and not value.startswith("/"):
            found.add(value)
    for value in sorted(found, key=len, reverse=True):
        if len(value) >= 8:
            text = text.replace(value, MASK)
    return text


def finish(text, masked):
    if masked != text and not re.search(r"\w", masked.replace(MASK, "")):
        return ONLY_SECRETS + ("\n" if text.endswith("\n") else "")
    return masked


def modes_for(args):
    """Choose stricter masking from the command or file being read."""
    command = args.get("command") if isinstance(args.get("command"), str) else ""
    where = " ".join(p for p in paths(args))
    modes = []
    if STRICT_CMD.search(command) or STRICT_PATH.search(where):
        modes.append("strict")
    if KEY_PATH.search(command + " " + where):
        modes.append("key")
    if LOGIN_PATH.search(command + " " + where):
        modes.append("login")
    return modes


# ------------------------------------------------------------------------ hooks

PATH_KEYS = {"file_path", "notebook_path", "path", "glob"}
# Not text: keep as is, so the result keeps the shape Claude Code expects.
SKIP_KEYS = {"filePath", "file_path", "filenames", "type", "mode", "base64", "mimeType", "mediaType"}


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


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list)):
        for item in (value.values() if isinstance(value, dict) else value):
            yield from strings(item)


def transform(value, change):
    """Apply change to every text string without altering the structure."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [transform(item, change) for item in value]
    if isinstance(value, dict):
        if value.get("type") == "image":
            return value
        return {k: v if k in SKIP_KEYS else transform(v, change) for k, v in value.items()}
    return value


def respond(event, **fields):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": event, **fields}}))


def deny(reason):
    respond("PreToolUse", permissionDecision="deny", permissionDecisionReason=(
        "Blocked by the project's safety check: this " + reason + ". "
        "Do not retry, reword or work around it. Tell the user what is needed "
        "and why, give them the exact command to run themselves, and ask them "
        "not to paste secret values into the chat."))


def pre(data):
    args = data.get("tool_input") or {}
    tool = data.get("tool_name", "")
    command = args.get("command") if isinstance(args.get("command"), str) else None

    if tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        if any(GUARD.search(p) for p in paths(args)):
            return deny("changes the settings or script that enable this check")
        if any(MASK in s for s in strings(args)):
            return deny("would write the placeholder " + MASK + " over a real value. "
                        "Edit only the lines around it")
    if command is None:
        return None
    if MASK in command:
        return deny("uses the placeholder " + MASK + " as if it were a real value")
    if TERRAFORM.search(command):
        return deny("runs Terraform apply or destroy, which only the user may run")
    if GUARD.search(command) and not GUARD_READ.match(command):
        return deny("may change the settings or script that enable this check")
    if RAW_PRINTED.search(command):
        return deny("prints nothing but a secret value")

    # Background output goes to a file, which is masked when it is read.
    if WRAP_RISKY and tool == "Bash" and not args.get("run_in_background") and RISKY.search(command):
        masker = " ".join(shlex.quote(p) for p in [
            sys.executable, os.path.abspath(__file__), "--filter", *modes_for(args)])
        wrapped = "set -o pipefail\n(\n" + command + "\n) 2>&1 | " + masker
        respond("PreToolUse", updatedInput={**args, "command": wrapped})
    return None


def post(data):
    result = data.get("tool_response")
    try:
        modes = modes_for(data.get("tool_input") or {})
        updated = transform(result, lambda text: finish(text, mask(text, modes)))
    except Exception as error:
        note = "[Output withheld: it could not be checked for secrets (" + type(error).__name__ + ")]"
        updated = transform(result, lambda text: note if text else text)
    if updated != result:
        respond("PostToolUse", updatedToolOutput=updated, additionalContext=(
            "Secret values in this output were replaced with " + MASK + ". The real values exist; "
            "do not try to recover them, and never write the placeholder to a file."))


def failure(data):
    error = str(data.get("error", ""))
    if mask(error, modes_for(data.get("tool_input") or {})) != error:
        respond("PostToolUseFailure", additionalContext=(
            "This error output may contain secret values. Do not repeat or use them, "
            "and tell the user they were exposed so they can rotate them."))


def run_filter(modes):
    text = sys.stdin.buffer.read().decode("utf-8", "replace")
    try:
        text = finish(text, mask(text, modes))
    except Exception as error:
        text = "[Output withheld: it could not be checked for secrets (" + type(error).__name__ + ")]\n"
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))


def main():
    if sys.argv[1:2] == ["--filter"]:
        return run_filter(sys.argv[2:])
    event = "PreToolUse"
    try:
        data = json.load(sys.stdin)
        event = data.get("hook_event_name", "PreToolUse")
        {"PreToolUse": pre, "PostToolUse": post, "PostToolUseFailure": failure}[event](data)
    except Exception as error:
        if event == "PreToolUse":
            deny("could not be checked (" + type(error).__name__ + ")")
        else:
            print("secret_guard failed: " + type(error).__name__, file=sys.stderr)
            sys.exit(2)


if __name__ == "__main__":
    main()