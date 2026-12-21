# Clef Text shadow benchmark

Flash selects the execution model and effort. Text observes fresh decisions
asynchronously. For the current Sol/Astra experiment, use [the paired replay
instructions](docs/clef-routing.md). Keep all observations, benchmark
reports and fitted calibration files in private storage outside Git.

## Live observation

The adapter sends a copy of the classifier input and reference labels through
a nonblocking, private Unix socket. It never reads a response or sends the Flash
key. The worker receives only state and questions. Flash retains control of
execution. The separate `jev-router.shadow` switch forces baseline execution.

For `sol-astra-v1` the worker gets exactly the same model, effort and reuse
questions as Flash. The collector resolves fixed choices from the original bounds
and records no joint probability for independent choices. Older observations
are grouped by their historical prompt version. Update the worker and collector
together before enabling the new adapter. Older collectors cannot decode the
new question set.

The collector records allowlisted choices, the top route score when available, prompt version, Sol cap, timing, token counts and status in the bounded, owner-only `~/.codex/codex-router/clef-text-shadow.jsonl`. It omits prompts and criteria. Exact cache hits and reused decisions do not run the worker. Missing or busy collectors and frames above 60 KiB can drop observations. The Swift encoder can trim the state when a request fills 2,048 tokens, so the worker conservatively skips even exact fits. The report counts skip reasons separately and measures agreement only on completed pairs. The report separates caps and prompt versions in `by_prompt`. Older entries without this metadata are grouped as unknown. Score thresholds are diagnostic only. The collector never uses them to change a decision.

The optional `python3 -B poc/check_clef_shadow.py` sends five synthetic decisions and repeats them through the local adapter. It checks the worker log against the Flash answers and verifies cache hits. It requires the local Clef Flash profile. The observer puts flagged probes into the separate owner-only `clef-text-shadow-probes.jsonl`, excluded from live statistics.

From the checkout, inspect the current sample without running inference.

```sh
python3 poc/bench_clef_shadow.py --report-live
launchctl print "gui/$(id -u)/com.xangma.clef-text-shadow"
```

Pause observation for this login or resume it with the existing job definition.

```sh
launchctl bootout "gui/$(id -u)/com.xangma.clef-text-shadow"
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.xangma.clef-text-shadow.plist"
```

To keep it stopped across logins, use `launchctl disable "gui/$(id -u)/com.xangma.clef-text-shadow"` before bootout. Use `launchctl enable` with the same label before a later bootstrap. No adapter restart is necessary to pause or resume.

## Optional score calibration

The collector accepts an optional `--calibration /path/to/calibration.json`
from the [offline calibration run](docs/clef-public-effort.md#frozen-text-calibration).
It adds a separate suggestion after the existing Text inference. The scorer
uses the Python standard library. The worker, live Flash decision and lease
stay unchanged. No artifact is loaded by default.

For an isolated collector test on the Mac, point the state directory at
a new private directory so the process cannot replace the active socket.

```sh
state="$(mktemp -d /tmp/clef-observe.XXXXXXXX)" &&
MODEL_ROUTER_STATE_DIR="$state" JEV_DECISION_PROVIDER=clef \
  python3 -B server/shadow_collector.py --calibration "$out/calibration.json"
```

Only frames addressed to that private socket reach this foreground test.
Stop it with Ctrl-C. The normal collector and adapter require no restart
for offline training or evaluation.

The observer requires the original native Sol/Astra prompt and the same
effective menu and ceiling used in training. Train a separate artifact for
a different supported ceiling. Unknown tools, tool batches, images, missing
distributions and incompatible menus retain the raw pair. The log includes
the artifact fingerprint, calibration status, suggested route and scoring
time for successful calibration. No feature values or input excerpts are
logged. `poc/bench_clef_shadow.py --report-live` groups pairs by fingerprint
under `by_calibration` and counts skipped pairs as unchanged Text.

## Reproduction

On an Apple Silicon Mac with Xcode, Python 3.11+ and a working [Clef profile](CLEF.md), build the separate SwiftPM command. The first run downloads and verifies the pinned model files. Core ML compilation can take several minutes.

```sh
./script/build_and_run.sh --verify
./script/build_and_run.sh --plan
export JEV_DECISION_PROVIDER=clef
out="$HOME/.local/share/clef-text-shadow/runs/$(date +%Y%m%d-%H%M%S)"
bin="$PWD/clef-text/.build/release/ClefShadow"
python3 poc/bench_clef_shadow.py --binary "$bin" --output "$out/native"
python3 poc/bench_clef_shadow.py --binary "$bin" --mode auto-local --output "$out/local"
python3 poc/bench_clef_shadow.py --binary "$bin" --compact-text --output "$out/compact"
```

Auto Local requires a configured [local executor](LOCAL-AUTO.md). Match the installed Sol model by exporting `CLEF_SOL_MODEL` if using a different profile. Results depend on the active effort bounds. Each run requires a fresh destination outside any Git worktree.

For first-time live setup, the installed adapter must include this branch's `server/jev_server.py` observer hook and `server/clef_text_shadow.py`. The existing adapter installer copies both. Preserve any local runtime customizations when deploying. Run `python3 script/install_shadow.py` once after the release build to install just the collector and worker as a per-user LaunchAgent. The collector uses the default private router state directory. Verify a paired decision in the log. A worker-only check does not prove the installed adapter has the hook.
