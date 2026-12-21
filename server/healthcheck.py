"""Read-only liveness check used by launch scripts; no credential is required."""
import json
import urllib.request

from routing_policy import ASTRA, CLEF_SOL_NAMES


def service_health(url="http://127.0.0.1:4319/health"):
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            data = json.load(response)
            if (response.status == 200 and isinstance(data, dict)
                    and data.get("ok") is True and data.get("service") == "jev-router"):
                return data
    except (OSError, ValueError):
        pass
    return None


def healthy(url="http://127.0.0.1:4319/health"):
    return service_health(url) is not None


def clef_sol_model(health, expected=None):
    models = health.get("allowed_execution_models")
    if (isinstance(models, list) and len(models) == 2 and models[1] == ASTRA
            and isinstance(models[0], str) and models[0] in CLEF_SOL_NAMES
            and (expected is None or models[0] == expected)):
        return models[0]
    return None


if __name__ == "__main__":
    raise SystemExit(0 if healthy() else 1)
