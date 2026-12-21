# Native Auto routing

The goal is to reduce time spent waiting for a fresh local routing decision while
keeping model capability and effort separately measurable. Flash selects both in
one System One request. The benchmark compares it with a joint menu using
the same Sol and Astra models.

## Reproduce the comparison

Use a configured local Clef Flash installation as described in [CLEF.md](../CLEF.md).
Run from the repository root with the Sol version that the local adapter reports.
For Text replay build the [optional worker](../CLEF-TEXT.md) first.
The script reads the active effort bounds and takes one snapshot of the adapter's
compatible aggregate feedback. It uses the synthetic cases in
`poc/clef_prompt_cases.py`. It never invokes an executor.

```sh
out="$HOME/.local/share/clef-bench/$(date +%s)"
JEV_DECISION_PROVIDER=clef python3 -B poc/bench_clef_latency.py \
  --effort-cap xhigh --output "$out"
JEV_DECISION_PROVIDER=clef python3 -B poc/replay_clef_text.py \
  --pairs "$out" --output "$out-text" --binary "$PWD/clef-text/.build/release/ClefShadow"
```

Each pair uses the same task, bounds and feedback source. Variant order alternates.
The first pair warms the service and is excluded. The local HTTP timing bypasses
both the exact result cache and route leases. Inspect the private summary for
model agreement, effort agreement and missed Astra cases before adopting a change.
Replay the same cases after any prompt change. These checks cannot establish
executor quality or end-to-end savings.

The replay verifies each compact Flash input hash before scoring Text. Model
expectations are synthetic policy examples. Agreement with Flash measures
imitation. A quality evaluation still needs verified tasks compared with fixed
Sol and fixed Astra. The separate held-out runner uses high effort for both fixed
models and a high ceiling for Auto. Its executor calls require quota.
