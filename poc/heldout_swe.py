"""Offline SWE-bench Pro workspaces and hidden-test grading, from the public-repo pilot."""
import ast
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import tempfile
import time
import uuid

MAX_PATCH = 1024 * 1024


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical_sha256(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())


class CheckError(ValueError):
    """Safe, local evidence about an invalid measurement."""


def require(condition, message):
    if not condition:
        raise CheckError(message)


def private_dir(path):
    path = Path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def private_json(path, value):
    path = Path(path)
    private_dir(path.parent)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
        json.dump(value, tmp, indent=2)
        tmp.write("\n")
    os.replace(tmp.name, path)


def run_process(arguments, *, timeout, max_output=12000, stdin=None):
    """Drain bounded output without storing unbounded tool or verifier transcripts."""
    started = time.monotonic()
    process = subprocess.Popen(arguments, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if stdin is not None:
        process.stdin.write(stdin)
        process.stdin.close()
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    output, total, timed_out = bytearray(), 0, False
    try:
        while selector.get_map():
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                timed_out = True
                process.kill()
                break
            for key, _ in selector.select(min(remaining, 0.25)):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj)
                else:
                    total += len(chunk)
                    output.extend(chunk[:max(0, max_output - len(output))])
        process.wait(timeout=5)
    finally:
        selector.close()
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        process.stdout.close()
    return {"exit_code": process.returncode, "timed_out": timed_out,
            "output": output.decode("utf-8", "replace"), "output_bytes": total,
            "truncated": total > max_output, "seconds": time.monotonic() - started}


class Docker:
    def __init__(self, binary, manifest, *, runner=run_process):
        self.binary, self.manifest, self.runner = str(binary), manifest, runner
        self.name = "router-swe-pilot-" + uuid.uuid4().hex
        self.started = False

    def call(self, args, **kwargs):
        return self.runner([self.binary, *args], **kwargs)

    def start(self, *, tests=None, logs=None):
        args = ["run", "-d", "--platform", "linux/amd64", "--name", self.name,
                "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--pids-limit", "256", "--memory", "4g", "--cpus", "1",
                # Make amd64 guest pointers representable by Go and jemalloc under ARM QEMU.
                "--ulimit", "stack=-1:-1", "--entrypoint", "/bin/bash"]
        require((tests is None) == (logs is None), "verifier mounts must be paired")
        if tests is not None:
            args.extend(["--mount", f"type=bind,src={tests},dst=/tests,readonly",
                         "--mount", f"type=bind,src={logs},dst=/logs"])
        result = self.call([*args, self.manifest["image"], "-lc", "exec sleep infinity"], timeout=90)
        self.started = result["exit_code"] == 0 and not result["timed_out"]
        require(self.started, "isolated container did not start")
        base = self.exec("cd /app && /usr/bin/git rev-parse HEAD && test -z \"$(/usr/bin/git remote)\" && command -v timeout", timeout=30)
        require(base["exit_code"] == 0 and base["output"].splitlines()[0] == self.manifest["base_commit"],
                "container repository/base/timeout preflight failed")
        if tests is None:
            hidden = self.exec("test ! -e /tests && test ! -e /solution", timeout=10)
            require(hidden["exit_code"] == 0, "oracle data exists in agent container")
        return self

    def exec(self, command, *, timeout, max_output=12000, stdin=None):
        return self.call(["exec", "-i", self.name, "/bin/bash", "-c", command],
                         timeout=timeout, max_output=max_output, stdin=stdin)

    def close(self):
        result = self.call(["rm", "-f", self.name], timeout=30)
        # Removing a container that failed to start is harmless; otherwise require cleanup.
        require(not self.started or result["exit_code"] == 0, "container cleanup failed")
        self.started = False


def test_names(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            raw = ast.literal_eval(raw)
    require(isinstance(raw, list) and all(isinstance(x, str) and x for x in raw)
            and len(raw) == len(set(raw)), "invalid required test names")
    return set(raw)


def grade_results(config, parsed, reward, exit_code, *, timed_out=False):
    fail_to_pass = test_names(config.get("fail_to_pass", []))
    pass_to_pass = test_names(config.get("pass_to_pass", []))
    require(fail_to_pass and not fail_to_pass & pass_to_pass, "invalid independent required-test sets")
    required = fail_to_pass | pass_to_pass
    if timed_out or not isinstance(parsed, dict) or not isinstance(parsed.get("tests"), list):
        return {"status": "unknown", "reason": "verifier-timeout-or-missing-parser"}
    tests = {}
    for item in parsed["tests"]:
        if (not isinstance(item, dict) or not isinstance(item.get("name"), str)
                or item.get("status") not in {"PASSED", "FAILED", "ERROR", "SKIPPED"}
                or item["name"] in tests):
            return {"status": "unknown", "reason": "ambiguous-parser-results"}
        if item["name"] in required:
            tests[item["name"]] = item["status"]
    missing = sorted(required - tests.keys())
    errors = sorted(name for name in required if tests.get(name) in {"ERROR", "SKIPPED"})
    failed = sorted(name for name in required if tests.get(name) == "FAILED")
    common = {"required": len(required), "failed": failed, "missing": missing, "errors": errors,
              "fail_to_pass_failed": sorted(fail_to_pass & set(failed)),
              "pass_to_pass_failed": sorted(pass_to_pass & set(failed))}
    if missing or errors:
        return {"status": "unknown", "reason": "required-tests-unresolved", **common}
    if not failed and str(reward).strip() == "1" and exit_code == 0:
        return {"status": "PASS", "success": 1, **common}
    if failed and str(reward).strip() == "0" and exit_code != 0:
        return {"status": "FAIL", "success": 0, **common}
    return {"status": "unknown", "reason": "verifier-signals-disagree", **common}


def grade_evidence(task_dir, logs, checked):
    config = json.loads((task_dir / "tests/config.json").read_text())
    try:
        parsed = json.loads((logs / "output.json").read_text())
        reward = (logs / "reward.txt").read_text().strip()
    except (OSError, ValueError):
        parsed, reward = None, None
    result = grade_results(config, parsed, reward, checked["exit_code"], timed_out=checked["timed_out"])
    result["parsed_sha256"] = canonical_sha256(parsed) if parsed else None
    # A verifier-owned Go test can require an API that the submission does not define.
    # Keep the original missing-test evidence; a compiler diagnostic is a different observation.
    if (result.get("reason") == "required-tests-unresolved" and not result["errors"]
            and not test_names(config.get("pass_to_pass", [])) and checked["exit_code"] != 0 and reward == "0"):
        patch = (task_dir / "tests/test_patch.patch").read_text()
        hidden_files = set(re.findall(r"^\+\+\+ b/(.+_test\.go)$", patch, re.M))
        for filename in ("run-script-stdout.txt", "run-script-stderr.txt"):
            path = logs / filename
            if not hidden_files or not path.is_file():
                continue
            with path.open("rb") as stream:
                transcript = stream.read(1024 * 1024).decode("utf-8", errors="replace")
            if not re.search(r"^FAIL\s+\S+\s+\[build failed\]$", transcript, re.M):
                continue
            for source, symbol in re.findall(r"^([\w./-]+_test\.go):\d+:\d+: undefined: (\w+)$", transcript, re.M):
                if source.removeprefix("./") in hidden_files:
                    result.update(status="FAIL", success=0, reason="required-test-build-failure",
                                  build_failure={"test_source": source, "undefined_symbol": symbol})
                    return result
    return result


def verify_patch(patch, manifest, directory, docker_binary, *, factory=Docker):
    require(isinstance(patch, bytes) and len(patch) <= MAX_PATCH, "invalid patch size")
    directory = private_dir(directory)
    logs = private_dir(directory / "logs")
    # The upstream script copies parser output before its EXIT trap creates this
    # directory; without it, a valid test run loses its independent evidence.
    private_dir(logs / "verifier")
    container = factory(docker_binary, manifest)
    try:
        container.start(tests=str(Path(manifest["task_dir"]) / "tests"), logs=str(logs))
        if patch:
            applied = container.exec("cd /app && /usr/bin/git -c core.hooksPath=/dev/null apply --binary --whitespace=nowarn -",
                                     timeout=30, stdin=patch)
            if applied["exit_code"] != 0 or applied["timed_out"]:
                return {"status": "unknown", "reason": "patch-replay-failed", "patch_sha256": digest(patch)}
        checked = container.exec("umask 077; bash /tests/test.sh", timeout=manifest["limits"]["verifier_seconds"], max_output=64000)
        private_json(directory / "verifier-command.json", checked)
    finally:
        container.close()
    # Container-created logs remain private, even if a verifier changes its umask.
    for path in logs.rglob("*"):
        require(not path.is_symlink(), "verifier emitted an unsafe symlink")
        path.chmod(0o700 if path.is_dir() else 0o600)
    result = grade_evidence(Path(manifest["task_dir"]), logs / "verifier", checked)
    result.update(patch_sha256=digest(patch), seconds=checked["seconds"])
    private_json(directory / "grade.json", result)
    return result


def capture_patch(container, manifest):
    base = container.exec("cd /app && /usr/bin/git rev-parse HEAD", timeout=15)
    require(base["exit_code"] == 0 and base["output"].strip() == manifest["base_commit"], "agent changed base commit")
    added = container.exec("cd /app && /usr/bin/git -c core.hooksPath=/dev/null add -N -- .", timeout=30)
    require(added["exit_code"] == 0 and not added["timed_out"], "could not stage new patch files")
    captured = container.exec("cd /app && /usr/bin/git -c core.hooksPath=/dev/null -c core.quotePath=true diff --binary --no-ext-diff --no-textconv HEAD -- .",
                              timeout=30, max_output=MAX_PATCH)
    require(captured["exit_code"] == 0 and not captured["timed_out"] and not captured["truncated"], "patch capture failed or exceeded budget")
    # Git emits UTF-8 text plus ASCII binary hunks; reject invalid UTF-8 replacement.
    require("\ufffd" not in captured["output"], "patch encoding unsupported")
    return captured["output"].encode()
