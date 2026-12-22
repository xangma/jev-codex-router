"""Price a held-out routing campaign from its original executor receipts."""
import argparse
from collections import defaultdict
import math
from pathlib import Path
import sys

import heldout_routing as pilot

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from report_routing import CREDIT_RATE_DATE, CREDIT_RATES, token_credits


def complete_sum(values):
    return sum(values) if values and None not in values else None


def score(manifest, results, credits_per_million=None):
    report = pilot.report(manifest, results)
    profile = manifest.get("adaptive_effort")
    rates = CREDIT_RATES
    if credits_per_million is not None:
        pilot.swe.require(profile and len(credits_per_million) == 3 and
                          all(math.isfinite(v) and v >= 0 for v in credits_per_million),
                          "supply three nonnegative rates for a single-model adaptive campaign")
        rates = {profile["model"]: credits_per_million}
    results_by_id = {result["id"]: result for result in results}
    arms = defaultdict(list)
    blocks = defaultdict(dict)
    for row in report["trials"]:
        arms[row["arm"]].append(row)
        blocks[row["case"], row["repeat"]][row["arm"]] = row
        result = results_by_id.get(row["id"])
        calls = result["calls"] if result else []
        costs = [token_credits(call["model"], call.get("usage"), rates=rates) for call in calls]
        known = [cost for cost in costs if cost is not None]
        row["priced_calls"] = len(known)
        row["observed_credits"] = sum(known) if known else None
        # The final failed request can be missing from the saved calls.
        complete = (result and not result.get("infrastructure_error")
                    and result.get("requested_calls", len(calls)) == len(calls))
        row["credits"] = complete_sum(costs) if complete else None

    report["credit_rate_date"] = CREDIT_RATE_DATE if credits_per_million is None else None
    report["credit_basis"] = "Standard Codex executor rates per observed model, including corrections"
    if profile:
        report["adaptive_effort"] = profile
        report["credits_per_million"] = rates.get(profile["model"])
        if credits_per_million is not None:
            report["credit_basis"] = "Supplied executor rates per million tokens, including corrections"
    report["arms"] = {}
    for arm, rows in arms.items():
        passes = sum(row["eventual"] == "PASS" for row in rows)
        graded = sum(row["eventual"] in ("PASS", "FAIL") for row in rows)
        total = complete_sum([row["credits"] for row in rows])
        observed = [row["observed_credits"] for row in rows if row["observed_credits"] is not None]

        def total_tokens(key):
            if any(row.get("infrastructure_error") or row.get("requested_calls") not in (None, row.get("observed_calls"))
                   for row in rows):
                return None
            return complete_sum([complete_sum([usage[key] for usage in row.get("usage_by_model", {}).values()])
                                 for row in rows])

        inputs, cached = total_tokens("input_tokens"), total_tokens("cached_input_tokens")
        report["arms"][arm] = {
            "scheduled": len(rows), "graded": graded,
            "corrections": complete_sum([row.get("corrections") for row in rows]),
            "cache_read_percent": 100 * cached / inputs if inputs and cached is not None else None,
            "first_passes": sum(row["first"] == "PASS" for row in rows), "eventual_passes": passes,
            "observed_calls": sum(row.get("observed_calls", 0) for row in rows),
            "priced_calls": sum(row["priced_calls"] for row in rows),
            "observed_credits": sum(observed) if observed else None, "credits": total,
            "credits_per_verified_pass": total / passes if total is not None and passes and graded == len(rows) else None,
            "elapsed_seconds": complete_sum([row.get("elapsed_s") for row in rows]),
            "decision_seconds": complete_sum([row.get("decision_seconds") if not row.get("infrastructure_error")
                                              and row.get("requested_calls") in (None, row.get("observed_calls"))
                                              else None for row in rows]),
        }
    matched = {baseline: [] for baseline in report["counts"]}
    for pair in report["paired_auto"]:
        block = blocks[pair["case"], pair["repeat"]]
        auto, fixed = block["auto"], block[pair["baseline"]]
        pair["auto_minus_fixed_credits"] = None
        if pair["eventual"] in ("win", "loss", "tie") and None not in (auto["credits"], fixed["credits"]):
            pair["auto_minus_fixed_credits"] = auto["credits"] - fixed["credits"]
            matched[pair["baseline"]].append((auto, fixed))
    report["matched_costs"] = {}
    for baseline, pairs in matched.items():
        summary = {"fully_priced_and_graded_pairs": len(pairs), "scheduled_pairs": len(arms[baseline])}
        for index, name in enumerate(("auto", baseline)):
            rows = [pair[index] for pair in pairs]
            credits = complete_sum([row["credits"] for row in rows])
            passed = sum(row["eventual"] == "PASS" for row in rows)
            summary[name] = {"credits": credits, "eventual_passes": passed,
                             "credits_per_verified_pass": credits / passed if passed else None,
                             "elapsed_seconds": complete_sum([row["elapsed_s"] for row in rows])}
        report["matched_costs"][baseline] = summary
    return report


def score_campaign(directory, credits_per_million=None):
    manifest = pilot.read(directory / "manifest.json")
    binding = pilot.swe.canonical_sha256(manifest)
    pilot.swe.require((directory / "manifest.sha256").read_text().strip() == binding, "manifest checksum differs")
    results = []
    for trial in manifest["schedule"]:
        folder = directory / "runs" / trial["id"]
        if (folder / "result.json").is_file():
            row = pilot.read(folder / "result.json")
        elif (folder / "started.json").is_file():
            row = {**pilot.read(folder / "started.json"), "first": "unknown", "eventual": "unknown",
                   "infrastructure_error": "started without a result", "calls": []}
        else:
            continue
        pilot.swe.require(row["manifest"] == binding and all(row.get(k) == v for k, v in trial.items()),
                          "trial receipt differs from frozen assignment")
        results.append(row)
    return {"manifest": binding, **score(manifest, results, credits_per_million)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("--credits-per-million", metavar=("INPUT", "CACHED", "OUTPUT"), nargs=3, type=float,
                        help="Explicit executor pricing for an adaptive comparison")
    args = parser.parse_args()
    directory = args.campaign.resolve()
    path = directory / "cost-report.json"
    pilot.swe.private_json(path, score_campaign(directory, args.credits_per_million))
    print(f"Saved {path}")
