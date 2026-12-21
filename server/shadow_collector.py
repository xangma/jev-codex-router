"""Out-of-process Clef Text consumer. This process cannot make routing decisions."""
import argparse
import fcntl
import json
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time

from clef_text_shadow import MAX_BYTES, SOCKET
import clef_compact
from effort_bounds import validate_bounds
from local_runtime import STATE, append_private
from routing_policy import EFFORTS, LEASES, MODEL_IDS, _validated_choice

BINARY = Path.home() / ".local/share/clef-text-shadow/ClefShadow"
LOG = "clef-text-shadow.jsonl"
PROBE_LOG = "clef-text-shadow-probes.jsonl"
ROUTES = {f"{tier}_{effort}" for tier in ("local", "sol", "astra") for effort in EFFORTS}


def read_record(stream):
    line = stream.readline(MAX_BYTES + 1)
    if not line.endswith(b"\n") or len(line) > MAX_BYTES:
        raise ValueError("missing or oversized frame")
    return json.loads(line)


class Worker:
    """One warm Swift process. Timeouts and parse failures tear down both pipes."""
    def __init__(self, binary=BINARY):
        self.process = None
        self.binary = binary

    def __enter__(self):
        self.channel, child = socket.socketpair()
        try:
            with child:
                self.process = subprocess.Popen(
                    [str(self.binary), "--worker"], stdin=child, stdout=child,
                    env={k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR") if k in os.environ})
            self.channel.settimeout(600)
            self.stream = self.channel.makefile("rb")
            self.ready = read_record(self.stream)
            if self.ready.get("ready") is not True or self.ready.get("units") != "cpuAndNeuralEngine":
                raise ValueError("unexpected worker readiness")
            self.channel.settimeout(15)
            return self
        except BaseException:
            self.close()
            raise

    def infer(self, request):
        wire = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        if len(wire) >= MAX_BYTES:
            return {"error": "frame_limit"}
        self.channel.sendall(wire + b"\n")
        return read_record(self.stream)

    def close(self):
        if hasattr(self, "stream"):
            self.stream.close()
        self.channel.close()
        if self.process:
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()

    def __exit__(self, *args):
        self.close()


def _labels(answers, questions, bounds, cap):
    if bounds is not None:
        result = clef_compact.decision(answers, bounds, cap)
        tier = next(k for k, v in MODEL_IDS.items() if v == result["model"])
        # A conditional effort score is not a joint route probability.
        return tier + "_" + result["effort"], result["lease"], None
    route, probs, _ = _validated_choice(answers, "route", questions["route"]["criteria"])
    lease, _, _ = _validated_choice(answers, "lease", questions["lease"]["criteria"])
    return route, lease, probs[route] if probs is not None else None


def compare(worker, request, reference, flash_ms, *, bounds=None, calibration=None):
    """Persist only allowlisted decisions and measurements. No state or criteria."""
    questions = request["questions"]
    if not math.isfinite(flash_ms) or flash_ms < 0:
        raise ValueError("invalid reference")
    cap = None
    if bounds is not None:
        bounds = validate_bounds(bounds)
        cap = request["state"]["effort_policy"]["effort_cap"]
        if cap not in EFFORTS or questions != clef_compact.questions(bounds, cap):
            raise ValueError("unknown compact question set")
    elif (set(questions) != {"route", "lease"}
          or not set(questions["route"]["criteria"]).issubset(ROUTES)
          or not set(questions["lease"]["criteria"]).issubset(LEASES)):
        raise ValueError("invalid choice")
    labels = {k: {"choice": v} for k, v in reference.items()}
    route, lease, _ = _labels(labels, questions, bounds, cap)
    row = {"flash": route, "flash_lease": lease, "flash_ms": round(flash_ms, 2)}
    start = time.perf_counter()
    reply = worker.infer(request)
    row["text_ms"] = round((time.perf_counter() - start) * 1000, 2)
    if "error" in reply:
        row["status"] = (reply["error"] if reply["error"] in {"context_limit", "frame_limit"}
                         else "prediction_failed")
        return row
    row["text"], row["text_lease"], score = _labels(reply["answers"], questions, bounds, cap)
    if score is not None:
        row["text_route_probability"] = score
    for name in ("tokens", "bucket", "decoder_ms", "head_ms", "model_ms"):
        value = reply[name]
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError("invalid timing")
        row[name] = round(value, 3)
    row["status"] = "paired"
    if calibration is not None and bounds is not None:
        row["calibration_id"] = calibration.id
        if cap != calibration.cap or questions != calibration.questions:
            row["calibration_status"] = "menu_mismatch"
            return row
        start = time.perf_counter()
        try:
            answers = reply["answers"]
            probabilities = {k: v.get("probabilities") for k, v in answers.items()}
            suggestion = calibration.predict(request["state"], probabilities, answers["effort"]["choice"])
            if suggestion is None:
                row["calibration_status"] = "unsupported_state"
            else:
                row["calibrated"] = "_".join(suggestion)
                row["calibration_status"] = "scored"
                row["calibration_ms"] = round((time.perf_counter() - start) * 1000, 4)
        except (AttributeError, KeyError, TypeError, ValueError, ArithmeticError):
            # A missing distribution must not erase the original pair.
            row["calibration_status"] = "unavailable"
    return row


def collect_frame(worker, frame, calibration=None):
    """Do not pass the reference answer or any other frame metadata to Text."""
    state = frame["state"]
    policy = state["effort_policy"]
    if not isinstance(policy, dict):
        raise ValueError("invalid policy")
    request = {"state": state, "questions": frame["questions"]}
    if "bounds" in frame:
        if policy.get("mode") != "auto" or policy.get("profile") != clef_compact.PROFILE:
            raise ValueError("unknown split profile")
        name = clef_compact.PROFILE
    else:
        name = "full"
    row = compare(worker, request, frame["flash"], frame["flash_ms"],
                  bounds=frame.get("bounds"), calibration=calibration)
    row["prompt"] = name
    if policy.get("mode") in ("auto", "auto-cheap", "auto-deep", "auto-local"):
        row["mode"] = policy["mode"]
    cap = policy.get("effort_cap", policy.get("sol_effort_cap"))
    if cap in EFFORTS:
        row["sol_effort_cap"] = cap
    return row


def serve(directory, binary, calibration=None):
    """Bounded socket queue, no server callbacks and no prompt storage."""
    info = directory.lstat()
    if directory.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("collector requires a private state directory")
    path = directory / SOCKET
    os.umask(0o077)
    with open(directory / "clef-text-shadow.lock", "a") as lock, socket.socket(socket.AF_UNIX) as server:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.is_socket():
            path.unlink()
        with Worker(binary) as worker:
            server.bind(str(path))
            try:
                server.listen(4)
                print("Clef Text ready", worker.ready["revision"], flush=True)
                while True:
                    client, _ = server.accept()
                    log = directory / LOG
                    try:
                        with client:
                            client.settimeout(1)
                            with client.makefile("rb") as stream:
                                frame = read_record(stream)
                        if frame["state"].get("_clef_text_probe") is True:
                            log = directory / PROBE_LOG
                        row = collect_frame(worker, frame, calibration)
                    except (KeyError, TypeError, ValueError, AttributeError):
                        row = {"status": "invalid_frame"}
                    except OSError:
                        # Never pair a delayed worker reply with the next request.
                        append_private(str(log), '{"status":"collector_error"}\n')
                        raise RuntimeError("shadow IPC failure") from None
                    row["at"] = int(time.time())
                    append_private(str(log), json.dumps(row, allow_nan=False) + "\n")
            finally:
                path.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=BINARY)
    parser.add_argument("--calibration", type=Path, help="Optional shadow-only Text calibration JSON")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    calibration = None
    if args.calibration:
        from clef_calibration import Calibration
        calibration = Calibration.load(args.calibration)
    serve(Path(STATE), args.binary, calibration)
