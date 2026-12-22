"""Check native Codex integration and optionally create an isolated Clef profile."""
import argparse
import json
import os
from pathlib import Path
import sys
import tomllib
import urllib.parse

from healthcheck import clef_sol_model, service_health
from local_runtime import CODEX_HOME, STATE
from routing_policy import EFFORTS


def local_endpoint(value):
    if not isinstance(value, str):
        return False
    url = urllib.parse.urlsplit(value)
    parts = url.path.strip("/").split("/")
    return (url.scheme == "http" and url.hostname == "127.0.0.1" and url.port == 4202
            and url.username is None and url.password is None and not (url.query or url.fragment)
            and (parts == ["v1"] or (len(parts) == 3 and parts[0] == "_codex-router"
                                     and bool(parts[1]) and parts[2] == "v1")))


def codex_status(home, state):
    """Report only booleans. Config and catalog may contain local credentials."""
    config = tomllib.loads((home / "config.toml").read_text())
    catalog = state / "merged-models.json"
    models = json.loads(catalog.read_text())["models"]
    visible = any(entry.get("slug") == "jev/auto" and entry.get("visibility") == "list"
                  and entry.get("display_name") == "Auto (Clef)" for entry in models)
    adaptive_visible = any(entry.get("slug") == "jev/adaptive" and entry.get("visibility") == "list"
                           for entry in models)
    provider = config.get("model_providers", {}).get("codex-router", {})
    registered = (provider.get("wire_api") == "responses"
                  and provider.get("requires_openai_auth") is True
                  and local_endpoint(provider.get("base_url")))
    active_provider = config.get("model_provider", "openai")
    routed = (registered if active_provider == "codex-router" else
              active_provider == "openai" and local_endpoint(config.get("openai_base_url")))
    profile = home / "clef.config.toml"
    layer = tomllib.loads(profile.read_text()) if not profile.is_symlink() and profile.is_file() else {}
    return {"auto_visible": visible, "adaptive_visible": adaptive_visible, "provider_registered": registered,
            "picker_ready": visible and routed and config.get("model_catalog_json") == str(catalog),
            "profile_ready": visible and registered and layer.get("model") == "jev/auto"
                             and layer.get("model_provider") == "codex-router"
                             and layer.get("model_catalog_json") == str(catalog)
                             and layer.get("model_reasoning_effort") in EFFORTS}


def create_profile(home, state, effort):
    if effort not in EFFORTS:
        raise ValueError("Invalid effort ceiling")
    path = home / "clef.config.toml"
    if path.is_symlink():
        raise FileExistsError(path)
    status = codex_status(home, state)
    if not status["auto_visible"] or not status["provider_registered"]:
        raise ValueError("Missing Clef catalog or registered provider")
    contents = ('model_provider = "codex-router"\nmodel = "jev/auto"\n'
                f'model_catalog_json = {json.dumps(str(state / "merged-models.json"), ensure_ascii=False)}\n'
                f'model_reasoning_effort = "{effort}"\n')
    if path.is_file() and path.read_text() == contents:
        return
    with open(path, "x", encoding="utf-8", opener=lambda p, flags: os.open(p, flags, 0o600)) as dest:
        dest.write(contents)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "create"), nargs="?", default="status")
    parser.add_argument("--effort", choices=EFFORTS, default="xhigh", help="Sol and Astra ceiling for a new profile")
    args = parser.parse_args()
    home, state = Path(CODEX_HOME).resolve(), Path(STATE).resolve()
    health = service_health()
    if (not health or health.get("decision_provider") != "clef" or not health.get("decision_configured")
            or not clef_sol_model(health)):
        print("Expected a configured local Clef adapter with Sol and Astra.", file=sys.stderr)
        return 1
    try:
        if args.action == "create":
            create_profile(home, state, args.effort)
        status = codex_status(home, state)
    except FileExistsError:
        print("Preserved existing clef.config.toml. Check its settings before retrying.", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        print("Check the registered Codex Router provider and merged Auto (Clef) catalog.", file=sys.stderr)
        return 1
    print(json.dumps(status))
    if status["profile_ready"]:
        print("Start Auto with codex -p clef")
    elif not status["picker_ready"]:
        print("Codex is bypassing Auto. Run python3 server/clef_profile.py create to opt in.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
