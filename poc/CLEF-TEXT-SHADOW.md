# Historical shadow experiments

Use [the live observer guide](../CLEF-TEXT.md) for Sol and Astra. These experiments use the historical prompts and frozen reference sets. Keep measurements outside Git.

## Reproduce the comparisons

On the matching Mac, set `out` to the private directory that contains `refs` and `effort-refs` from the [first study](CLEF-TEXT-PROMPTS.md#reproduce). Each new score directory must be unused. Reference collection resumes after verifying the settings and per-case input hashes. Only the local Flash endpoint and the Core ML worker are used.

```sh
export JEV_DECISION_PROVIDER=clef
python3 -B poc/clef_text_references.py --native-caps --output "$out/native-caps"
python3 -B poc/clef_text_references.py --medium-check --output "$out/medium-check"
for stage in development depth existing native medium
do
  python3 -B poc/bench_clef_confidence.py --refs-root "$out" --output "$out/scores-$stage" --stage "$stage"
done
```

The two development batches compare prompt variants. The remaining batches measure the locked collector prompts. There is one warm-up per cap and variant. Timing covers a warm worker call, including local communication. Each batch contains per-case decisions, scores, timings and input hashes alongside its summary. No task text is written to these files.
