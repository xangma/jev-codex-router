# Offline Clef effort replay

This experiment measures how well a single local decision can select effort.
It leaves the serving configuration alone. The classifier sees a bounded
router state and a menu of Sol and Astra choices. No executor or public task
code runs. Keep the datasets, predictions and fitted parameters outside Git.

## Reproduce

Run at the repository root with Python 3.11 or newer. Preparation needs
PyArrow. Scoring needs NumPy. Configure the local Clef Flash endpoint on
loopback and build the matching Core ML worker as described in
[CLEF-TEXT.md](../CLEF-TEXT.md). Use a new directory for each run.

```sh
umask 077
export JEV_DECISION_PROVIDER=clef
dir="$HOME/.local/share/clef-bench/public-$(date +%s)"
python3 -B poc/prepare_public_effort.py "$dir" --cap max
export CLEF_API_KEY_FILE="$HOME/.codex/codex-router/clef-api.key"
python3 -B poc/public_effort_replay.py "$dir/inputs.json" "$dir/flash.jsonl" flash
python3 -B poc/public_effort_replay.py "$dir/inputs.json" "$dir/text.jsonl" text ordered next \
  --binary "$PWD/clef-text/.build/release/ClefShadow"
# Optional two-choice Text control. Leave the other questions unchanged.
python3 -B poc/public_effort_replay.py "$dir/inputs.json" "$dir/binary.jsonl" binary \
  --binary "$PWD/clef-text/.build/release/ClefShadow"
python3 -B poc/score_public_effort.py "$dir" --output "$dir/comparison.json"
PYTHONPATH=poc:server python3 -B -m unittest poc/test_public_effort.py
```

Only `inputs.json` and the matching source are needed on the Mac. Return all
prediction files to the preparation directory for scoring. Replay can resume
an intact partial output with identical inputs and code. The scorer rejects
missing, duplicate and mismatched predictions. The two classifiers can run
concurrently, which measures shared-host latency. Run them consecutively to
measure isolated latency. Compare one measured invocation per unique state
after warm-up, excluding startup and adapter queues. For an xhigh ceiling,
start a new preparation with `--cap xhigh` and repeat both classifiers.

## Evidence

- [JevAgentHarness coding-agent-decisions](https://huggingface.co/datasets/JevAgentHarness/coding-agent-decisions)
  has CC BY-NC 4.0 logs with third-party terms described on its card.
  Follow its attribution and Terminal-Bench licence guidance.
  Codex's TASK contains only an environment envelope. Recover the initial
  request by task ID from the first step of another harness, preferring dsh,
  then pi, then mswe. Keep the recorded latest tool name and result. Omit
  tool arguments, other harness actions, unavailable context and all labels.
  Replay every eligible Codex observation and a deterministic sample of up
  to three steps for each additional eligible task. See the preparation
  script for topic exclusions. Only tasks with recoverable prompts and
  numeric Jev probabilities are eligible.
- [Beam Effort Curve](https://huggingface.co/datasets/dmartine/beam-effort-curve)
  is Apache-2.0. Use its main runs and the original first request only.
  Apply the same bounded user-request projection as live routing. Exclude
  tests, expected outputs, schemas outside the user message and all results.
  Use the recorded Beam answers only through grader correctness and completion
  tokens. Average attempts per task before averaging tasks. Beam outcomes
  estimate what happened with that executor under its own budget.

## Comparisons

The `text` and `flash` questions match exactly. `ordered` rewords effort
descriptions and `next` emphasizes the next action. The optional `binary`
control restricts both models to medium and high. All full-range variants keep
the same state, effort menu, lease and model questions. Model selection can
still change when the other question changes in the shared pass.

The scorer assigns whole tasks to five folds within each harness group or
Beam category. All instances of a task stay together. Fit separate models
for tool steps and user requests. Predict each fold from the other four.
Each task gets equal total training weight. Input features are centered log
probabilities for the three local choices plus the router's error flag.
No task name, category, outcome, timestamp or future state enters a feature.
An additional transfer check holds out the entire Codex subset or each Beam
category in turn. Paired percentile intervals resample tasks with fitted
predictions fixed. They omit training and model-generation uncertainty.

- `mode` and `ordinal` learn Flash's four cumulative effort boundaries with
  regularized logistic regression. Decode the mode for exact agreement or
  median for absolute error. `prior` predicts the training fold's most common
  Flash effort with no input signal. A severe undershoot is two or more
  levels below Flash.
- `public` on tool steps learns the threshold p(hard) ≥ 0.5 with balanced
  class weights. Low and medium count as routine. High or above counts as
  hard. If the predicted side differs from the original decision, move
  just to the boundary. Compare balanced accuracy, hard recall and false
  escalations. The label reflects another classifier's opinion about a
  step and cannot establish minimum sufficient effort.
- `public` on user requests estimates each level's loss in pass rate from
  the best observed level for the same training task. Select the lowest
  effort within two predicted percentage points of the best level. This
  tolerance is an experimental choice. Compare with each fixed effort.
  No calibrated policy changes the chosen executor or lease.
- The exploratory `text_floor` check keeps whichever effort is higher
  between raw Text and public calibration. This comparison was added
  after examining category transfer and needs fresh validation.

Use independent Sol and Astra outcomes before changing live routing.

## Frozen Text calibration

Fit portable coefficients for the optional observer with NumPy. The scorer
uses the original compact Text prompt. The alternate prompts and binary
control are optional for this run. Reuse the inputs, targets and paired
Text and Flash predictions above, or run just the `text` variant for Text.

```sh
umask 077
out="$HOME/.local/share/clef-bench/calibration-$(date +%s)"
python3 -B poc/calibrate_text.py "$dir" --output "$out"
PYTHONPATH=poc:server python3 -B -m unittest poc/test_public_effort.py \
  poc/test_bench_clef_shadow.py server/test_clef_calibration.py server/test_clef_text_shadow.py
```

Keep both output files private. `report.json` contains five-fold predictions
in aggregate, with whole tasks held out. The transfer test holds out each
Beam category or the Codex and other harness groups in turn. Report coverage
alongside accuracy. Unsupported examples keep raw Text in the denominator.
When tool names are disjoint across harnesses, all those tool observations
are uncalibrated. Paired intervals use equal task weights. The policy was
chosen after exploring this benchmark, so reserve new tasks for confirmation.

The separate `calibration.json` is fitted on all tasks after evaluation.
The observer uses the Text scores for effort, model and lease, the tool
error flag, counts derived from the request and latest result, and tool
and process status flags. It never receives future actions or outcome labels
as features. Fit separate regularized logistic regressions for initial
requests and tool steps, giving each task equal total weight. Each fit
predicts Flash's Astra choice and one score per effort. The training targets
come from Flash. Jev difficulty and Beam outcomes are independent checks
on the effort decisions. Neither measures actual Sol or Astra success.

Choose Astra at an estimated probability of at least one half. The effort
choice minimizes expected loss using the one-vs-rest scores. A mismatch
costs one unit. Add half a unit for an undershoot of two or more levels,
a quarter for an overshoot of that size, and a quarter for crossing from
high or above to below high. On user turns retain the higher of the raw
and calibrated effort to limit downgrades on unfamiliar categories. These
weights are experimental. Check extra Astra selections, missed Astra cases,
task-weighted hard recall, specificity and Beam token use before interpreting
any change in agreement.

See [observer options](../CLEF-TEXT.md#optional-score-calibration) for
isolated shadow use. The next validation needs fresh tasks and measured
executor outcomes, especially on difficult work and the top effort levels.
