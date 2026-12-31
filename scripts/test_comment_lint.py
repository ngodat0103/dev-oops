import ast
import os
import subprocess
import sys
import textwrap
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import comment_lint as lint

URL = "https://example.com/docs"


def found(path, text):
    return [group[0].first + 1 for group, _ in lint.violations(path, textwrap.dedent(text).lstrip("\n"))]


def fixed(path, text):
    text = textwrap.dedent(text).lstrip("\n")
    return lint.remove(text, [group for group, _ in lint.violations(path, text)])


class Rule(unittest.TestCase):
    def test_accepts_the_two_forms(self):
        for text in (f"Trap: breaks\nSource: {URL}", f"Trap: breaks\nin two lines\nSource: {URL}",
                     f"Trap: breaks. Source: {URL}", f"Reference: {URL}", f"reference {URL}",
                     "Trap: must match\nSource: README.md", "Reference: README.md#storage",
                     f"Trap: a\nSource: {URL}\nSource: README.md\nReference: {URL}"):
            self.assertIsNone(lint.problem(text), text)

    def test_rejects_everything_else(self):
        for text in ("Install the package", URL, "Trap: no source", "Trap:\nSource: " + URL,
                     "Source: " + URL, "Reference: see the docs", "Trap: a\nSource: does/not/exist.yaml",
                     f"Trap: a\nTrap: b\nSource: {URL}", f"Reference: {URL}\nand more text", "", "-----"):
            self.assertIsNotNone(lint.problem(text), text)

    def test_directives_and_licenses(self):
        self.assertEqual(found("a.sh", "#!/bin/bash\n# shellcheck disable=SC2086\necho\n"), [])
        self.assertEqual(found("a.yaml", "# yaml-language-server: $schema=x\na: 1 # noqa: x\n"), [])
        self.assertEqual(found("a.yaml", "# Copyright 2021 Someone\n#\n# Licensed under X\na: 1\n"), [])


class Yaml(unittest.TestCase):
    def test_strings_are_not_comments(self):
        self.assertEqual(found("a.yaml", """
            a: "x # y"
            b: 'x # y'
            c: http://x/#y
            d: it's fine#1
            e: "first
              # second"
            """), [])

    def test_finds_comments_after_quotes(self):
        self.assertEqual(found("a.yaml", """
            a: "x" # bad
            b: it's # bad
            c: the 'x
            d: 1 # bad
            """), [1, 2, 4])

    def test_block_scalar_is_reported_but_not_fixed(self):
        text = "a:\n  - run: |\n      # inside\n      echo\n    b: 1 # outside\n"
        self.assertEqual(found("a.yaml", text), [3, 5])
        self.assertEqual(fixed("a.yaml", text), text.replace(" # outside", ""))

    def test_block_scalar_in_a_list(self):
        self.assertEqual(found("a.yaml", "a:\n- |\n  echo\n# bad\n- b\n"), [4])

    def test_vault_and_helm(self):
        self.assertEqual(found("a.yaml", "p: !vault | # note\n  $ANSIBLE_VAULT;1.1\n  6162\nq: 1\n"), [1])
        self.assertEqual(found("a.yaml", "{{- /* note */ -}}\nb: 1\n{{/*\nlong\n*/}}\na: {{ .x | quote }}\n"), [1, 3])

    def test_fix_keeps_values_and_valid_comments(self):
        text = f"# bad\n\na: 1 # bad\n\n# bad\n\n# Reference: {URL}\nb: 2\n# bad\n"
        self.assertEqual(fixed("a.yaml", text), f"\na: 1\n\n# Reference: {URL}\nb: 2\n".lstrip("\n"))


class OtherFormats(unittest.TestCase):
    def test_shell(self):
        self.assertEqual(found("a.sh", """
            echo "$# # no" '# no'
            x=${y#z}; [[ ${#y[@]} -eq 0 ]]
            echo # bad
            cat <<EOF
            # inside
            EOF
            # bad
            """), [3, 5, 7])

    def test_terraform(self):
        self.assertEqual(found("a.tf", """
            a = "https://x#y"
            b = 1 // bad
            /* bad
            bad */
            c = 2 # bad
            """), [2, 3, 5])

    def test_alloy_html_ignore_ini(self):
        self.assertEqual(found("a.alloy", 'a = "http://x"\n// bad\n'), [2])
        self.assertEqual(found("a.html", "<a href='#x'>\n<!-- bad -->\ncolor: #fff;\n"), [2])
        self.assertEqual(found(".gitignore", "\\#*\\#\n# bad\n*~\n"), [2])
        self.assertEqual(found("a.ini", "[a]\n; bad\nb=#1\n"), [2])
        self.assertEqual(found("exports.j2", "# bad\n/mnt *\n{# bad #}\n"), [1, 3])

    def test_python(self):
        text = "def f():\n    # bad\n    return '# no'  # bad\n"
        self.assertEqual(found("a.py", text), [2, 3])
        self.assertEqual(ast.dump(ast.parse(fixed("a.py", text))), ast.dump(ast.parse(text)))

    def test_skips_documents_and_encrypted_files(self):
        for path in ("README.md", "a/secrets.enc.yaml", "uv.lock", ".terraform.lock.hcl", "LICENSE"):
            self.assertTrue(lint.SKIP.search(path), path)


class Hook(unittest.TestCase):
    def run_hook(self, event):
        return subprocess.run([sys.executable, lint.__file__, "--hook"], input=event,
                              capture_output=True, text=True, check=False)

    def test_ignores_files_outside_the_repo_and_events_without_a_path(self):
        self.assertEqual(self.run_hook('{"tool_input": {"file_path": "/etc/hosts"}}').returncode, 0)
        self.assertEqual(self.run_hook('{"tool_input": {}}').returncode, 0)


if __name__ == "__main__":
    unittest.main()
