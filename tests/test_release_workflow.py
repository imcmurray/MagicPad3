"""Tests for the "Resolve tag" step of the release workflow."""

import ast
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = WORKFLOWS / "release.yml"

_RUN_KEY = re.compile(r"^( *)(- +)?run:(?:[ \t]+(.*))?$")
_BLOCK_HEADER = re.compile(r"^([|>])([-+]?)[ \t]*(?:#.*)?$")
_ITEM = re.compile(r"^( *)(- +)")


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _body(lines, start, column):
    """Lines from `start` that are blank or indented deeper than `column`."""
    end = start
    while end < len(lines) and (not lines[end].strip() or _indent(lines[end]) > column):
        end += 1
    return lines[start:end]


def _dedent(lines):
    depth = next((_indent(line) for line in lines if line.strip()), 0)
    return [line[depth:] if line.strip() else "" for line in lines]


def _runs(text):
    """(key column, script) for each `run:` key."""
    lines = text.splitlines()
    found = []
    i = 0
    while i < len(lines):
        match = _RUN_KEY.match(lines[i])
        i += 1
        if not match:
            continue
        column = len(match.group(1)) + len(match.group(2) or "")
        value = (match.group(3) or "").strip()
        body = _body(lines, i, column)
        i += len(body)
        while body and not body[-1].strip():
            body.pop()
        header = _BLOCK_HEADER.match(value)
        if header:
            content = _dedent(body)
            if header.group(1) == "|":
                script = "\n".join(content)
            else:
                script = re.sub(r"(?<=[^\n])\n(?=[^\n ])", " ", "\n".join(content))
            if header.group(2) != "-":
                script += "\n"
        else:
            parts = [value] + [line.strip() for line in body if line.strip()]
            script = " ".join(part for part in parts if part)
        found.append((column, script))
    return found


def run_blocks(text: str) -> list[str]:
    """The dedented script of every `run:` key in a workflow's text."""
    return [script for _, script in _runs(text)]


def _step_lines(text, name):
    """(key column, lines) of the step with that `name:`, dash blanked out."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        item = _ITEM.match(line)
        if not item:
            continue
        column = len(item.group(0))
        step = [" " * column + line[column:]] + _body(lines, i + 1, len(item.group(1)))
        for entry in step:
            if _indent(entry) == column and entry.strip().startswith("name:"):
                if entry.strip()[len("name:"):].strip().strip("\"'") == name:
                    return column, step
    raise AssertionError(f"no step named {name!r}")


def step_script(text: str, name: str) -> str:
    """The `run:` script of the step with that `name:`."""
    column, step = _step_lines(text, name)
    for key_column, script in _runs("\n".join(step)):
        if key_column == column and script.strip():
            return script
    raise AssertionError(f"step {name!r} has no run script")


def step_mapping(text, name, key):
    """The flat mapping under `key:` of the named step."""
    column, step = _step_lines(text, name)
    for i, line in enumerate(step):
        if _indent(line) == column and line.strip() == f"{key}:":
            entries = (entry.strip() for entry in _body(step, i + 1, column))
            return dict(
                tuple(part.strip() for part in entry.split(":", 1))
                for entry in entries
                if entry and not entry.startswith("#")
            )
    raise AssertionError(f"step {name!r} has no {key!r} mapping")


SAMPLE = """\
name: sample
env:
  OUTSIDE: ${{ github.ref }}
jobs:
  a:
    steps:
      - run: echo one
      - name: Block
        run: |
          echo two

            echo three
        env:
          AFTER: ${{ github.sha }}
      - name: "Folded"
        run: >-
          echo
          four
      - run: |+
          echo five
        shell: bash
      - name: Empty
        uses: actions/checkout@v4
"""


class ParserTests(unittest.TestCase):
    def test_run_blocks_on_sample(self):
        self.assertEqual(
            run_blocks(SAMPLE),
            ["echo one", "echo two\n\n  echo three\n", "echo four", "echo five\n"],
        )

    def test_step_script_returns_named_step(self):
        self.assertEqual(step_script(SAMPLE, "Block"), "echo two\n\n  echo three\n")
        self.assertEqual(step_script(SAMPLE, "Folded"), "echo four")

    def test_step_script_raises_for_missing_step_or_script(self):
        for name in ("Absent", "Empty"):
            with self.subTest(name=name), self.assertRaises(AssertionError):
                step_script(SAMPLE, name)


class WorkflowTextTests(unittest.TestCase):
    def test_no_expression_in_any_run_script(self):
        files = sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(workflow=path.name):
                blocks = run_blocks(path.read_text(encoding="utf-8"))
                self.assertTrue(blocks)
                for block in blocks:
                    self.assertNotIn("${{", block)

    def test_resolve_tag_env_mapping(self):
        env = step_mapping(RELEASE.read_text(encoding="utf-8"), "Resolve tag", "env")
        self.assertEqual(env.get("EVENT_NAME"), "${{ github.event_name }}")
        self.assertEqual(env.get("INPUT_TAG"), "${{ inputs.tag }}")

    def test_resolve_tag_uses_quoted_variables(self):
        script = step_script(RELEASE.read_text(encoding="utf-8"), "Resolve tag")
        for var in ("EVENT_NAME", "INPUT_TAG"):
            with self.subTest(var=var):
                uses = re.findall(rf"\$\{{?{var}\b\}}?", script)
                quoted = re.findall(rf'"\$\{{?{var}\b\}}?"', script)
                self.assertTrue(uses)
                self.assertEqual(len(uses), len(quoted))

    def test_resolve_tag_keeps_id_and_output(self):
        text = RELEASE.read_text(encoding="utf-8")
        _, step = _step_lines(text, "Resolve tag")
        self.assertIn("id: tag", [line.strip() for line in step])
        self.assertIn("steps.tag.outputs.name", text)

    def test_module_imports_only_standard_library(self):
        tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                names.add((node.module or "").split(".")[0])
        self.assertLessEqual(names, set(sys.stdlib_module_names))


VALID = "v4.5.6"

REFUSED = [
    # listed in the acceptance criteria
    "",
    "1.2.3",
    "v1.2.3 beta",
    "v1.2.3\nname=v9.9.9",
    'v1.2.3"',
    "v1.2.3-$(touch marker)",
    "v1.2.3\n",
    # whole-value matching, no trimming
    " v1.2.3",
    "v1.2.3 ",
    "\nv1.2.3",
    "name=v9.9.9\nv1.2.3",
    "v1.2.3\t",
    "v1.2.3\r",
    # wrong shape
    "main",
    "v1",
    "v1.2",
    "V1.2.3",
    "vv1.2.3",
    "v1.2.x",
    "v1..3",
    "v1.2.3-",
    "v1.2.3.",
    "v1.2.3beta",
    "v1.2.3_rc1",
    "v1.2.3+build.1",
    "v1.2.3-rc/1",
    # shell text stays data
    "v1.2.3'",
    "v1.2.3-`touch marker`",
    "v1.2.3;touch marker",
    "$(touch marker)",
    'v1.2.3"; touch marker; "',
    "*",
    # non-ASCII
    "v1.2.\u0663",
    "v1.2.\uff13",
    "v1.2.3-b\u00e9ta",
]

ACCEPTED = [
    "v1.2.3",
    "v1.2.3-beta.1",
    "v0.0.0",
    "v10.20.300",
    "v1.2.3.4",
    "v1.2.3-rc-1",
    "v1.2.3.RC2",
]


class ResolveTagScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = step_script(RELEASE.read_text(encoding="utf-8"), "Resolve tag")

    def run_step(self, event, input_tag, ref_name, existing=""):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            script = work / "step.sh"
            script.write_text(self.script, encoding="utf-8")
            output = work / "github_output"
            output.write_text(existing, encoding="utf-8")
            result = subprocess.run(
                ["bash", "-e", str(script)],
                cwd=work,
                env={
                    "PATH": os.environ.get("PATH", os.defpath),
                    "EVENT_NAME": event,
                    "INPUT_TAG": input_tag,
                    "GITHUB_REF_NAME": ref_name,
                    "GITHUB_OUTPUT": str(output),
                },
                capture_output=True,
                timeout=60,
            )
            return (
                result.returncode,
                output.read_bytes(),
                (result.stdout + result.stderr).decode("utf-8", "replace"),
                (work / "marker").exists(),
            )

    def paths(self, tag):
        """Both paths; the unused variable holds a different valid tag."""
        return {
            "workflow_dispatch": ("workflow_dispatch", tag, VALID),
            "push": ("push", VALID, tag),
        }

    def test_dispatch_uses_input_tag(self):
        code, output, _, _ = self.run_step("workflow_dispatch", "v1.2.3", "main")
        self.assertEqual((code, output), (0, b"name=v1.2.3\n"))

    def test_push_uses_ref_name(self):
        code, output, _, _ = self.run_step("push", "", "v1.2.3-beta.1")
        self.assertEqual((code, output), (0, b"name=v1.2.3-beta.1\n"))

    def test_other_event_uses_ref_name(self):
        code, output, _, _ = self.run_step("release", VALID, "v1.2.3")
        self.assertEqual((code, output), (0, b"name=v1.2.3\n"))

    def test_accepted_values(self):
        for tag in ACCEPTED:
            # The variable for the other path holds a refused value.
            for event, input_tag, ref in (
                ("workflow_dispatch", tag, "main"),
                ("push", "main", tag),
            ):
                with self.subTest(event=event, tag=tag):
                    code, output, log, _ = self.run_step(event, input_tag, ref)
                    self.assertEqual(code, 0, log)
                    self.assertEqual(output, f"name={tag}\n".encode())

    def test_existing_output_is_preserved(self):
        code, output, _, _ = self.run_step("push", "", "v1.2.3", existing="a=b\n")
        self.assertEqual((code, output), (0, b"a=b\nname=v1.2.3\n"))

    def test_refused_values(self):
        for tag in REFUSED:
            for path, args in self.paths(tag).items():
                with self.subTest(path=path, tag=tag):
                    code, output, log, marker = self.run_step(*args)
                    self.assertNotEqual(code, 0, log)
                    self.assertEqual(output, b"")
                    self.assertIn("v1.2.3", log)
                    self.assertFalse(marker, "tag text was executed")

    def test_refusal_message_for_empty_tag(self):
        for path, args in self.paths("").items():
            with self.subTest(path=path):
                code, _, log, _ = self.run_step(*args)
                self.assertNotEqual(code, 0)
                self.assertIn("v1.2.3", log)

    def test_refusal_does_not_print_the_value(self):
        for path, args in self.paths("zz-refused-value\nzz-second-line").items():
            with self.subTest(path=path):
                code, _, log, _ = self.run_step(*args)
                self.assertNotEqual(code, 0)
                self.assertNotIn("zz-", log)

    def test_refusal_leaves_existing_output_alone(self):
        code, output, _, _ = self.run_step("push", "", "main", existing="a=b\n")
        self.assertNotEqual(code, 0)
        self.assertEqual(output, b"a=b\n")


if __name__ == "__main__":
    unittest.main()
