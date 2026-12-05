"""Behavior of ci/test_select.py against the real path map.

Run: python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ci.test_select import KNOWN_JOBS, load_map, select_jobs  # noqa: E402

MAP = ROOT / "ci" / "test-select.toml"
WF = ROOT / ".github" / "workflows" / "test.yml"


@unittest.skipIf(sys.version_info < (3, 11), "the map reader needs tomllib (3.11+)")
class PathMap(unittest.TestCase):
    def setUp(self):
        self.rules, self.jobs = load_map(MAP)

    def test_known_jobs_match_the_map(self):
        self.assertEqual(set(self.jobs), set(KNOWN_JOBS))

    def test_readme_license_and_gitignore_select_nothing(self):
        paths = ["README.md", "LICENSE", ".gitignore"]
        self.assertEqual(select_jobs(paths, self.rules), set())

    def test_code_tests_ci_and_workflows_select_the_tests(self):
        for path in (
            "relay.py",
            "notify_on_exit.py",
            "demo.py",
            "tests/test_relay.py",
            "ci/test-select.toml",
            ".github/workflows/test.yml",
        ):
            self.assertEqual(select_jobs([path], self.rules), {"test"}, path)


class JobLevelSkips(unittest.TestCase):
    def test_test_job_skips_at_the_job_and_fails_closed(self):
        text = WF.read_text(encoding="utf-8")
        self.assertIn("needs.select.outputs.test == 'true'", text)
        self.assertIn("needs.select.result != 'success'", text)


if __name__ == "__main__":
    unittest.main()
