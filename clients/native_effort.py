"""Fixed-model clients for the local adaptive policy. No execution credentials cross this boundary."""

import argparse
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys

# Isolated Python (-I) omits the checkout from sys.path.
# ruff: noqa: E402
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from claude_auto import NativeClaude, ControllerError

sys.path.insert(0, str(ROOT.parent / "server"))
import adaptive_effort as policy
import jev_server as router
from local_runtime import local_secret


def classify(state, questions):
    secret = local_secret()
    if not secret:
        raise ValueError("Clef unavailable")
    connection = http.client.HTTPConnection("127.0.0.1", 4319, timeout=5)
    try:
        body = dict(state=state, questions=questions, required_decision_provider="clef")
        connection.request(
            "POST",
            "/ask",
            json.dumps(body),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + secret},
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Clef unavailable")
        result = json.loads(response.read(65536))
        if not isinstance(result, dict) or result.get("decision_provider") != "clef":
            raise ValueError("Invalid provider")
        return result
    finally:
        connection.close()


def select(model, levels, default, text, history=(), minimum=None, maximum=None):
    """Classify one native user turn. None leaves every native option untouched."""
    if not (
        isinstance(model, str)
        and model
        and isinstance(levels, list)
        and 1 < len(levels) <= 24
        and all(isinstance(v, str) and policy.TOKEN.fullmatch(v) for v in levels)
        and len(set(levels)) == len(levels)
        and default in levels
        and text.strip()
        and not text.lstrip().startswith("/")
    ):
        return None
    if (minimum and minimum not in levels) or (maximum and maximum not in levels):
        return None
    allowed = tuple(levels[levels.index(minimum or levels[0]) : levels.index(maximum or levels[-1]) + 1])
    if not allowed:
        return None
    profile = policy.Profile(
        model, tuple(levels), {v: v for v in levels}, default, allowed, None, False, policy.POLICY, {}
    )
    items = list(history)[-6:] + [{"role": "user", "content": text}]
    state = router.decision_dossier({"input": items}, adaptive=True)
    if not state.get("task"):
        return None
    followup = bool(state.get("previous_proposal")) and len(state["task"]) <= router.SHORT_FOLLOWUP_CHARS
    effort, source, _, _ = policy.choose(profile, allowed, lambda q: classify(state, q), followup=followup)
    return effort if source in ("fixed", "clef") else None


class ClaudeInventory(NativeClaude):
    """Initialize without a user prompt or changing any model settings."""

    def get_applied(self):
        settings = self.request({"subtype": "get_settings"})["applied"]
        return {k: settings.get(k) for k in ("model", "effort")}

    def _catalog(self, options):
        return {
            o["resolvedModel"]: o["supportedEffortLevels"]
            for o in options
            if o.get("supportsEffort") is True
            and o.get("resolvedModel")
            and isinstance(o.get("supportedEffortLevels"), list)
        }


def claude_inventory(model=None):
    cli = ClaudeInventory(initial_model=model, request_timeout=8)
    try:
        cli.start()
        return cli.applied["model"], cli.applied["effort"], cli.catalog
    finally:
        cli.close()


def inspect_agy(command, flags):
    run = subprocess.run(
        ["agy", *flags, "-p", "/" + command, "--output-format", "json"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=12,
        check=True,
    )
    data = json.loads(run.stdout)
    if data["status"] != "SUCCESS" or data["num_turns"] != 0 or data["command"]["name"] != command:
        raise ValueError("Unexpected native command response")
    return data["command"]["data"]


def agy_inventory(flags):
    info = inspect_agy("model", flags)
    menu = inspect_agy("effort", flags)
    level = menu["current"]
    model = info["id"]
    if (
        not menu.get("adjustable")
        or level != info.get("effort")
        or not model.endswith("-" + level)
        or level not in menu["available"]
    ):
        return model, level, []
    family = model.removesuffix("-" + level)
    if "--model" in flags and flags[flags.index("--model") + 1] == model:
        return model, level, []  # Explicitly pinned native variant.
    return family, level, menu["available"]


def remember(history, text, answer):
    history.extend(
        [
            dict(role="user", content=router.task_for_jev(text)),
            dict(role="assistant", content=router.proposal_for_jev(answer, extra=router.TASK_CHARS)),
        ]
    )
    del history[:-6]


def agy_turn(options, model, default, levels, history, text, session):
    flags = ["--conversation", session] if session else []
    chosen = select(model, levels, default, text, history, options.minimum, options.maximum)
    if chosen:
        flags.extend(["--model", model, "--effort", chosen])
        print(f"[Clef] {model} · {chosen}", file=sys.stderr)
    else:
        if options.model:
            flags.extend(["--model", options.model])
        print("[Clef] native settings", file=sys.stderr)
    return [
        "agy",
        *flags,
        "-p",
        text,
        "--output-format",
        options.output_format if options.print else "json",
    ]


def agy(options, inventory):
    model, default, levels = inventory
    history, session = [], options.conversation
    if options.print is not None:
        args = agy_turn(options, model, default, levels, history, options.print, session)
        os.execvp("agy", args)
    while True:
        try:
            text = input("agy> ")
        except EOFError:
            return 0
        if text.strip() in ("/exit", "/quit"):
            return 0
        if not text.strip():
            continue
        if text.lstrip().startswith("/"):
            print("Use native agy for slash commands, or /exit to leave.", file=sys.stderr)
            continue
        args = agy_turn(options, model, default, levels, history, text, session)
        result = subprocess.run(args, stdout=subprocess.PIPE)
        if result.returncode:
            return result.returncode
        data = json.loads(result.stdout)
        if data.get("status") != "SUCCESS" or not isinstance(data.get("response"), str):
            raise ValueError("Native turn failed")
        print(data["response"])
        if not data.get("conversation_id") or (session and data["conversation_id"] != session):
            raise ValueError("Conversation unavailable")
        session = data["conversation_id"]
        remember(history, text, data["response"])


ERRORS = (
    OSError,
    ValueError,
    KeyError,
    AttributeError,
    TypeError,
    ControllerError,
    subprocess.SubprocessError,
)


def main(client, args, plugin=None):
    if client == "step":
        request = json.load(sys.stdin)
        print(json.dumps(select(**request)))
        return 0
    if client not in ("agy", "claude"):
        raise ValueError("Unknown native client")
    if "--doctor" not in args and (
        any(a.split("=")[0] == "--effort" for a in args)
        or (client == "claude" and "CLAUDE_CODE_EFFORT_LEVEL" in os.environ)
    ):
        os.execvp(client, [client, *args])
    parser = argparse.ArgumentParser(prog=client + "-adaptive", allow_abbrev=False)
    parser.add_argument("--doctor", action="store_true", help="Check local routing without generation")
    parser.add_argument("--minimum")
    parser.add_argument("--maximum")
    parser.add_argument("--model")
    if client == "agy":
        parser.add_argument("--conversation", "-r", "--resume")
        parser.add_argument("-p", "--print")
        parser.add_argument("--output-format", choices=["text", "json", "stream-json"], default="text")
        options = parser.parse_args(args)
        flags = ["--model", options.model] if options.model else []
        if options.conversation:
            flags += ["--conversation", options.conversation]
    else:
        options, rest = parser.parse_known_args(args)
    try:
        if client == "agy":
            model, default, levels = agy_inventory(flags)
        else:
            model, default, catalog = claude_inventory(options.model)
            levels = catalog.get(model, [])
    except ERRORS:
        if options.doctor:
            raise
        print("[Clef] native inventory unavailable, keeping native settings", file=sys.stderr)
        if client == "agy":
            return agy(options, (None, None, []))
        os.execvp("claude", ["claude", *rest, *(["--model", options.model] if options.model else [])])
    if levels and (options.minimum or options.maximum):
        if (
            (options.minimum or levels[0]) not in levels
            or (options.maximum or levels[-1]) not in levels
            or levels.index(options.minimum or levels[0]) > levels.index(options.maximum or levels[-1])
        ):
            parser.error("Invalid native effort range")
    if options.doctor:
        # A pinned menu skips classification, so always probe the full menu here.
        chosen = select(
            model,
            levels,
            default,
            "Summarize a single sentence.",
        )
        print(
            json.dumps(
                dict(model=model, levels=levels, default=default, selected=chosen, policy=policy.POLICY)
            )
        )
        return int(chosen is None)
    if client == "agy":
        return agy(options, (model, default, levels))
    config = dict(catalog=catalog, minimum=options.minimum, maximum=options.maximum)
    argv = ["claude", "--plugin-dir", str(plugin)]
    if options.model:
        argv += ["--model", options.model]
    os.execvpe("claude", argv + rest, dict(os.environ, CLEF_NATIVE_CONFIG=json.dumps(config)))


if __name__ == "__main__":
    try:
        client, *args = sys.argv[1:]
        plugin = args.pop(0) if client == "claude" else None
        raise SystemExit(main(client, args, plugin))
    except ERRORS:
        sys.exit("Native client or local classifier unavailable. No turn was retried.")
