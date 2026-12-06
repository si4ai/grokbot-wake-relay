# Copy of si4ai/.github tools/gate_plan.py (card 1485, PR #30 there). Replace it with
# the shared copy at the next pin bump after that stack merges.
"""One CI workflow, one gate: plan the jobs in select, judge them in ci_gate.

The code is shared; each caller keeps only its job lists in ci/gate.toml
(read from --root, default the current directory). A caller's CI checks
this repo out at its pin and runs:

    python3 ci/gate_plan.py plan                      # in the select job
    python3 ci/gate_plan.py judge                     # in the ci_gate job

plan: turns the path-selected flags (env SELECTED, a JSON object of
job -> "true") plus the fixed event rules in ci/gate.toml into the list of
jobs that must run for this commit. Every job in ci.yml runs only when it
is in the plan.

judge: runs in the ci_gate job (needs: every job, if: always()). It is
red unless select succeeded, every planned job is success, and every job
not in the plan is skipped. A crashed select, a cancelled job, a failed
job, or a job that ran without being planned is red.

ci/gate.toml keys (all optional):

    always = ["job", ...]            # planned on every event
    flagged = ["job", ...]           # planned when its select flag is true
    event_jobs.pull_request = [...]  # planned when EVENT_NAME is that event
    flag_events.<job>.only = [...]   # flag true and EVENT_NAME in the list
    flag_events.<job>.not = [...]    # flag true and EVENT_NAME not in the list
    into_main = [...]                # planned on a pull request or merge group whose base is main
                                     # (PR_BASE_REF, MQ_BASE_REF)
    [fold]                           # one job planned on a fold, or on its flag
    job = "validator_checks"
    flag = "config_tamper"
    base = "main"                    # PR_BASE_REF
    head_prefix = "release/"         # PR_HEAD_REF starts with this
"""
from __future__ import annotations

import json
import os
import sys
import tomllib
from pathlib import Path

CONFIG_REL = "ci/gate.toml"


def load_config(root: Path) -> dict:
    """The caller's ci/gate.toml; a missing file is an empty config, a bad one raises."""
    path = root / CONFIG_REL
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    return tomllib.loads(raw.decode("utf-8"))


def _ref(ref: str) -> str:
    ref = (ref or "").strip()
    return ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref


def plan(flags: dict[str, str], env: dict[str, str], cfg: dict) -> list[str]:
    on = {k for k, v in flags.items() if str(v).lower() == "true"}
    event = env.get("EVENT_NAME", "")
    jobs = set(cfg.get("always", ()))
    jobs |= {j for j in cfg.get("flagged", ()) if j in on}
    for job, rule in (cfg.get("flag_events") or {}).items():
        if job not in on:
            continue
        only, never = rule.get("only"), rule.get("not")
        if (only is None or event in only) and (never is None or event not in never):
            jobs.add(job)
    jobs |= set((cfg.get("event_jobs") or {}).get(event, ()))
    base = env.get("PR_BASE_REF", "") if event == "pull_request" else env.get("MQ_BASE_REF", "") if event == "merge_group" else ""
    if _ref(base) == "main":
        jobs |= set(cfg.get("into_main", ()))
    fold = cfg.get("fold")
    if fold:
        on_fold = (
            event == "pull_request"
            and _ref(env.get("PR_BASE_REF", "")) == fold.get("base", "main")
            and _ref(env.get("PR_HEAD_REF", "")).startswith(fold.get("head_prefix", "release/"))
        )
        if fold.get("flag") in on or on_fold:
            jobs.add(fold["job"])
    return sorted(jobs)


def judge(needs: dict, planned: list[str] | None) -> list[str]:
    """Return the reasons the gate is red; empty means green."""
    probs = []
    sel = (needs.get("select") or {}).get("result")
    if sel != "success":
        probs.append(f"select is {sel}, not success")
    if planned is None:
        probs.append("select produced no plan")
        planned = []
    for job in planned:
        if job not in needs:
            probs.append(f"{job} is planned but ci_gate does not need it")
    for job, info in sorted(needs.items()):
        if job == "select":
            continue
        got = (info or {}).get("result")
        want = "success" if job in planned else "skipped"
        if got != want:
            probs.append(f"{job} is {got}, expected {want}")
    return probs


def main(argv: list[str]) -> int:
    args = argv[1:]
    root = Path(".")
    if "--root" in args:
        i = args.index("--root")
        try:
            root = Path(args[i + 1])
        except IndexError:
            print("usage: gate_plan.py [--root DIR] plan|judge", file=sys.stderr)
            return 2
        del args[i:i + 2]
    cmd = args[0] if args else ""
    if cmd == "plan":
        flags = json.loads(os.environ.get("SELECTED") or "{}")
        jobs = plan(flags, dict(os.environ), load_config(root))
        line = "plan=" + json.dumps(jobs, separators=(",", ":"))
        print(line)
        out = os.environ.get("GITHUB_OUTPUT", "")
        if out:
            with open(out, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(line + "\n")
        return 0
    if cmd == "judge":
        needs = json.loads(os.environ.get("NEEDS") or "{}")
        raw = os.environ.get("PLAN") or ""
        try:
            planned = json.loads(raw) if raw else None
        except ValueError:
            planned = None
        probs = judge(needs, planned)
        print("plan:", raw or "(none)")
        for job, info in sorted(needs.items()):
            print(f"  {job}: {(info or {}).get('result')}")
        for p in probs:
            print("::error::" + p)
        print("ci_gate:", "RED" if probs else "GREEN")
        return 1 if probs else 0
    print("usage: gate_plan.py [--root DIR] plan|judge", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
