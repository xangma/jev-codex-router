# Historical short prompt experiments

These scripts target the historical menu. Use [current replay](../docs/clef-routing.md) to compare Sol and Astra. Keep the reference and candidate runs outside Git.

## Reproduce

Use an isolated historical setup with the original menu and local executor configured. The first command measures Flash directly and can resume in its own directory. The second runs the frozen prompts on validation and fresh cases, plus the earlier Text baselines on fresh cases. Each Text run requires a new directory outside Git.

```sh
export JEV_DECISION_PROVIDER=clef
out="$HOME/.local/share/clef-text-shadow/experiments/$(date +%Y%m%d-%H%M%S)"
python3 -B poc/clef_text_references.py --output "$out/refs"
python3 -B poc/tune_clef_text.py --refs "$out/refs" --output "$out/evaluate" --evaluate
```

To repeat the development search, reuse the same reference directory.

```sh
python3 -B poc/tune_clef_text.py --refs "$out/refs" --output "$out/search" --variants \
  direct short contrast explicit verbs minimal split-intent split-complexity split-direct \
  boundary fixed simple budget scope known routine remaining judgment difficulty work \
  uncertainty clarity resolved skill reasoning
```

To reproduce the separate follow-up, use the preceding native references for development and a separate reference set for the 24 targeted tasks.

```sh
python3 -B poc/tune_clef_text.py --refs "$out/refs" --output "$out/effort-dev" \
  --profiles wide --variants split-hazard split-consequences split-depth
python3 -B poc/clef_text_references.py --effort-check --output "$out/effort-refs"
python3 -B poc/tune_clef_text.py --refs "$out/effort-refs" --output "$out/effort-test" \
  --profiles wide --splits effort --variants split-hazard split-complexity boundary
python3 -B poc/tune_clef_text.py --refs "$out/refs" --output "$out/effort-replay" \
  --profiles wide --splits validation fresh --variants split-hazard
```
