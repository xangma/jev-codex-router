"""Verify the installed observer with synthetic, loopback-only /ask decisions."""
import json
from pathlib import Path
import time

from bench_clef_shadow import jev, local_json, request_for_case, validate_bounds
from clef_prompt_cases import CASES
from shadow_collector import PROBE_LOG
import clef_compact


def probe(case, bounds, cap, path, compact):
    data = request_for_case(case, bounds, cap)
    data["state"]["_clef_text_probe"] = True
    data["state"]["probe_sequence"] = time.time_ns()
    if compact:
        data["state"] = clef_compact.compact_state(data["state"])
        data["questions"] = clef_compact.questions(bounds, cap)
        expected = clef_compact.PROFILE
    else:
        expected = "full"
    before = path.stat().st_size if path.exists() else 0
    # request_for_case requires the local Clef profile. The adapter rejects a
    # provider switch before classification. No executor request is involved.
    result = local_json("POST", "/ask", data)
    if result.get("decision_provider") != "clef" or result.get("decision_cache", {}).get("hit"):
        raise RuntimeError("Expected a fresh local Flash decision")
    until = time.monotonic() + 12
    while time.monotonic() < until:
        if path.exists() and path.stat().st_size != before:
            with path.open("rb") as stream:
                if path.stat().st_size > before:
                    stream.seek(before)
                line = stream.readline()
            if line.endswith(b"\n"):
                row = json.loads(line)
                break
        time.sleep(.1)
    else:
        raise RuntimeError("No paired observation in the separate probe log")
    if compact:
        decision = clef_compact.decision(result["answers"], bounds, cap)
        reference = jev.route_label(decision["model"])[0] + "_" + decision["effort"]
    else:
        reference = result["answers"]["route"]["choice"]
    if (row.get("status") != "paired" or row.get("prompt") != expected
            or row.get("sol_effort_cap") != cap or (not compact and "text_route_probability" not in row)
            or row["flash"] != reference
            or row["flash_lease"] != result["answers"]["lease"]["choice"]):
        raise RuntimeError("Observer mismatch or adapter did not return Flash's decision")
    repeat = local_json("POST", "/ask", data)
    if not repeat.get("decision_cache", {}).get("hit") or repeat["answers"] != result["answers"]:
        raise RuntimeError("Expected identical cached Flash decision")
    print(cap, expected, "Flash", row["flash"], "Text", row["text"], "cache hit verified")


def main():
    health = local_json("GET", "/health")
    if health.get("decision_provider") != "clef" or health.get("decision_model") != "clef-flash":
        raise RuntimeError("Expected Clef Flash")
    bounds = validate_bounds(health["effort_bounds"])
    cases = {case["id"]: case for case in CASES}
    for cap, name in (("medium", "supplied_summary"), ("high", "table_format"),
                      ("xhigh", "risk_review"), ("max", "boot_recovery"), ("low", "literal_reply")):
        probe(cases[name], bounds, cap, Path(jev.STATE) / PROBE_LOG,
              health.get("clef_profile") == clef_compact.PROFILE)


if __name__ == "__main__":
    main()
