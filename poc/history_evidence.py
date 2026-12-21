"""Read Codex activity locally. Emit pseudonymous turn metadata, never transcripts."""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import statistics
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import adaptive_feedback as feedback

ACTIVE = ("gpt-6.2-sol", "gpt-6.3-astra")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
USER_TRIGGERS = ("composer", "remote_android", "remote_ios", "edit_user_message", "user")
TOOL_NAMES = ("exec", "exec_command", "functions.exec", "functions.exec_command", "shell_command")
CHECK_RUN = re.compile(r"pytest|unittest|test|lint|smoke|typecheck|ruff|mypy|pyright|tsc|flake8|black|prettier", re.I)
EMPTY = re.compile(r"no tests ran|Ran 0 tests|collected 0 items|^# tests 0\b", re.M | re.I)
# Require a runner summary rather than generic prose about success.
SUITE = re.compile(r"^Ran [1-9]\d* tests? in [\d.]+s\s*\n(?:OK\b|FAILED\b)"
                   r"|^=*\s*(?:\d+ \w+, )*[1-9]\d* (?:passed|failed|errors?)\b[^\n]* in [\d.]+s"
                   r"|^test result: (?:ok|FAILED)\. \d+ passed; \d+ failed"
                   r"|^# tests [1-9]\d*\s*$", re.M)
BAD = re.compile(r"^FAILED(?:\b|\()|\b[1-9]\d* (?:failed|errors?)\b|^# fail [1-9]\d*|^test result: FAILED", re.M)
GOOD = re.compile(r"^OK\b|\b[1-9]\d* passed\b|^# pass [1-9]\d*", re.M)


def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("Missing timestamp")
    point = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if point.tzinfo is None:
        raise ValueError("Use timestamps with an explicit time zone")
    return point.astimezone(timezone.utc)


def tag(salt, value):
    return hashlib.blake2b(value.encode(), key=salt, digest_size=16).hexdigest()


def model(value):
    if value in ACTIVE or value in ("jev/auto", "jev/auto-local"):
        return value
    if isinstance(value, str) and re.fullmatch(r"gpt-\d{1,2}(?:\.\d{1,2})?-(?:astra|sol|luna)", value):
        return value
    return "other"


@contextmanager
def opened(path):
    if path.suffix != ".zst":
        with path.open("rb") as stream:
            yield stream
        return
    try:
        from compression import zstd
    except ImportError:
        if not shutil.which("zstd"):
            raise RuntimeError("Compressed sessions require zstd or Python 3.14+")
        with subprocess.Popen(["zstd", "-dcq", "--", str(path)], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as proc:
            try:
                yield proc.stdout
                # Non-user sessions return after the header. Do not wait on a full pipe.
                if not proc.stdout.read(1) and proc.wait():
                    raise OSError("Archive decompression failed")
            finally:
                if proc.poll() is None:
                    proc.terminate()
    else:
        try:
            with zstd.open(path, "rb") as stream:
                yield stream
        except zstd.ZstdError as exc:
            raise OSError("Archive decompression failed") from exc


def check(call, output, cwd, salt):
    """Return evidence only for an identified command. Treat script status as separate."""
    cmd, wrapped = feedback._command(call)
    if not cmd or not CHECK_RUN.search(cmd) or not cwd:
        return None
    # Normalize Python flags before -m without treating arbitrary quoted text as a command.
    normalized = re.sub(r"(\bpython[0-9.]*)\s+(?:-[BIuq]\s+)+-m ", r"\1 -m ", cmd)
    kinds, direct = feedback._check(normalized.replace("\n", " ; "))
    if len(kinds) != 1:
        return None
    parts = [x.get("text") for x in output if isinstance(x, dict)] if isinstance(output, list) else [output]
    matches = []
    for part in parts:
        text, code, structured = feedback._output(part, nested=wrapped)
        if feedback.INFRA.search(text) or EMPTY.search(text) or code in (124, 126, 127, 130, 137, 143):
            continue
        fail, passed = bool(BAD.search(text)), bool(GOOD.search(text))
        if direct and code is not None and (structured or not wrapped) and "\n" not in cmd:
            matches.append(("exit", "fail" if code or fail else "pass"))
        elif kinds == ["test"] and SUITE.search(text) and (fail or passed):
            matches.append(("summary", "fail" if fail else "pass"))
    if len(matches) != 1:
        return None
    # Preserve workdir, shell and arguments, including opaque wrappers. Never run them.
    name = call.get("name", "")
    raw = call.get("arguments", call.get("input"))
    signature = tag(salt, json.dumps([cwd, name, raw], sort_keys=True))
    return [signature, kinds[0], *matches[0]]


def user_source(meta):
    return (meta.get("source") in ("vscode", "cli") and meta.get("thread_source") in (None, "user")
            and meta.get("originator") != "codex_exec" and not meta.get("parent_thread_id")
            and not meta.get("forked_from_id"))


def scan_file(path, since, until, salt, diag):
    """A turn must have its own start, user message, stable settings and completion."""
    thread = cur = None
    pending = {}
    checks = []
    seen = set()
    completed = None
    with opened(path) as stream:
        for line in stream:
            head = line[:250]
            if not any(k in head for k in (b'"session_meta"', b'"task_started"', b'"turn_context"',
                    b'"task_complete"', b'"turn_aborted"', b'"token_usage_record"', b'"response_item"')):
                continue
            if b'"response_item"' in head:
                if cur is None or not any(k in head for k in (b'"message"', b'"function_call"',
                        b'"custom_tool_call"', b'"function_call_output"', b'"custom_tool_call_output"')):
                    continue
                if b'"message"' in head and b'"user"' not in head:
                    continue
            try:
                record = json.loads(line)
                kind, p = record["type"], record["payload"]
                if not isinstance(p, dict):
                    continue
                ty = p.get("type")
            except (ValueError, KeyError, TypeError):
                diag["malformed"] += 1
                # An unreadable event could hide a turn boundary or a settings change.
                cur = completed = None
                continue
            if kind == "session_meta":
                if not thread:
                    if not user_source(p) or not isinstance(p.get("id"), str) or not p["id"]:
                        diag["non_user_files"] += 1
                        return
                    thread = tag(salt, p["id"])
                    diag["user_files"] += 1
                continue
            if kind == "event_msg" and ty == "task_started":
                cur = None
                # Resume files can reuse ordinals. Never link across a file or skipped turn.
                previous, completed = completed, None
                pending.clear()
                checks = []
                seen.clear()
                at = timestamp(record.get("timestamp"))
                if not thread or not since <= at < until or not isinstance(p.get("turn_id"), str):
                    continue
                diag["starts"] += 1
                a = p.get("turn_attribution") or {}
                if not isinstance(a, dict):
                    diag["non_user_triggers"] += 1
                    continue
                trigger = a.get("turn_trigger")
                if a.get("parent_turn_id") or (trigger and trigger not in USER_TRIGGERS):
                    diag["non_user_triggers"] += 1
                    continue
                cur = p["turn_id"]
                user = False
                settings, observed = set(), set()
                cwd = ""
                latest = None
                continue
            if not cur:
                continue
            if kind == "turn_context" and p.get("turn_id") == cur:
                effort = p.get("effort")
                settings.add((model(p.get("model")), effort if effort in EFFORTS else "unknown"))
                cwd = p.get("cwd") or ""
            elif kind == "token_usage_record" and p.get("turn_id") == cur:
                if p.get("model"):
                    observed.add(model(p["model"]))
                usage = p.get("turn_token_usage")
                if isinstance(usage, dict):
                    count = usage.get("output_tokens")
                    if type(count) is int and count >= 0:
                        latest = count
            elif kind == "response_item":
                if ty == "message" and p.get("role") == "user":
                    user = True
                cid = p.get("call_id")
                if not isinstance(cid, str) or cid in seen:
                    continue
                if ty in feedback.TOOL_CALLS and p.get("name") in TOOL_NAMES:
                    data = p.get("arguments", p.get("input"))
                    if isinstance(data, str) and len(data) < feedback.MAX_TEXT and CHECK_RUN.search(data):
                        pending[cid] = p
                if ty in feedback.TOOL_OUTPUTS and cid in pending:
                    seen.add(cid)
                    result = check(pending.pop(cid), p.get("output"), cwd, salt)
                    if result:
                        checks.append(result)
            elif kind == "event_msg" and ty in ("task_complete", "turn_aborted"):
                if p.get("turn_id", cur) != cur:
                    continue
                if ty == "turn_aborted":
                    diag["aborted"] += 1
                elif timestamp(record.get("timestamp")) >= until:
                    diag["outside_end"] += 1
                elif not user:
                    diag["no_user_message"] += 1
                elif len(settings) != 1:
                    diag["missing_or_mixed_settings"] += 1
                else:
                    selected, effort = next(iter(settings))
                    evidence = ("missing" if not observed else
                                "consistent" if observed == {selected} else "mismatch")
                    completed = tag(salt, cur)
                    yield {"thread": thread, "turn": completed, "day": at.date().isoformat(),
                           "previous": previous, "model": selected, "effort": effort, "usage_model": evidence,
                           "output_tokens": latest, "checks": checks}
                cur = None


def scan(home, since, until, salt):
    if len(salt) != 32 or since >= until:
        raise ValueError("Use a 32-byte random salt and a nonempty UTC interval")
    diag = Counter()
    records = []
    for name in ("sessions", "archived_sessions"):
        for path in sorted((home / name).rglob("*.jsonl*")):
            if path.is_symlink() or not path.is_file() or not path.name.endswith((".jsonl", ".jsonl.zst")):
                continue
            try:
                if path.stat().st_mtime < since.timestamp():
                    continue
                diag["files"] += 1
                if path.suffix == ".zst":
                    diag["compressed"] += 1
                records.extend(list(scan_file(path, since, until, salt, diag)))
            except (OSError, EOFError, ValueError):
                diag["unreadable"] += 1
    return {"since": since.isoformat(), "until": until.isoformat(), "scope": tag(salt, "history-v2"),
            "diagnostics": dict(diag), "turns": records}


def summarize(snapshots):
    """Separate setting frequency, within-chat changes and repeatable check evidence."""
    if len({(s["since"], s["until"], s["scope"]) for s in snapshots}) != 1:
        raise ValueError("All inputs must share a scan interval, format and random salt")
    unique, conflicts = {}, set()
    duplicates = 0
    for snapshot in snapshots:
        for row in snapshot["turns"]:
            key = row["turn"]
            if key in unique:
                duplicates += 1
                if row != unique[key]:
                    conflicts.add(key)
            else:
                unique[key] = row
    for key in conflicts:
        del unique[key]

    current = {}
    excluded = Counter()
    for key, row in unique.items():
        if row["model"] not in ACTIVE:
            excluded["auto" if row["model"].startswith("jev/") else "other_models"] += 1
        elif row["effort"] not in EFFORTS or row["usage_model"] == "mismatch":
            excluded["ambiguous"] += 1
        else:
            current[key] = row

    settings, changes, pairs = {}, Counter(), Counter()
    transitions = {key: {"pairs": 0, "both_checked": 0}
                   for key in ("unchanged", "effort_change", "model_change")}
    thread_settings = defaultdict(set)
    for model_id in ACTIVE:
        cohort = [r for r in current.values() if r["model"] == model_id]
        settings[model_id] = {
            "turns": len(cohort), "threads": len({r["thread"] for r in cohort}),
            "usage_model": dict(Counter(r["usage_model"] for r in cohort)), "efforts": {},
        }
        for effort in EFFORTS:
            group = [r for r in cohort if r["effort"] == effort]
            usage = [r["output_tokens"] for r in group if r["output_tokens"] is not None]
            settings[model_id]["efforts"][effort] = {
                "turns": len(group), "threads": len({r["thread"] for r in group}),
                "with_checks": sum(bool(r["checks"]) for r in group),
                "checks": dict(Counter(c[-1] for r in group for c in r["checks"])),
                "usage_turns": len(usage),
                "median_output_tokens": statistics.median(usage) if usage else None,
            }
    for row in current.values():
        thread_settings[row["thread"]].add((row["model"], row["effort"]))
        prev = current.get(row["previous"])
        if not prev or prev["thread"] != row["thread"] or prev["turn"] == row["turn"]:
            continue
        switch = ("model_change" if row["model"] != prev["model"] else
                  "effort_change" if row["effort"] != prev["effort"] else "unchanged")
        transitions[switch]["pairs"] += 1
        if prev["checks"] and row["checks"]:
            transitions[switch]["both_checked"] += 1
        if switch != "unchanged":
            changes[f'{prev["model"]} {prev["effort"]} -> {row["model"]} {row["effort"]}'] += 1
        # Compare only the last result before the boundary and the first after.
        before = {c[0]: c[-1] for c in prev["checks"]}
        after = {c[0]: c[-1] for c in reversed(row["checks"])}
        for sig in before.keys() & after.keys():
            pairs[f"{switch} {before[sig]} -> {after[sig]}"] += 1
    return {
        "since": snapshots[0]["since"], "until": snapshots[0]["until"],
        "scans": [s["diagnostics"] for s in snapshots],
        "duplicate_rows": duplicates, "conflicting_ids": len(conflicts),
        "unique_turns": len(unique), "excluded": dict(excluded),
        "current_turns": len(current), "threads": len(thread_settings),
        "single_setting_threads": sum(len(v) == 1 for v in thread_settings.values()),
        "models": settings, "transitions": transitions, "changes": dict(changes), "repeated_checks": dict(pairs),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=timestamp)
    parser.add_argument("--until", type=timestamp)
    parser.add_argument("--combine", nargs="+", type=Path, metavar="SNAPSHOT")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from calibrate_clef import output_outside_repository, private_json
    destination = output_outside_repository(args.output)
    if args.combine:
        if args.since or args.until:
            parser.error("Combined snapshots already specify the time interval")
        result = summarize([json.loads(p.read_text()) for p in args.combine])
    else:
        if not args.since or not args.until:
            parser.error("Provide --since and --until to scan, or --combine to summarize")
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        salt = os.environ.get("CLEF_HISTORY_SALT")
        result = scan(home, args.since, args.until, bytes.fromhex(salt) if salt else secrets.token_bytes(32))
    private_json(destination, result)
