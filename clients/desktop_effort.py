"""Start the opt-in Antigravity desktop bridge on macOS. Never force quit an app."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

APP = Path("/Applications/Antigravity.app")
ACTIVE = Path.home() / "Library/Application Support/Antigravity/DevToolsActivePort"
STATE = Path.home() / ".local/share/clef/antigravity-adaptive"
BRIDGE = Path(__file__).resolve().with_name("antigravity_auto.mjs")


def running():
    result = subprocess.run(["/usr/bin/pgrep", "-x", "Antigravity"], capture_output=True, text=True)
    return [int(pid) for pid in result.stdout.split()]


def port_for(pids):
    if not pids or not ACTIVE.is_file() or ACTIVE.is_symlink() or ACTIVE.stat().st_uid != os.getuid():
        return None
    try:
        port = int(ACTIVE.read_text().splitlines()[0])
    except (ValueError, IndexError, OSError):
        return None
    if not 0 < port < 65536:
        return None
    sockets = subprocess.run(
        [
            "/usr/sbin/lsof",
            "-nP",
            "-a",
            "-p",
            ",".join(map(str, pids)),
            "-iTCP:" + str(port),
            "-sTCP:LISTEN",
            "-Fn",
        ],
        capture_output=True,
        text=True,
    )
    names = {line[1:] for line in sockets.stdout.splitlines() if line.startswith("n")}
    return port if names and names <= {f"127.0.0.1:{port}", f"[::1]:{port}"} else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", required=True, help=argparse.SUPPRESS)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--restart", action="store_true", help="Quit normally and reopen with loopback debugging"
    )
    for action in ("status", "verify", "stop"):
        group.add_argument("--" + action, dest="action", action="store_const", const=action)
    opt = parser.parse_args()
    if not APP.is_dir():
        sys.exit("Antigravity.app is not installed in Applications.")
    pids = running()
    port = port_for(pids)
    if opt.action and not port:
        if opt.action == "status":
            print('{"enabled":false}')
            return
        sys.exit("No active desktop control channel.")
    if pids and not port and not opt.restart:
        sys.exit(
            "Antigravity is open without a local control channel. Finish pending work and run antigravity-adaptive --restart."
        )
    if opt.restart and pids:
        subprocess.run(
            ["/usr/bin/osascript", "-e", 'tell application id "com.google.antigravity" to quit'],
            check=True,
            timeout=40,
        )
        for _ in range(100):
            if not running():
                break
            time.sleep(0.2)
        else:
            sys.exit("Antigravity is still running. No forced restart was attempted.")
        port = None
    if not port:
        subprocess.run(
            [
                "/usr/bin/open",
                "-a",
                str(APP),
                "--args",
                "--remote-debugging-address=127.0.0.1",
                "--remote-debugging-port=0",
            ],
            check=True,
        )
        for _ in range(100):
            port = port_for(running())
            if port:
                break
            time.sleep(0.25)
        if not port:
            sys.exit("Antigravity did not publish a loopback control channel.")
    cmd = [
        opt.node,
        str(BRIDGE),
        "--mode",
        "adaptive",
        "--port",
        str(port),
        "--python",
        sys.executable,
        "--timeout-ms",
        "8500",
        "--state-dir",
        str(STATE),
    ]
    if opt.action:
        os.execv(opt.node, cmd + ["--" + opt.action])
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    for _ in range(40):
        check = subprocess.run(cmd + ["--status"], capture_output=True, timeout=12)
        if check.returncode == 0:
            if json.loads(check.stdout).get("enabled"):
                print("A desktop bridge is already active. Check antigravity-adaptive --status.")
                return
            break
        time.sleep(0.5)
    else:
        sys.exit("No compatible Antigravity window found.")
    with (STATE / "bridge.log").open("ab") as log:
        child = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True
        )
    for _ in range(24):
        if child.poll() is not None:
            break
        time.sleep(0.25)
        result = subprocess.run(cmd + ["--status"], capture_output=True, timeout=12)
        if result.returncode == 0 and json.loads(result.stdout).get("mode") == "adaptive":
            print(f"Adaptive effort active (PID {child.pid}). Stop with antigravity-adaptive --stop.")
            return
    if child.poll() is None:
        child.terminate()
    sys.exit("Bridge startup failed. Check the local bridge.log.")


if __name__ == "__main__":
    main()
