"""The test.yml plan and gate: which jobs each event plans, and what ci_gate judges."""
from __future__ import annotations

import importlib.util
import re
import unittest
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10: the gate itself runs on the runner's python3
    raise unittest.SkipTest("tomllib needs Python 3.11 or newer")

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("gate_plan", ROOT / "ci" / "gate_plan.py")
gate_plan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate_plan)

CFG = tomllib.loads((ROOT / "ci" / "gate.toml").read_text(encoding="utf-8"))
WF = (ROOT / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")


def plan(event: str, flags: dict | None = None, base: str = "", mq_base: str = "") -> set[str]:
    env = {"EVENT_NAME": event, "PR_BASE_REF": base, "MQ_BASE_REF": mq_base}
    return set(gate_plan.plan(flags or {}, env, CFG))


class Plan(unittest.TestCase):
    def test_selected_pull_request_into_main_plans_both(self):
        self.assertEqual(plan("pull_request", {"test": "true"}, base="main"), {"test", "test_windows"})

    def test_docs_only_pull_request_plans_nothing_into_a_release_branch(self):
        self.assertEqual(plan("pull_request", {"test": "false"}, base="release/1"), set())

    def test_queue_and_push(self):
        self.assertEqual(plan("merge_group", {"test": "true"}, mq_base="refs/heads/main"), {"test", "test_windows"})
        self.assertEqual(plan("merge_group", {"test": "true"}, mq_base="refs/heads/release/1"), {"test"})
        self.assertEqual(plan("push", {"test": "true"}), {"test"})

    def test_judge(self):
        ok = {"select": {"result": "success"}, "test": {"result": "success"}, "test_windows": {"result": "skipped"}}
        self.assertEqual(gate_plan.judge(ok, ["test"]), [])
        self.assertTrue(gate_plan.judge({**ok, "test": {"result": "failure"}}, ["test"]))
        self.assertTrue(gate_plan.judge({**ok, "test": {"result": "cancelled"}}, ["test"]))
        self.assertTrue(gate_plan.judge({**ok, "select": {"result": "failure"}}, None))
        self.assertTrue(gate_plan.judge({**ok, "test_windows": {"result": "success"}}, ["test"]))


class Workflow(unittest.TestCase):
    def test_ci_gate_needs_every_other_job(self):
        jobs = set(re.findall(r"^  ([a-z_]+):$", WF.split("\njobs:\n", 1)[1], re.M))
        gate = WF.split("\n  ci_gate:\n", 1)[1]
        needs = set(re.findall(r"^      - ([a-z_]+)$", gate.split("if:")[0], re.M))
        self.assertEqual(needs, jobs - {"ci_gate"})
        self.assertIn("if: always()", gate)

    def test_every_job_is_in_the_config(self):
        named = set(CFG["flagged"]) | set(CFG["into_main"])
        self.assertEqual(named, {"test", "test_windows"})


if __name__ == "__main__":
    unittest.main()
