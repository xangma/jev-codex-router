#!/usr/bin/env python3
"""Install the optional collector only. Never change the Jev service or its profile."""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
LABEL = "com.xangma.clef-text-shadow"
HOME = Path.home()
BIN_DIR = HOME / ".local/share/clef-text-shadow"
PLIST = HOME / "Library/LaunchAgents" / (LABEL + ".plist")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "clef-text/.build/release/ClefShadow")
    args = parser.parse_args()
    if sys.platform != "darwin" or sys.version_info < (3, 11):
        parser.error("Use Python 3.11+ on macOS")
    subprocess.run(["node", "router/src/service-write-guard.mjs", "--live-install"], cwd=ROOT, check=True)
    if PLIST.exists() or PLIST.is_symlink():
        parser.error(f"Already installed. Stop {LABEL} and back up its plist before reinstalling.")
    os.umask(0o077)
    BIN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    if BIN_DIR.is_symlink() or BIN_DIR.stat().st_uid != os.getuid() or BIN_DIR.stat().st_mode & 0o077:
        parser.error("Collector directory must be private")
    worker = BIN_DIR / "ClefShadow"
    if args.binary.resolve() != worker.resolve():
        shutil.copy2(args.binary, worker)
    worker.chmod(0o700)
    subprocess.run([str(worker), "--verify"], check=True, timeout=600)
    for module in ("shadow_collector", "clef_text_shadow", "clef_compact", "clef_calibration", "effort_bounds",
                   "local_runtime", "routing_policy"):
        shutil.copy2(ROOT / "server" / (module + ".py"), BIN_DIR)
    config = {
        "Label": LABEL, "RunAtLoad": True, "ThrottleInterval": 30, "Umask": 0o077,
        "KeepAlive": {"SuccessfulExit": False},
        "ProgramArguments": [sys.executable, "-u", str(BIN_DIR / "shadow_collector.py")],
        "WorkingDirectory": str(BIN_DIR),
        "StandardOutPath": str(BIN_DIR / "collector.log"),
        "StandardErrorPath": str(BIN_DIR / "collector.err"),
    }
    PLIST.parent.mkdir(exist_ok=True)
    with PLIST.open("xb") as handle:
        plistlib.dump(config, handle)
    subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST)], check=True)
    print(f"Submitted {LABEL}. Verify readiness and a paired log entry before relying on it.")


if __name__ == "__main__":
    main()
