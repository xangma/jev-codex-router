"""One-way, best-effort observation of fresh local Clef routing decisions.

The optional collector owns a user-only Unix socket. No route waits for the
collector, receives a response, or shares the local Flash credential with it.
"""
import json
import os
from pathlib import Path
import socket
import stat

MAX_BYTES = 60 * 1024
SOCKET = "clef-text-shadow.sock"


def observe(directory, payload, result, elapsed_ms, *, bounds=None):
    """Called only after a successful Flash inference, never on cache hits."""
    try:
        fields = set(payload["questions"])
        split = (bounds is not None and "lease" in fields and
                 fields <= {"model", "effort", "sol_effort", "astra_effort", "lease"})
        if not split and fields != {"route", "lease"}:
            return
        policy = payload["state"].get("effort_policy")
        if not isinstance(policy, dict) or policy.get("mode") not in (
                "auto", "auto-cheap", "auto-deep", "auto-local"):
            return
        parent = Path(directory)
        path = parent / SOCKET
        info = path.lstat()
        if not stat.S_ISSOCK(info.st_mode):
            return
        folder = parent.lstat()
        if (not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.getuid()
                or folder.st_mode & 0o077 or info.st_uid != os.getuid()):
            return
        # Whitelist only the two inputs and reference labels. No HTTP headers,
        # execution messages, credentials, model responses or capture metadata.
        answers = result["answers"]
        record = {"state": payload["state"], "questions": payload["questions"],
                  "flash": {k: answers[k]["choice"] for k in fields},
                  "flash_ms": round(elapsed_ms, 2)}
        if split:
            # Used only to resolve fixed choices, never sent to the worker.
            record["bounds"] = bounds
        wire = json.dumps(record, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode() + b"\n"
        if len(wire) > MAX_BYTES:
            return
        # The collector discards partial frames. Never retry or read a reply.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            # Darwin defaults to an 8 KiB send buffer. Reserve the full
            # envelope before connecting, including for long tool results.
            client.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, MAX_BYTES)
            client.setblocking(False)
            client.connect(str(path))
            client.sendall(wire)
    except Exception:
        # A missing, busy, stale or broken observer must not change dispatch.
        pass
