"""Install opt-in Clef launchers without changing native client settings."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
MARKER = "# Jev Clef native client launcher"
HEADER = "#!/bin/sh\n" + MARKER + "\nexec "


def build_mod(destination):
    """Package the Mod outside the checkout, pinned to this Python and helper."""
    hook = (ROOT / "claude-effort/hooks/register.js").read_text(encoding="utf-8")
    command = [sys.executable, "-I", "-B", str(ROOT / "native_effort.py"), "step"]
    if hook.count("/* installed helper */ []") != 1:
        raise RuntimeError("Missing Claude helper placeholder")
    files = {
        ".claude-plugin/plugin.json": json.dumps(
            dict(
                name="clef-effort",
                version="1.0.0",
                description="Local fixed-model effort selection for Claude Code",
            )
        ),
        "hooks/hooks.json": json.dumps(dict(modules=["./register.js"])),
        "hooks/register.js": hook.replace("/* installed helper */ []", json.dumps(command)),
    }
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:20]
    target = destination / digest
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.exists():
        if target.is_symlink() or any(
            (target / path).read_text(encoding="utf-8") != content for path, content in files.items()
        ):
            raise RuntimeError("Existing Claude Mod differs from expected source")
        return target
    with tempfile.TemporaryDirectory(dir=destination) as tmp:
        plugin = Path(tmp) / "plugin"
        for path, content in files.items():
            output = plugin / path
            output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            output.write_text(content, encoding="utf-8")
        plugin.rename(target)
    return target


def check_target(path):
    if path.is_symlink() or (
        path.exists() and (not path.is_file() or not path.read_bytes().startswith(HEADER.encode()))
    ):
        raise RuntimeError(f"Unrelated existing launcher: {path}")


def install_launcher(path, command):
    check_target(path)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        launcher = Path(tmp) / path.name
        launcher.write_text(HEADER + shlex.join(command) + ' "$@"\n', encoding="utf-8")
        launcher.chmod(0o700)
        launcher.replace(path)


def node_binary(name):
    path = shutil.which(name) if name else None
    if not path:
        raise RuntimeError("Node.js 22.19+ required")
    version = subprocess.check_output([path, "--version"], text=True).strip().lstrip("v")
    if tuple(map(int, version.split(".")[:2])) < (22, 19):
        raise RuntimeError("Node.js 22.19+ required")
    return str(Path(path).resolve())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--node", default="node")
    parser.add_argument("--claude", action="store_true")
    parser.add_argument("--antigravity", action="store_true")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--adaptive", action="store_true", help="Install fixed-model CLI launchers")
    modes.add_argument(
        "--desktop-adaptive", action="store_true", help="Install the macOS desktop bridge"
    )
    args = parser.parse_args(argv)
    if sys.version_info < (3, 11):
        parser.error("Python 3.11+ required")
    both = not (args.claude or args.antigravity)
    destination = Path.home() / ".local/bin"
    commands = {}
    python = [sys.executable, "-I", "-B"]
    if args.desktop_adaptive:
        if not both or sys.platform != "darwin":
            parser.error("Use --desktop-adaptive alone on macOS")
        commands["antigravity-adaptive"] = python + [
            str(ROOT / "desktop_effort.py"),
            "--node",
            node_binary(args.node),
        ]
    else:
        if both or args.claude:
            if not shutil.which("claude"):
                raise RuntimeError("Official Claude Code CLI unavailable")
            if args.adaptive:
                commands["claude-adaptive"] = python + [str(ROOT / "native_effort.py"), "claude"]
            else:
                commands["claude-clef"] = [sys.executable, str(ROOT / "claude_auto.py")]
        if both or args.antigravity:
            if args.adaptive:
                if not shutil.which("agy"):
                    raise RuntimeError("Official agy CLI unavailable")
                commands["agy-adaptive"] = python + [str(ROOT / "native_effort.py"), "agy"]
            else:
                commands["antigravity-clef"] = [
                    node_binary(args.node),
                    str(ROOT / "antigravity_auto.mjs"),
                ]
    for name in commands:
        check_target(destination / name)
    if "claude-adaptive" in commands:
        plugin = build_mod(Path.home() / ".local/share/clef/claude-mods")
        commands["claude-adaptive"].append(str(plugin))
    destination.mkdir(parents=True, exist_ok=True)
    for name, command in commands.items():
        install_launcher(destination / name, command)
        print("Installed " + str(destination / name))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
