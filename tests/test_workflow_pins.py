"""Every third-party action in the workflows is pinned to a full commit SHA."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

# The only actions whose version comment may be a branch name.
BRANCH_COMMENTS = {"dtolnay/rust-toolchain": "stable"}

_USES_LINE = re.compile(r"^\s*(?:-\s+)?uses:(.*)$")
_PINNED = re.compile(
    r"(?P<repo>[\w.-]+/[\w.-]+)(?:/[\w./-]+)?@(?P<sha>[0-9a-f]{40}) # (?P<comment>.+)"
)
_VERSION = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")


def _third_party_uses(text):
    """(line number, value) for each `uses:` line naming a third-party action."""
    for number, line in enumerate(text.splitlines(), 1):
        match = _USES_LINE.match(line)
        if not match:
            continue
        value = match.group(1).strip()
        if not value.startswith(("./", "docker://")):
            yield number, value


def pin_problems(workflows: dict[str, str]) -> list[str]:
    """One message per pinning problem in {file name: workflow text}; empty when all is well."""
    problems = []
    first_seen = {}
    for name, text in workflows.items():
        for number, value in _third_party_uses(text):
            where = f"{name}:{number}"
            match = _PINNED.fullmatch(value)
            if not match:
                problems.append(f"{where}: not pinned as OWNER/REPO@SHA # version: {value!r}")
                continue
            repo, sha, comment = match.group("repo", "sha", "comment")
            branch = BRANCH_COMMENTS.get(repo)
            if branch is not None:
                if comment != branch:
                    problems.append(f"{where}: {repo} comment must be {branch!r}, not {comment!r}")
            elif not _VERSION.fullmatch(comment):
                problems.append(f"{where}: {repo} comment is not a full version: {comment!r}")
            # GitHub treats owner and repository names as case-insensitive.
            first_where, first_pin = first_seen.setdefault(repo.lower(), (where, (sha, comment)))
            if first_pin != (sha, comment):
                problems.append(f"{where}: {repo} is pinned differently at {first_where}")
    return problems


class WorkflowPinTests(unittest.TestCase):
    def test_workflows_are_pinned(self):
        files = sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))
        self.assertTrue(files, "no workflow files found")
        workflows = {path.name: path.read_text(encoding="utf-8") for path in files}
        self.assertTrue(
            any(list(_third_party_uses(text)) for text in workflows.values()),
            "no third-party uses: lines found",
        )
        self.assertEqual(pin_problems(workflows), [])


# Sample SHAs are built in code, so this file holds no literal SHA.
SHA_A = "a" * 40
SHA_B = "b" * 40


def _step(value, prefix="- "):
    return f"    steps:\n      {prefix}uses: {value}\n"


class PinProblemsTests(unittest.TestCase):
    def assert_reported(self, value, needle):
        problems = pin_problems({"sample.yml": _step(value)})
        self.assertEqual(len(problems), 1, f"{value!r}: {problems}")
        self.assertIn("sample.yml", problems[0])
        self.assertIn(needle, problems[0])

    def test_accepts_correct_pins_and_skipped_values(self):
        text = (
            _step(f"actions/checkout@{SHA_A} # v4.4.0")
            + _step(f"softprops/action-gh-release@{SHA_B} # v2.6.2", prefix="")
            + _step("./.github/actions/local")
            + _step("docker://alpine:3.20")
            + _step(f"dtolnay/rust-toolchain@{SHA_A} # stable")
        )
        self.assertEqual(pin_problems({"sample.yml": text}), [])

    def test_reports_each_bad_ref_or_comment(self):
        for value in (
            "actions/checkout@v4",
            "actions/checkout@stable",
            f"actions/checkout@{'a' * 39} # v4.4.0",
            f"actions/checkout@{'a' * 41} # v4.4.0",
            f"actions/checkout@{'A' * 40} # v4.4.0",
            f"actions/checkout@{SHA_A}",
            f"actions/checkout@{SHA_A} # v4",
            f"actions/checkout@{SHA_A} # v4.4",
            f"actions/checkout@{SHA_A} # v4.4.0 extra",
            f"actions/checkout@{SHA_A} # stable",
            f"dtolnay/rust-toolchain@{SHA_A} # v1.0.0",
            f"dtolnay/rust-toolchain@{SHA_A} # nightly",
        ):
            with self.subTest(value=value):
                self.assert_reported(value, "actions/checkout" if "checkout" in value else "dtolnay/rust-toolchain")

    def test_reports_unexpected_forms(self):
        for value in (
            f'"actions/checkout@{SHA_A}" # v4.4.0',
            f"'actions/checkout@{SHA_A}' # v4.4.0",
            '"./local"',
            "actions/checkout",
        ):
            with self.subTest(value=value):
                self.assert_reported(value, value)

    def test_finds_bare_uses_form(self):
        problems = pin_problems({"sample.yml": _step("actions/checkout@v4", prefix="")})
        self.assertEqual(len(problems), 1, problems)

    def test_ignores_commented_out_lines(self):
        text = "      # - uses: actions/checkout@v4\n      #uses: actions/checkout@v4\n"
        self.assertEqual(pin_problems({"sample.yml": text}), [])

    def test_reports_inconsistent_pins(self):
        base = f"actions/checkout@{SHA_A} # v4.4.0"
        for label, other in (
            ("two SHAs", f"actions/checkout@{SHA_B} # v4.4.0"),
            ("two comments", f"actions/checkout@{SHA_A} # v4.3.0"),
        ):
            with self.subTest(label, files=2):
                problems = pin_problems({"one.yml": _step(base), "two.yaml": _step(other)})
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("two.yaml", problems[0])
                self.assertIn("actions/checkout", problems[0])
            with self.subTest(label, files=1):
                problems = pin_problems({"one.yml": _step(base) + _step(other)})
                self.assertEqual(len(problems), 1, problems)

    def test_subfolder_actions_share_their_repo_pin(self):
        restore = _step(f"actions/cache/restore@{SHA_A} # v4.2.0")
        same = _step(f"actions/cache/save@{SHA_A} # v4.2.0")
        other = _step(f"actions/cache/save@{SHA_B} # v4.2.0")
        self.assertEqual(pin_problems({"sample.yml": restore + same}), [])
        self.assertEqual(len(pin_problems({"sample.yml": restore + other})), 1)


if __name__ == "__main__":
    unittest.main()
