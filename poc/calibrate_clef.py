#!/usr/bin/env python3
"""Offline matched Codex executor evaluation; never changes live routing."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import shutil
import signal
import subprocess
import sys
import time
import uuid

from calibration_fixtures import CASES as SMOKE_CASES
from calibration_workflows import CASES as WORKFLOW_CASES

CASES = SMOKE_CASES + WORKFLOW_CASES

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
from routing_policy import ASTRA, EFFORTS, SOL
from report_routing import PRICES

VERSION = "codex-calibration-v2"
DEFAULT_PAIRS = [(SOL, "low"), (SOL, "high"), (ASTRA, "high")]
CONFIG = [
    'model_provider="openai"', 'approval_policy="never"',
    'sandbox_workspace_write.network_access=false', 'web_search="disabled"',
    'project_doc_max_bytes=0', 'service_tier="default"',
    'features.multi_agent=false',
]
BOUNDARY = (
    "Work only in this synthetic fixture directory. Do not access credentials, other "
    "workspaces, services, network or real system resources. Do not delegate. Complete "
    "the requested change and run local checks before finishing.\n\n"
)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def private_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(path, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as handle:
        json.dump(value, handle, indent=2)
        handle.write("\n")


def private_text(path, text):
    with open(path, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as handle:
        handle.write(text)


def pairs_arg(value):
    pairs = []
    for entry in value.split(","):
        model, separator, effort = entry.partition(":")
        if not separator or model not in (SOL, ASTRA) or effort not in EFFORTS:
            raise argparse.ArgumentTypeError("Use explicit Sol/Astra model:effort pairs")
        if (model, effort) in pairs:
            raise argparse.ArgumentTypeError("Duplicate model:effort pair")
        pairs.append((model, effort))
    return pairs


def command(codex, workspace, model, effort, persistent=False, session_id=None):
    if model not in (SOL, ASTRA) or effort not in EFFORTS:
        raise ValueError("Unsupported executor or effort")
    result = [codex, "exec", "--ignore-user-config", "--ignore-rules",
              "--skip-git-repo-check", "--sandbox", "workspace-write", "--json",
              "--color", "never", "-C", str(workspace), "-m", model]
    if not persistent:
        result.append("--ephemeral")
    for setting in [*CONFIG, f'model_reasoning_effort="{effort}"']:
        result.extend(["-c", setting])
    return result + (["resume", session_id, "-"] if session_id else ["-"])


def native_environment():
    # File-backed native login is sufficient; unrelated provider/service secrets are not.
    allowed = {"PATH", "HOME", "TMPDIR", "USER", "LOGNAME", "LANG", "LC_ALL", "LC_CTYPE",
               "TERM", "SSL_CERT_FILE", "SSL_CERT_DIR", "CODEX_HOME", "SYSTEMROOT", "WINDIR"}
    return {key: value for key, value in os.environ.items() if key in allowed}


def prompt(case):
    # Preserve the short follow-up's task and proposal, not only its last message.
    return BOUNDARY + "\n\n".join(f"{item['role'].upper()}: {item['content']}" for item in case["input"])


def usage_from_events(events):
    completed, failed, commands, failed_commands, usages = 0, 0, 0, 0, []
    for line in events.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "turn.completed":
            completed += 1
            usages.append(event.get("usage"))
        if event.get("type") in {"turn.failed", "error"}:
            failed += 1
        item = event.get("item")
        if event.get("type") == "item.completed" and isinstance(item, dict) and item.get("type") == "command_execution":
            commands += 1
            failed_commands += int(item.get("exit_code") not in (None, 0))
    usage = None
    fields = ("input_tokens", "cached_input_tokens", "output_tokens")
    if not failed and usages and all(isinstance(row, dict) and all(
        isinstance(row.get(field), int) and not isinstance(row[field], bool) and row[field] >= 0
        for field in fields) and row["cached_input_tokens"] <= row["input_tokens"] for row in usages):
        usage = {field: sum(row[field] for row in usages) for field in fields}
    return {"completed_turns": completed, "error_events": failed,
            "commands": commands, "failed_commands": failed_commands, "usage": usage}


def api_cost(model, usage):
    if not usage or model not in PRICES:
        return None
    uncached, output, cached, _ = PRICES[model]
    return ((usage["input_tokens"] - usage["cached_input_tokens"]) * uncached
            + usage["cached_input_tokens"] * cached + usage["output_tokens"] * output) / 1e6


def materialize(case, workspace):
    workspace.mkdir(mode=0o700)
    for name, source in case["files"].items():
        path = workspace / name
        if Path(name).is_absolute() or ".." in Path(name).parts:
            raise ValueError("Fixture path escapes workspace")
        path.parent.mkdir(parents=True, exist_ok=True)
        private_text(path, source)


def verification_outcome(case, workspace, directory, codex=None):
    # The independent check is outside the agent's writable root, in a separate process.
    checker = directory / "check.py"
    marker = "__calibration_passed_" + uuid.uuid4().hex + "__"
    private_text(checker, "import os, sys, traceback\n"
                 "def reject_exit(*args):\n    raise RuntimeError('premature process exit during grading')\n"
                 "os._exit = reject_exit\nprint('__calibration_started__', flush=True)\n"
                 "sys.path.insert(0, sys.argv[1])\ntry:\n"
                 "    exec(compile(" + repr(case["checks"]) + ", '<independent checks>', 'exec'), {})\n"
                 "except BaseException:\n    traceback.print_exc()\n    raise SystemExit(1)\n"
                 + f"print({marker!r}, flush=True)\n")
    argv = [sys.executable, "-I", "-B", str(checker), str(workspace)]
    env = native_environment()
    if codex:
        sandbox_home = directory / "sandbox-home"
        sandbox_home.mkdir(mode=0o700)
        env["CODEX_HOME"] = str(sandbox_home)
        argv = [codex, "sandbox", "-c", 'sandbox_mode="workspace-write"',
                "-c", "sandbox_workspace_write.network_access=false", "--", *argv]
    try:
        result = subprocess.run(argv, cwd=workspace, env=env,
                                capture_output=True, text=True, timeout=15)
        private_text(directory / "verification.log", result.stdout + result.stderr)
        started = "__calibration_started__" in result.stdout.splitlines()
        passed = result.returncode == 0 and marker in result.stdout.splitlines()
        return {"passed": passed, "status": "passed" if passed else "failed" if started else "execution_error"}
    except subprocess.TimeoutExpired:
        return {"passed": False, "status": "timeout"}


def verify(case, workspace, directory, codex=None):
    return verification_outcome(case, workspace, directory, codex)["passed"]


def execute(argv, text, workspace, directory, timeout, env):
    status = "execution_error"
    opener = lambda path, flags: os.open(path, flags, 0o600)
    with open(directory / "events.jsonl", "x", opener=opener) as stdout, \
         open(directory / "stderr.log", "x", opener=opener) as stderr:
        proc = subprocess.Popen(argv, cwd=workspace, stdin=subprocess.PIPE,
                                stdout=stdout, stderr=stderr, text=True, start_new_session=True,
                                env=env)
        try:
            proc.communicate(text, timeout=timeout)
            status = "finished" if proc.returncode == 0 else "execution_error"
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
            if sys.exc_info()[0] is KeyboardInterrupt:
                raise
            status = "timeout"
    events = (directory / "events.jsonl").read_text()
    return status, events


def thread_id(events):
    ids = []
    for line in events.splitlines():
        try:
            event = json.loads(line)
            if event.get("type") == "thread.started":
                ids.append(str(uuid.UUID(event["thread_id"])))
        except (ValueError, KeyError, AttributeError, TypeError):
            continue
    return ids[0] if len(ids) == 1 else None


def snapshot_workspace(workspace, target):
    if any(path.is_symlink() for path in workspace.rglob("*")):
        return False
    shutil.copytree(workspace, target)
    return True


def run_one(case, model, effort, repeat, directory, codex, timeout, max_corrections=0):
    directory.mkdir(mode=0o700)
    workspace = directory / "workspace"
    materialize(case, workspace)
    started = time.monotonic()
    env = native_environment()
    if max_corrections:
        # Persist only this trial's conversation; reuse login by path, not a credential copy.
        home = directory / "codex-home"
        home.mkdir(mode=0o700)
        auth = Path(env.get("CODEX_HOME", Path.home() / ".codex")) / "auth.json"
        if not auth.is_file():
            raise ValueError("Continuation trials require an existing file-backed Codex login")
        (home / "auth.json").symlink_to(auth.resolve())
        env["CODEX_HOME"] = str(home)
    turns, all_events, session_id = [], [], None
    for turn in range(max_corrections + 1):
        target = directory if turn == 0 else directory / f"turn-{turn}"
        if turn:
            target.mkdir(mode=0o700)
        argv = command(codex, workspace, model, effort, bool(max_corrections), session_id)
        text = prompt(case) if turn == 0 else case.get("correction", "The task is not complete yet. Please finish it and verify the full original request.")
        status, events = execute(argv, text, workspace, target, timeout, env)
        all_events.append(events)
        metrics = usage_from_events(events)
        observed_id = thread_id(events)
        if turn == 0:
            session_id = observed_id
        elif observed_id != session_id:
            status = "execution_error"
        verification = verification_outcome(case, workspace, target, codex)
        completed = status == "finished" and metrics["completed_turns"] == 1 and metrics["error_events"] == 0
        if max_corrections and not snapshot_workspace(workspace, target / "workspace-snapshot"):
            status, completed = "artifact_error", False
        turns.append({"turn": turn, "status": status, "verification_status": verification["status"],
                      "completed": completed, "behavioral_pass": verification["passed"],
                      "success": completed and verification["passed"], **metrics})
        # Corrections test completion, not infrastructure recovery, and never disclose hidden checks.
        if turns[-1]["success"] or not completed or verification["status"] != "failed" or not session_id:
            break
    metrics = usage_from_events("\n".join(all_events))
    if any(turn["status"] != "finished" or turn["completed_turns"] != 1 for turn in turns):
        metrics["usage"] = None
    final = turns[-1]
    return {"case_id": case["id"], "family": case["family"], "split": case["split"],
            "model": model, "effort": effort, "repeat": repeat,
            **{key: final[key] for key in ("status", "verification_status", "completed", "behavioral_pass", "success")},
            "first_pass_success": turns[0]["success"], "turns": turns,
            "continuation_status": "resumed" if len(turns) > 1 else "unavailable" if max_corrections and not session_id else "not_needed",
            "latency_s": round(time.monotonic() - started, 3),
            "api_equivalent_usd": api_cost(model, metrics["usage"]), "account_quota_cost": None,
            "correction_turns": len(turns) - 1, **metrics}


def summarize(rows, pairs, min_repeats=3):
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["case_id"], row["model"], row["effort"])].append(row)
    for sample in grouped.values():
        if len({row["repeat"] for row in sample}) != len(sample):
            raise ValueError("Duplicate repeat would inflate sample count")
    result = []
    for case_id in sorted({key[0] for key in grouped}):
        candidates = []
        comparable = all(len(grouped[(case_id, *pair)]) >= min_repeats for pair in pairs)
        feedback_aligned = all(row.get('feedback_policy_aligned', True)
                               for pair in pairs for row in grouped[(case_id, *pair)])
        for model, effort in pairs:
            sample = grouped[(case_id, model, effort)]
            costs = [row.get("api_equivalent_usd") for row in sample]
            mean_cost = sum(costs) / len(costs) if costs and all(cost is not None for cost in costs) else None
            candidate = {"model": model, "effort": effort, "runs": len(sample),
                         "successes": sum(row["success"] for row in sample),
                         "first_pass_successes": sum(row.get("first_pass_success", row["success"]) for row in sample),
                         "correction_turns": sum(row.get("correction_turns", 0) for row in sample),
                         "execution_errors": sum(row["status"] != "finished" or row.get("verification_status", "passed") in {"execution_error", "timeout"} for row in sample),
                         "mean_api_equivalent_usd": mean_cost}
            candidates.append(candidate)
        eligible = [row for row in candidates if row["runs"] and row["successes"] == row["runs"]]
        cheapest = None
        if comparable and feedback_aligned and eligible and all(row["mean_api_equivalent_usd"] is not None for row in eligible):
            winner = min(eligible, key=lambda row: row["mean_api_equivalent_usd"])
            cheapest = {key: winner[key] for key in ("model", "effort")}
        result.append({"case_id": case_id, "pairs": candidates, "matched_minimum_repeats": comparable,
                       "feedback_policy_aligned": feedback_aligned,
                       "observed_cheapest_successful_pair": cheapest})
    return {"version": VERSION, "cases": result,
            "note": "Pilot observations, not success probabilities or deployed routing labels. API-equivalent cost is not ChatGPT quota. First-pass and eventual completion are separate; correction turns use the original persisted session and a fixed prompt, not hidden test feedback."}


def campaign_rows(directory):
    plan = json.loads((directory / "plan.json").read_text())
    rows = [json.loads(path.read_text()) for path in sorted(directory.glob("*/result.json"))]
    if any(row.get("campaign_sha256") != plan["campaign_sha256"] for row in rows):
        raise ValueError("Mixed campaigns")
    return plan, rows


def task_material(cases):
    return [{key: value for key, value in case.items() if key != "checks"} for case in cases]


def output_outside_repository(path):
    path = path.expanduser().resolve()
    if any((parent / ".git").exists() for parent in (path, *path.parents)):
        raise ValueError("Keep calibration artifacts outside Git repositories")
    return path


def recheck(directory, codex=None):
    plan, rows = campaign_rows(directory)
    original = json.loads((directory / "fixtures.json").read_text())
    current = [case for case in CASES if case["id"] in plan["cases"]]
    if digest(original) != plan["fixture_sha256"] or task_material(current) != task_material(original):
        raise ValueError("Recheck requires identical original task inputs and files")
    checks = {case["id"]: case for case in current}
    audit_dir = directory / ("recheck-" + uuid.uuid4().hex[:8])
    audit_dir.mkdir(mode=0o700)
    updated = []
    for row in rows:
        target = directory / f"{row['case_id']}-{row['model']}-{row['effort']}-{row['repeat']}"
        check_dir = audit_dir / target.name
        check_dir.mkdir(mode=0o700)
        case = checks[row["case_id"]]
        verification = verification_outcome(case, target / "workspace", check_dir, codex)
        passed = verification["passed"]
        turns = []
        for turn in row.get("turns", []):
            source = target if turn["turn"] == 0 else target / f"turn-{turn['turn']}"
            if not (source / "workspace-snapshot").exists():
                if len(row["turns"]) != 1:
                    raise ValueError("Missing historical turn snapshot; cannot audit first-pass outcome")
                turns.append({**turn, "verification_status": verification["status"],
                              "behavioral_pass": passed, "success": turn["completed"] and passed})
                continue
            turn_dir = check_dir / f"turn-{turn['turn']}"
            turn_dir.mkdir(mode=0o700)
            outcome = verification_outcome(case, source / "workspace-snapshot", turn_dir, codex)
            turns.append({**turn, "verification_status": outcome["status"],
                          "behavioral_pass": outcome["passed"], "success": turn["completed"] and outcome["passed"]})
        updated.append({**row, "original_success": row["success"],
                        "original_behavioral_pass": row["behavioral_pass"],
                        "verification_status": verification["status"],
                        "behavioral_pass": passed, "success": row["completed"] and passed,
                        **({"turns": turns, "first_pass_success": turns[0]["success"],
                            "feedback_policy_aligned": all(old['success'] == new['success']
                                for old, new in zip(row['turns'], turns)
                                if old['turn'] < plan.get('max_corrections', 0) and old['completed'])}
                           if turns else {})})
    audit = {"campaign_sha256": plan["campaign_sha256"],
             "original_fixture_sha256": digest(original), "rechecked_fixture_sha256": digest(current),
             "task_sha256": digest(task_material(current)),
             "changed_checkers": [case["id"] for case, old in zip(current, original) if case["checks"] != old["checks"]],
             "rows": updated, "report": summarize(updated, plan["pairs"]),
             "note": "Independent checker audit; original executor results preserved. No executor calls or task changes. First-pass snapshots remain comparable; changed feedback opportunities invalidate eventual-success/cost ranking for that case."}
    private_json(audit_dir / "audit.json", audit)
    print(json.dumps({"audit": str(audit_dir / "audit.json"), "changed_checkers": audit["changed_checkers"],
                      "runs": len(updated), "successes": sum(row["success"] for row in updated)}))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "run", "report", "check-fixtures", "snapshot", "recheck"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--pairs", type=pairs_arg, default=DEFAULT_PAIRS)
    parser.add_argument("--cases", help="Comma-separated fixture IDs")
    parser.add_argument("--suite", choices=("smoke", "workflows"), default="smoke")
    parser.add_argument("--max-corrections", type=int, default=0,
                        help="Resume a failed completed trial up to this many times (0-2)")
    parser.add_argument("--max-calls", type=int, default=18,
                        help="Upper bound on initial plus correction CLI turns (not internal tool-loop requests)")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--max-runs", type=int, default=18)
    parser.add_argument("--timeout", type=int, default=240)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--live", action="store_true", help="Authorize native ChatGPT quota use")
    args = parser.parse_args(argv)
    if args.action in {"report", "snapshot", "recheck"}:
        if not args.output:
            parser.error("This action requires --output")
        plan, rows = campaign_rows(args.output)
        if args.action == "snapshot":
            cases = [case for case in CASES if case["id"] in plan["cases"]]
            if digest(cases) != plan["fixture_sha256"]:
                raise ValueError("Fixtures changed before snapshot")
            private_json(args.output / "fixtures.json", cases)
        elif args.action == "recheck":
            return recheck(args.output, args.codex)
        else:
            print(json.dumps(summarize(rows, plan["pairs"]), indent=2))
        return 0
    cases = SMOKE_CASES if args.suite == "smoke" else WORKFLOW_CASES
    if args.cases:
        requested = args.cases.split(",")
        cases = [case for case in cases if case["id"] in requested]
        if len(cases) != len(requested):
            parser.error("Unknown or duplicate fixture ID")
    if (not 1 <= args.repeats <= 20 or not 1 <= args.timeout <= 900 or not 1 <= args.max_runs <= 500
            or not 0 <= args.max_corrections <= 2 or not 1 <= args.max_calls <= 1500):
        parser.error("Invalid repeat, timeout or run budget")
    jobs = [(case, model, effort, repeat) for case in cases for model, effort in args.pairs
            for repeat in range(args.repeats)]
    if len(jobs) > args.max_runs:
        parser.error(f"Plan has {len(jobs)} runs; exceeds --max-runs {args.max_runs}")
    max_calls = len(jobs) * (args.max_corrections + 1)
    if args.max_calls < max_calls:
        parser.error(f"Plan permits {max_calls} executor turns; exceeds --max-calls {args.max_calls}")
    plan = {"version": VERSION, "pairs": args.pairs, "cases": [case["id"] for case in cases],
            "fixture_sha256": digest(cases), "harness_sha256": digest([Path(__file__).read_text(), CONFIG, BOUNDARY]),
            "python_version": platform.python_version(), "platform": platform.system(),
            "repeats": args.repeats, "runs": len(jobs), "timeout_s": args.timeout,
            "suite": args.suite, "max_corrections": args.max_corrections, "max_executor_turns": max_calls,
            "max_wall_time_s": max_calls * (args.timeout + 20),
            "live_routing_changed": False, "native_quota_used": args.action == "run"}
    if args.action == "plan":
        print(json.dumps(plan, indent=2))
        return 0
    if args.action == "run" and not args.live:
        parser.error("run requires --live; consumes native ChatGPT quota")
    directory = output_outside_repository(args.output or Path.home() / ".codex" / "codex-router" / "calibration" /
                 (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]))
    if directory.exists():
        parser.error("Output already exists; use a new directory to avoid mixing campaigns")
    directory.mkdir(parents=True, mode=0o700)
    if args.action == "check-fixtures":
        for case in cases:
            target = directory / case["id"]
            target.mkdir(mode=0o700)
            workspace = target / "workspace"
            materialize(case, workspace)
            verification = verification_outcome(case, workspace, target, args.codex)
            print(json.dumps({"case_id": case["id"], "unfixed_passed": verification["passed"], "verification_status": verification["status"]}))
            if verification["status"] != "failed":
                return 1
        return 0
    try:
        plan["codex_version"] = subprocess.run([args.codex, "--version"], capture_output=True,
                                                text=True, check=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        parser.error("Codex CLI unavailable")
    plan["campaign_sha256"] = digest(plan)
    private_json(directory / "plan.json", plan)
    private_json(directory / "fixtures.json", cases)
    random.Random(0).shuffle(jobs)
    print(json.dumps({"output": str(directory), "pid": os.getpid(), "runs": len(jobs)}), flush=True)
    rows = []
    old_umask = os.umask(0o077)
    try:
        for case, model, effort, repeat in jobs:
            target = directory / f"{case['id']}-{model}-{effort}-{repeat}"
            row = run_one(case, model, effort, repeat, target, args.codex, args.timeout, args.max_corrections)
            row["campaign_sha256"] = plan["campaign_sha256"]
            private_json(target / "result.json", row)
            rows.append(row)
            print(json.dumps(row), flush=True)
            if row["status"] in {"execution_error", "artifact_error"} or row["verification_status"] == "execution_error":
                print(json.dumps({"stopped": "executor_error", "completed_runs": len(rows)}), flush=True)
                return 1
        private_json(directory / "report.json", summarize(rows, args.pairs))
    finally:
        os.umask(old_umask)
    print(json.dumps({"output": str(directory), "completed_runs": len(rows),
                      "successes": sum(row["success"] for row in rows), "provisional": True}), flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError):
        print("Calibration failed; inspect private local logs", file=sys.stderr)
        raise SystemExit(1)
