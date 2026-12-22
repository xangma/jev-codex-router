# Held-out routing comparison

The pilot covers qutebrowser stylesheet dependency analysis, qutebrowser request-header configuration and Navidrome Last.fm constructor defaults. Each task runs twice per arm in a fresh offline copy of its public repository. The three arms use the same gateway, issue, tools, time budget, hidden verifier and correction prompt.

| Arm | Executing model and effort |
| --- | --- |
| Auto | Clef chooses GPT-6.2 Sol or GPT-6.3 Astra with an effort ceiling of high. Eligible tool continuations can reuse its route lease. |
| Fixed Astra | GPT-6.3 Astra high on every request |
| Fixed Sol | GPT-6.2 Sol high on every request |

The experimental adapter runs on a temporary loopback port with its own private state. It uses the installed Clef classifier and a fresh cache key per workflow. Every model response, including tool continuations and the correction, goes through that arm. The everyday Auto picker keeps its configured Sol model. The benchmark requires Python 3.11+, Docker and the installed gateway. On macOS it reads the installed Clef launch agent. Elsewhere it reads the existing Clef endpoint, model and key-file settings from the environment.

## Adaptive effort comparison

To measure the [adaptive profile](../CLEF.md#adaptive-effort), configure a
range with at least two available levels. Use a new private campaign directory
and the dataset below. Replace the freeze command with

```sh
python3 poc/heldout_routing.py freeze "$campaign" --bank "$dataset/v2" --adaptive
```

Continue with the same controls, checks and scoring steps below. The two
arms use the selected model. The `auto` arm adapts effort and `fixed` always
uses the highest permitted effort. Freeze again in a fresh directory after
changing the selected model, version, levels or bounds. Use `--live` only
with permission to spend model allowance.

Compare first-pass and eventual passes, corrections, cache read percentage,
elapsed time and executor credits per verified pass. Unpriced models keep
unknown cost. If you have verified rates, supply uncached input, cached input
and output credits per million tokens when scoring offline.

```sh
python3 poc/score_routing.py "$campaign" --credits-per-million "$input_rate" "$cache_rate" "$output_rate"
```

## Prepare and verify

Use the `v2` directory from Scale AI's public SWE-bench Pro OS release at Git commit `66f92766bba642462d4bbe5479e83f91f9211862`. The runner verifies the selected task files against the release checksums and uses immutable container digests. Pick a private campaign directory outside the repository. [Dataset revision](https://github.com/scaleapi/SWE-bench_Pro-os/tree/66f92766bba642462d4bbe5479e83f91f9211862/v2)

```sh
python3 poc/heldout_routing.py freeze "$campaign" --bank "$dataset/v2"
python3 poc/heldout_routing.py controls "$campaign"
python3 poc/heldout_routing.py check "$campaign"
```

Each hidden verifier must fail on the original code and pass on the reference patch. The failing original must exercise a required fix test while preserving the required regression tests. For a Go task with no required regression tests, the verifier can also prove failure when its own patched test file fails to compile on an undefined API. The receipt records the symbol and preserves the list of tests that could not run. The model receives only the issue and an offline workspace. Hidden tests and reference fixes stay in the separate verifier. The runner preserves test results, patches and measurements in the campaign directory.

## Run and compare

```sh
python3 poc/heldout_routing.py run "$campaign" --live
python3 poc/heldout_routing.py report "$campaign"
python3 poc/score_routing.py "$campaign"
```

Only `run --live` uses model allowance. For a single workflow, add `--trial` with an ID from the frozen manifest. Each attempt has up to 12 model responses and eight minutes of agent time. A failed hidden check permits one correction in the same workspace with the full conversation and a fixed feedback message. Restarting the runner skips previously started trials. An interrupted trial contributes an unknown result.

Campaigns frozen with deadline-aware grading verify the working patch when the agent budget expires during a response. That request contributes unknown usage. Earlier transport timeouts still produce an unknown outcome. Frozen runs retain the behavior of their recorded source revision.

In `report.json`, `paired_auto` compares Auto with each fixed arm on the same task and repetition. A win means Auto passed and the fixed arm failed. Read first-pass and eventual results together with corrections and the Auto-minus-fixed elapsed time, input tokens and output tokens. The trial records show the model and effort mix, per-model usage, and classifier time and usage. Elapsed time includes model requests, tool work and hidden verification. Missing token counts stay unknown. Token counts measure usage. ChatGPT allowance savings would need separate measurement.

`cost-report.json` applies the published Standard Codex credit rates to each executor response, including corrections. Its arm totals include failed workflows. Credits per verified pass require complete usage and a known outcome for every scheduled workflow in the arm. When a stream fails, `matched_costs` compares only pairs where both arms have complete measurements and reports the denominator. The report also gives the observed subtotal and coverage, paired credit differences, and elapsed time including the local classifier. Scoring reads the original trial receipts and can be repeated offline. [Codex credit rates](https://learn.chatgpt.com/docs/pricing)

The frozen assignments, instructions, code hashes, grader receipts and image digests are in `manifest.json` and `controls/`. Treat the per-task differences as pilot observations.
