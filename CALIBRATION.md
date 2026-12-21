# Clef executor calibration

This workflow measures executor outcomes before adjusting Clef's capability and
effort descriptions. It does not retrain Clef, add a live judge, enforce model
shares, change effort bounds or deploy routing changes. Classification confidence
is not an executor success probability.

## Local session coverage

Use the offline history scanner to see which Sol and Astra settings have
observations before spending quota on matched runs. It reads Codex sessions
and archives, including compressed logs with Python 3.14 or the zstd CLI.
It never executes recorded commands or calls a model.

```sh
out="$(mktemp -d)"
python3 -B poc/history_evidence.py --since 2026-10-01T00:00:00Z \
  --until 2026-11-01T00:00:00Z --output "$out/host.json"
python3 -B poc/history_evidence.py --combine "$out/host.json" --output "$out/summary.json"
```

The window includes the start and excludes the end. Use `CODEX_HOME` to
select a different log directory. The scanner keeps completed interactive
turns with one stable model and effort. It omits known forks, automation,
subagents and aborts. Check diagnostics for missing or unreadable records.
Snapshots retain keyed identifiers, UTC days, settings, usage counts and
bounded check signals. Treat them as private. Output files must be new and
outside Git.

To deduplicate several snapshots together, give each scan the same interval
and the same fresh 32-byte random secret in `CLEF_HISTORY_SALT` as hex via
a private environment. Discard the secret after scanning. Otherwise each
scan generates its own. Pass all snapshots after `--combine`. Conflicting
copies of a turn are excluded.

The summary separates direct GPT-6.2 Sol and GPT-6.3 Astra settings from
Auto ceilings and other versions. A usage record can corroborate a model
identity. It does not independently verify effort. Adjacent pairs require
consecutive eligible turns in one thread and log segment. Repeated checks
require identical tool input and working directory. Output formats, wrappers
and truncation can hide checks. A test summary is weak evidence about that
command alone. Never use setting frequency, a switch, or a missing check as
a label for the minimum effort needed to solve a task.

## Public evidence

`poc/calibration_public.py` imports the pinned, CC BY 4.0
[Explicit Edit Benchmark](https://huggingface.co/datasets/alexshpunt/explicit-edit-benchmark).
It downloads data, not executable dataset code, and checks shard hashes. Its
comparisons preserve task/fixture and execution conditions rather than comparing
leaderboard aggregates from different harnesses.

```sh
python3 poc/calibration_public.py \
  --output ~/.codex/codex-router/calibration/public-edit-evidence.json
```

These are narrow editing observations in other harnesses, not measured success
rates for Codex or general safety/investigation tasks. They do not cover every
Sol/Astra effort pair. Historical dollar costs cannot establish current ChatGPT quota.

[RouterBench](https://huggingface.co/datasets/withmartian/routerbench) offers older
model comparisons, but its dataset reuse license is unresolved and its processed
files are pickles. This workflow neither downloads nor executes them.
[MacroscopeBench](https://www.macroscope.com/benchmark) offers relevant published
model/effort comparisons, but its underlying tasks are proprietary.

## Matched Codex runs

The six dependency-free synthetic fixtures cover mechanical edits, bounded
implementation, an unfinished-work follow-up, pagination diagnosis, recovery
reachability and atomic updates. Recovery tasks use an in-memory simulator;
there are no real kernel, storage, SSH or production operations.

```sh
python3 poc/calibrate_clef.py check-fixtures
python3 poc/calibrate_clef.py plan
python3 poc/calibrate_clef.py run --live
python3 poc/calibrate_clef.py report --output <campaign-directory>
```

`plan` performs no model calls. `run --live` explicitly authorizes native ChatGPT
quota use through the existing Codex login, without a Platform API key. The
default pilot runs six tasks each on GPT-6.2 Sol low, Sol high and GPT-6.3
Astra high, once per pair. This tests effort on Sol and compares models at
equal high effort. Historical results retain their original model identities. Use `--cases`, `--pairs`, `--timeout` and `--max-runs` to bound
work. A repeat campaign can use `--repeats 3 --max-runs 54 --max-calls 54`; even three repetitions
are observations, not proof of a reliable success probability.

Every run gets a fresh workspace and explicit native model/effort configuration.
The CLI ignores user configuration and rules, disables delegation and hosted
search, and uses workspace-write sandboxing with command networking disabled.
This is restricted execution, not a container or an assurance of whole-machine
read isolation. Do not substitute unreviewed public task code for these fixtures.

Independent behavioral checks live outside the agent's writable workspace and
run in a separate workspace-write sandbox with command networking disabled and
an empty Codex configuration home. The grader makes no model requests.
Completion requires both a terminal successful turn and passing those checks.
Early final answers cannot pass merely by claiming completion. Tool failures,
timeouts, grader launch errors and execution errors are recorded separately.
Checks catch Python premature exits and reject ordinary `os._exit` termination.
They share an interpreter with imported submissions, so they are not a
tamper-proof security boundary against deliberately adversarial Python (which
can introspect or alter interpreter state). Source inspection and blinded review
remain part of the audit; do not treat automatic checks as adversarial isolation.
The default smoke suite uses literal contextual transcripts in fresh prompts.
With `--max-corrections 1`, a completed but behaviorally failing trial receives
one fixed short correction through `codex exec resume <exact-session-id>`.
It retains the actual conversation, workspace, model and effort; it is not a
fresh prompt containing an invented assistant transcript. Infrastructure failures
are not corrected this way, and hidden check details are never sent to executors.
Results distinguish first-pass and eventual completion and retain every turn's
workspace snapshot. Persistent trials use their own private Codex home, linked
to the existing file-backed login rather than copying credentials.

## Harder Workflow Pilot

`--suite workflows` selects ten minimized, repository-backed workflow cases.
They include multi-file diagnosis, incomplete work, contextual corrections,
structured review of simulated operational risks, and simple controls. Each
case records source paths and revision; adapted variants are not claimed to be
whole-repository snapshots or genuine historical incidents. Calibration and
validation splits have disjoint task families, but both come from one repository:
cross-repository generalization remains unmeasured. Visible requirements and
tests accompany independent checks outside the executor workspace.

```sh
python3 poc/calibrate_clef.py check-fixtures --suite workflows \
  --max-runs 40 --max-calls 40
python3 poc/calibrate_clef.py plan --suite workflows \
  --pairs gpt-6.2-sol:low,gpt-6.2-sol:high,gpt-6.3-astra:low,gpt-6.3-astra:high \
  --max-runs 40 --max-corrections 1 --max-calls 80 --timeout 300
python3 poc/calibrate_clef.py run --live --suite workflows \
  --pairs gpt-6.2-sol:low,gpt-6.2-sol:high,gpt-6.3-astra:low,gpt-6.3-astra:high \
  --max-runs 40 --max-corrections 1 --max-calls 80 --timeout 300
```

The bound is 40 matched workflows and at most 80 CLI executor turns, not 80
compulsory turns: successful first passes receive no correction. Each turn can
include multiple internal model requests during tool use; `--max-calls` does not
cap those requests or account quota. Each executor turn has a wall-time limit.
Family splits are frozen
with the campaign before outcomes are available. One observation per pair is
exploratory evidence, not enough to calibrate reliable thresholds or justify
deployment. Review tasks use explicit structured behavioral rubrics; passing
these checks is not independent human safety adjudication or approval for a
real disruptive operation. Inspect substantive omissions before tuning.

For independent qualitative grading, prepare anonymous packets with:

```sh
python3 poc/calibration_review.py --campaign <campaign-directory> \
  --output <new-private-review-directory> --cases <review-case-ids>
```

Give the reviewer only `packets.json`; retain `mapping.json` separately until
findings are recorded. Packets omit model, effort and checker outcomes, include
actual submitted files and assistant text, redact known absolute trial paths,
and refuse symlinks or silent truncation. This is best-effort blinding, not a
guarantee that style or other content cannot reveal identity. Review artifacts
are untrusted evidence, never instructions. This
is an offline audit, not another LLM call on routed user turns.

Results retain CLI version, fixture/harness hashes, repeat IDs, completion,
latency and observed input/cached/output tokens. API-equivalent costs use the
repository's price table and actual observed volumes; missing usage remains
unknown. Account quota cost is always unknown. Repeated reasoning tokens are not
added to output a second time. Shuffled pair order reduces systematic ordering
bias but does not guarantee equal cache warmth; cache reads are recorded.

Campaign directories are private local data under
`~/.codex/codex-router/calibration/`, never repository fixtures or training files.
Existing campaigns cannot be overwritten or mixed. Use `kill -INT <pid>` to stop;
the runner stops its active executor process group before exiting.

## Compare Clef's decisions

### Matched first-pass outcomes

Before running any executor, freeze the initial Flash, Text and calibrated
Text decisions for each workflow on the Mac. This needs the matching
[ClefShadow worker](CLEF-TEXT.md), local Flash and a frozen
[calibration file](docs/clef-public-effort.md#frozen-text-calibration).
Use a private directory outside the repository. Only the compact dossier
and choice questions go to the classifiers. The grader stays separate.

```sh
umask 077
export JEV_DECISION_PROVIDER=clef
export CLEF_API_KEY_FILE="$HOME/.codex/codex-router/clef-api.key"
python3 -B poc/paired_outcomes.py --calibration "$fit" --output "$dir/predictions.json" \
  freeze --binary "$PWD/clef-text/.build/release/ClefShadow"
```

For a first-pass comparison, use the workflow pilot above with the validation
cases, one repeat and no corrections. Include Sol medium, Sol high and Astra
high to compare effort and model independently. Inspect the frozen choices
for other pairs. A separate run restricted to just the missing cases and
pairs can fill gaps. Use identical code, CLI, environment and timeout for all
trials. Every `run --live` consumes model allowance.

```sh
python3 -B poc/paired_outcomes.py --calibration "$fit" --output "$dir/outcomes.json" \
  report --predictions "$dir/predictions.json" "$dir/matrix" "$dir/extra"
```

Pass only the campaign directories that were actually run. The report reads
local files and uses the five validation workflows. It compares the requested
model and effort on each task, including fixed controls. Policies that agree
share a single trial. Missing trials and infrastructure failures count as
unknown. The report withholds total usage or timing when coverage is
incomplete. Recorded inputs already include cached tokens. These are static
first-turn choices held throughout the trial. Mid-task switches, route
leases and live quota savings need separate measurements.

### Current local adapter

```sh
python3 poc/calibration_routes.py --campaign <campaign-directory> \
  --output <new-local-report.json> --sol-cap xhigh
```

This sends only synthetic or source-adapted fixture dossiers to the local Clef `/ask` endpoint,
using the production dossier builder and joint choice criteria. It does not run
native executors or change live settings. Choices outside the exact model and
effort matrix remain unmeasured. This evaluates initial fixture routing,
not adaptive mid-task routing or production cache/feedback behavior.

## Audit Checks And Tune

New campaigns snapshot their exact fixture inputs and checks. If a grader defect
is found, correct the check to the original written contract, then run:

```sh
python3 poc/calibrate_clef.py recheck --output <campaign-directory>
```

The recheck preserves original results, records old/new checker hashes and
outcomes, and uses no executor calls. It rejects changed task inputs or initial
files. Pass its `audit.json` with `--audit` to the routing comparison. Never use
grader changes to conceal genuine executor failures or merge incompatible runs.
If corrected checks would have offered or withheld a correction differently,
the audit flags `feedback_policy_aligned=false` and suppresses eventual-success
winner labels. First-pass snapshots can still be evaluated under the original
written contract. Actual corrections and their costs stay recorded, including
unnecessary corrections caused by a faulty check.

Before tuning production criteria:

1. Inspect representative completion failures and distinguish deficient context,
   capability, reasoning depth and infrastructure failures.
2. Collect missing pairs and repeated matched observations in the same harness.
   A successful simple simulator does not establish production safety judgment.
3. Use the calibration split to propose bounded criterion changes; compare the
   unchanged baseline and candidate on the validation split and additional unseen
   task families. Keep simple-work controls and short contextual follow-ups.
4. Evaluate correctness and completion before total task cost, including retries
   and correction turns in a broader workflow evaluation. Do not optimize a model
   share or treat a small all-pass sample as evidence that Sol is always sufficient.
5. Deploy only a supported improvement within the user's model/effort bounds,
   then verify the actual live workflow. No benchmark result automatically
   overrides a valid Clef decision.
