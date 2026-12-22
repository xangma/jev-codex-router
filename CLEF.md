# Local Clef profile for macOS

This fork supports [Clef Flash](https://huggingface.co/cloudflare/Clef-Flash), an
Apache-2.0 open-weight decision model, through llama.cpp's native System One
endpoint. Clef selects the execution model and reasoning effort; Codex work still
runs on your signed-in ChatGPT plan. There is no hosted Jev request in this profile.

**Auto (Clef)** (`jev/auto`) selects GPT-6.2 Sol for ordinary work and GPT-6.3
Astra for difficult investigations, architecture, independent review and material
risk. Flash chooses reasoning effort separately in the same local inference.
Clef Text is an optional [shadow observer](CLEF-TEXT.md).

The picker sets the **maximum effort for both models**. The default is medium.
For example, choosing xhigh permits low, medium, high and xhigh. Either model
can use any eligible effort. A higher ceiling allows more reasoning when needed.
The hidden `auto-cheap` and `auto-deep` aliases default to low and high.

Existing Luna bounds are ignored on read. A saved Luna pin never transfers to
Astra. Existing Sol bounds still apply. An old Luna baseline or lease resolves
to Sol subject to the active bounds. The separate [Auto Local](LOCAL-AUTO.md)
profile still selects between its configured local executor and Sol.

## Adaptive effort

**Adaptive** (`jev/adaptive`) keeps one native model throughout the conversation.
Clef chooses reasoning effort from the active catalog. The first setup selects
GPT-6.3 Astra. Choose another listed native slug with `--model`.

On a machine with a populated native catalog, run these commands from this
checkout before [installing or refreshing Clef](#install-or-refresh).

```sh
bin/jev-codex-router effort-policy adaptive set
bin/jev-codex-router effort-policy adaptive show
```

The installer publishes **Adaptive (gpt-6.3-astra)** alongside the existing
Auto choices. Restart Codex and select it. Selecting the native model directly
bypasses Clef. The default picker ceiling is the highest permitted depth.
The native model's own default is the fallback if classification fails.

Each `set` replaces this profile's limits and keeps the selected model unless
you pass `--model`. The following commands illustrate separate choices.

```sh
bin/jev-codex-router effort-policy adaptive set --min medium --max xhigh
bin/jev-codex-router effort-policy adaptive set --fixed high
bin/jev-codex-router effort-policy adaptive set --model "$native_slug"
bin/jev-codex-router effort-policy adaptive disable
```

The adapter reads `clef-adaptive.json` and `native-models.json` in the router
state directory on each request. After a profile change, republish the picker
by refreshing Clef. A model change applies to all chats using this entry.
Disabling it stops those chats from routing until you select another entry.

- The catalog supplies the ordered levels, descriptions and default. Automatic
  delegation and persistent task modes stay outside the reasoning choices.
  Existing custom Clef bounds apply where relevant. A pin or explicit inline
  effort must fit both the bounds and picker ceiling. Conflicts and missing
  models return an error. Models without adjustable reasoning can use their
  native entry directly. A caller's inline effort stays in force while it is
  present in the replay. Forks and background calls can share the parent
  cache key. Each pinned branch keeps separate routing state, so it cannot
  replace the parent's effort or earlier updates.
- When you add a request before the answer is finished, Clef considers the
  combined work. The previous effort becomes the minimum while that work
  remains open. A harder request can raise effort immediately. A final answer
  or an explicit cancellation or replacement releases the minimum. Picker
  limits and explicit overrides still apply.
  The router checks the session and the sequence of user messages in memory.
  Changes to tool or developer context still require a fresh decision and
  cannot by themselves lower effort. The log records `steering` on the
  added request and `effort_floor` while the minimum applies.
  The generic gateway strips message phases. For classification, the server
  treats an unlabelled assistant message followed by tool activity before the
  next user message as progress. Explicit phases take precedence. This leaves
  the history sent to the model unchanged.
- On a matching full-history continuation with a prompt cache key and inline
  updates, new tool results can change effort before the next model call.
  In one local inference Clef judges both the change in the remaining work
  and the effort it needs. When Clef identifies new complexity but estimates
  the same effort, the router goes up one permitted level if possible.
  Lowering requires both a resolution signal and a lower estimate. Conflicting
  signals keep the current effort.
- A review uses shorter questions and keeps the ordered catalog descriptions.
  Each older task and proposal excerpt longer than 140 characters is shortened
  to its beginning and end. The current task and new tool evidence retain their
  usual budgets. The profile revision stays in the decision cache key. These
  changes affect only the classifier input. The native model sees the full
  history.
- Adaptive sets a four-second classifier timeout for turn openings and
  verified failures, and two seconds for routine progress reviews.
  A smaller `JEV_DECISION_TIMEOUT` takes precedence. A cold or unavailable
  classifier leaves the opening at the bounded model default and an ongoing
  turn at its current effort. The next eligible review can still raise it.
- The first substantive tool result can trigger a review. After successive
  unchanged decisions, skip two, four, then six informative batches between
  reviews. New progress commentary, a new tool in this turn or a verified
  check can prompt earlier review. A classifier failure keeps the current
  effort and skips four batches, then eight after another failure. Verified
  failures bypass the delay and can only hold or raise effort. Repeated
  results, short acknowledgements, polls and transport errors alone do not
  justify a change. The schedule stores offsets into the matching request
  so the next review can sample earlier evidence without retaining tool text.
- The router keeps the original request effort and appends an inline update
  after the tool batch. It replays prior updates at their original positions.
  Cache hits depend on the serving model. A changed task, prefix, contract
  or catalog revision starts a fresh decision. Models without inline updates
  keep the previous request-level behavior and skip proactive reassessment.
- The first streamed progress message shows the model and effort. Changes
  appear on the next progress message. Final-only and structured responses
  remain exact. The router strips its labels before replay. Check the local
  decision log for `auto_mode=adaptive`, `effort`, `decision_source`,
  `reassessment`, `review_trigger`, `effort_transport` and observed token
  counts in `attempts`. Compare `decision_ms` with `decision_timeout_ms`
  and `decision_timed_out` to distinguish timeouts from other fallbacks.
  A deferred check or timeout backoff uses the current
  effort. An `override` means an inline effort was supplied by the caller.
- The kill switch and shadow mode serve the highest permitted effort on
  the selected model. Shadow mode records the proposed effort in `would`.
  Native quota errors reach the caller without switching models.

Run `python3 -m unittest discover -s server -p test_adaptive_effort.py` for
offline checks. Use the [held-out comparison](poc/HELDOUT.md#adaptive-effort-comparison)
to measure quality and cost on the same tasks.

## Effort floors and ceilings

```sh
bin/jev-codex-router effort-policy show
bin/jev-codex-router effort-policy set --astra-min high --astra-max xhigh
bin/jev-codex-router effort-policy set --sol-min medium --sol-max high
bin/jev-codex-router effort-policy reset
```

Settings are stored in `~/.codex/codex-router/clef-effort-bounds.json` and apply
on the next request without a service or Codex restart. The defaults are:

```json
{
  "astra": {"min": "low", "max": "max"},
  "sol": {"min": "low", "max": "max"}
}
```

Supported values are `low`, `medium`, `high`, `xhigh` and `max`. Each effective
ceiling is the lower of the configured maximum and the picker selection.
A model whose floor exceeds this ceiling is unavailable for the request.
When both models are ineligible the router returns HTTP 400 before classification
or execution. Invalid ranges and malformed JSON also stop routing.

Bounds apply to subagents using Auto, fresh decisions, reused routes, replayed
reasoning updates and operational fallbacks. Editing them invalidates old route
leases. Alternate state directories follow the router's normal state configuration;
`CLEF_EFFORT_BOUNDS_FILE` or the CLI's `--file PATH` selects another bounds file.

## Build and download

Prerequisites: Apple Silicon macOS, CMake, Ninja, Node.js 22.19+, Python 3.11+,
Codex CLI with a working ChatGPT login, and the Hugging Face `hf` CLI.

```sh
mkdir -p ~/repos
git clone https://github.com/ggml-org/llama.cpp ~/repos/llama.cpp
cmake -S ~/repos/llama.cpp -B ~/repos/llama.cpp/build -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DGGML_METAL=ON -DGGML_ACCELERATE=ON \
  -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
  -DOpenMP_libomp_LIBRARY=/opt/homebrew/opt/libomp/lib/libomp.dylib
cmake --build ~/repos/llama.cpp/build --target llama-server -j 8
hf download ggml-org/Clef-Flash-GGUF Clef-Flash-Q8_0.gguf \
  --local-dir ~/.local/share/clef/models
```

The example uses the Homebrew OpenMP runtime. Adjust the library path for
your installation or configure `-DGGML_OPENMP=OFF`.

## Install or refresh

From this repository, with a supported Node binary on PATH:

```sh
python3 server/install-clef.py \
  --llama-server ~/repos/llama.cpp/build/bin/llama-server \
  --model ~/.local/share/clef/models/Clef-Flash-Q8_0.gguf \
  --node "$(command -v node)" --sleep-idle-seconds 300 --share-chatgpt --smoke
```

`--share-chatgpt` explicitly authorizes the local router to use Codex's native
session. `--smoke` sends one real request and consumes ChatGPT quota. Omit it for
installation without a live request. The installer validates the running Clef
profile either way; readiness alone does not prove end-to-end routing.

When moving an existing managed router to another checkout, add
`--take-over-managed-router`. This invokes the gateway's managed migration
before updating the Clef provider. It preserves the current provider selection.
Back up Codex configuration, router state, service definitions and the previous
runtime before migration. Update the [shadow worker](CLEF-TEXT.md) alongside
the adapter. Verify the running policy, the Auto picker and a fresh shadow
pair after the move. Keep the previous checkout for rollback.

Check the integration with `python3 server/clef_profile.py status`. A healthy
adapter alone does not show that Codex uses it. To keep the default provider
and start a separate Auto session, use `python3 server/clef_profile.py create`
followed by `codex -p clef`. Creation requires a registered loopback provider
and the merged Auto catalog. It writes only a new `clef.config.toml` under
`CODEX_HOME`, defaults to xhigh, accepts `--effort` and refuses to overwrite
a different profile. Use a Codex CLI supporting named file profiles.

Fully quit and reopen Codex when convenient, then select Auto (Clef). The
installer preserves your existing default model, agent preferences, and unrelated
settings. It disables installation of the router's optional helper skill pack and
automatic agent concurrency defaults. Those opt-outs are forwarded to the macOS
router service. Use this profile installer for subsequent refreshes; the upstream
installer and updater retain upstream defaults.

The model and keys stay outside the checkout. The installer backs up Codex's
configuration under `~/.codex/codex-router/clef-install-backups/`. Never publish
that directory, local state, capability URLs, or raw service logs.

## Runtime and verification

| Service | Loopback port | launchd label |
|---|---:|---|
| Clef / llama-server | 8082 | `com.xangma.clef-flash` |
| Decision adapter | 4319 | `com.thibaultsaintjean.jev-router` |
| Codex Router | 4202 | `io.github.codex-router` |

The llama.cpp router listens on port 8082 and loads Clef on demand. Its editable
presets are in `~/.local/share/clef/models.ini`; the installer preserves additional
model sections when refreshed. `--models-max 1` limits the router to one loaded
model at a time. Clef uses Q8_0, Metal offload, one slot, and an 8192-token context.

The shared preset default `sleep-idle-seconds = 300` unloads model weights and
inference memory after five minutes without inference. The router stays available; the next
request reloads the requested model. Health/model/props checks do not wake it or
reset the timer. Change the timeout using the installer's positive
`--sleep-idle-seconds` option; use `--models-preset PATH` for another preset file.
New model sections inherit the idle default unless they override it. For example:

```ini
[another-model]
model = /absolute/path/to/another-model.gguf
n-gpu-layers = 99
ctx-size = 8192
load-on-startup = false
```

Edit the preset and restart the service to publish another model:

```sh
launchctl kickstart -k "gui/$(id -u)/com.xangma.clef-flash"
```
Adding a model to llama.cpp makes it available for local clients; selecting it as
Codex's classifier also requires changing `CLEF_MODEL`, and it must support the
native `/v1/systemone` decision API.

The owner-only generated key is `~/.codex/codex-router/clef-api.key`; only a file path
appears in process arguments. Local inference disables environment proxies and
redirects. Clef uses `/v1/systemone`, not a chat-completions endpoint.

Adapter configuration persisted by the profile:

```text
JEV_DECISION_PROVIDER=clef
CLEF_ENDPOINT=http://127.0.0.1:8082/v1/systemone
CLEF_MODEL=clef-flash
CLEF_API_KEY_FILE=<private local file>
JEV_DECISION_TIMEOUT=30
JEV_BASELINE_MODEL=sol
```

`CLEF_SOL_MODEL` defaults to `gpt-6.2-sol`. Set it to `gpt-6.1-sol` to select the previous generation. The service installer preserves this selection on subsequent updates. Use `JEV_BASELINE_MODEL=sol` alongside it so the fallback follows the selected Sol model. The adapter reports both settings through `/health`.

Native Auto uses `CLEF_AUTO_POLICY=compact` by default. The adapter asks about
model, effort and safe reuse in one request. It skips fixed choices and asks
separate effort questions only when the ranges differ. The classic setting
uses a joint choice over the same Sol/Astra options and is also used by older
aliases. Neither setting offers Luna. See [the comparison](docs/clef-routing.md).

The adapter enforces the same model list and effort limits on replay, leases,
inline updates and retries. A technical fallback defaults to Sol medium,
clamped to the eligible choices. The adapter never retries through hosted Jev.
It blocks opaque quota aliases and nested provider failover. If the upstream
provider has no eligible route, the request can fail.

Compact Auto sends recent verification and consecutive failures when available.
Lifetime token and latency statistics remain local. The classic question also
receives bounded aggregate feedback. A completed HTTP request proves delivery.
Only explicit checks provide evidence about correctness. Missing check outcomes remain
unknown. Feedback is aggregated locally rather than storing prompt or response
text. The owner-only aggregate file is
`~/.codex/codex-router/adaptive-feedback.json`; keep it private with the other
router state.

Check evidence comes from a recognized test, lint, typecheck or smoke command
matched to its latest tool result. Literal `functions.exec` wrappers are supported;
ambiguous or dynamic commands remain unknown. Route attribution requires a stable
prompt cache key. Replayed results are counted once, failed checks clear the route
lease, and passing checks permit effort to decrease. Scope history stays in memory;
aggregate measurements survive restart. Checks observe outcomes of the work, not
proof that the last selected model authored a correct solution.

Tool-step failures use explicit process exit status or MCP error status. Successful
log and source reads stay clean even when their contents mention errors. Running
commands remain pending; unknown plain results use anchored diagnostics rather
than matching isolated words anywhere in the output.

Textual tool results larger than 16 KiB receive a stable head-and-tail preview.
The complete UTF-8 output is saved in owner-only, content-addressed files under
`~/.codex/codex-router/tool-output/`; the preview gives its exact path for a
targeted read. Original results are checked before previewing. User messages,
instructions, calls, reasoning and structured or image results remain complete.
If archival fails, the original result is forwarded. Files remain available until
you remove them; keep this directory private and retain files needed by active
chats. Previews stay identical across replay, model changes and service restarts.

The classifier relay preserves validated native session UUIDs. When generic
provider transport omits them, Codex's UUID `prompt_cache_key` restores stable
session and thread identity. Cache controls stay intact. This avoids losing local
session affinity; actual provider cache reads are measured from response usage,
and cache hits are not guaranteed.

In the tested llama.cpp build, Clef has no KV prefix cache: each fresh decision
processes its whole prompt. The adapter reuses successful, identical local
decisions for **60 seconds**, with at most **128 entries** in memory. Concurrent
duplicates share one inference. Changes to state, feedback, questions, their
order, mode, endpoint, credentials, or the managed preset/GGUF revision require
fresh inference. Unknown model files and unsuccessful decisions bypass reuse.
Prompt text and credentials are hashed for lookup and are not stored in cache
entries or persisted. Restarting the adapter clears the cache; when replacing
weights under the same alias, restart both the model service and adapter.

`/health` exposes `clef_decision_cache` counters. Ask responses and route logs
report `decision_cache.kind: exact_result` and `hit`; a hit reports zero newly
processed `usage` tokens and the avoided count as `saved_input_tokens`.
The native System One `input_tokens` count alone does not measure prefix-cache
reuse. Changing decisions still run full Clef inference, and cache hits do not
reset llama.cpp's idle timer.

```sh
curl -fsS http://127.0.0.1:4319/health
JEV_DECISION_PROVIDER=clef python3 server/smoke.py --model jev/auto
JEV_DECISION_PROVIDER=clef python3 server/smoke.py --effort-cap low
JEV_DECISION_PROVIDER=clef python3 server/smoke.py --effort-cap high
```

A successful smoke receipt reports `decision_source: clef`, a matching response
model and the effective effort. Compact Auto leaves assistant text intact even
when a user requests JSON in ordinary language. Smoke checks for an exact
`OK` and returns `visible_model_effort: route_log`. Inspect the route log or a
streamed reasoning summary for the selected model and effort. The classic
path continues to check the visible reply header.

Clef logs are in `~/Library/Logs/clef-flash.{out,err}.log`; adapter logs use
`jev-router.{out,err}.log`. To stop Clef temporarily:

```sh
launchctl bootout "gui/$(id -u)/com.xangma.clef-flash"
```

To remove the routing setup, use the repository's managed uninstaller, then unload
and remove `~/Library/LaunchAgents/com.xangma.clef-flash.plist`. Private keys and
downloaded weights are retained until you explicitly remove them.

Routing does not remove Codex's initial instruction/context tokens. Model changes
can affect cache reuse. Local latency and passing smoke checks do not establish
quota savings or routing quality across real tasks; measure those separately.
