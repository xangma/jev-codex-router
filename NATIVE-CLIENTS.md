# Clef Auto for native clients

These adapters use the local Clef decision service with each client's native
model inventory. They preserve the client's own authentication, conversations,
tools and permissions. They do not convert subscription login credentials into
provider API keys. The installed Clef service must be healthy on loopback port
4319; native adapters require the `clef` decision provider before forwarding a
task for classification.

## Adaptive effort on a fixed model

Run `python3 clients/install.py --adaptive` with Python 3.11+ and both CLIs on
PATH. Add `--claude` or `--antigravity` for just one. Keep the checkout in
place because the launchers reference it. Reinstall after moving the source.
The commands are opt-in and leave Codex, the original CLIs, native settings
and the older Auto launchers alone.

```sh
claude-adaptive --doctor
agy-adaptive --doctor
claude-adaptive
agy-adaptive
agy-adaptive --resume CONVERSATION_ID
agy-adaptive --minimum medium --maximum high -p 'Review this design'
```

The doctor commands inspect the native menu and classify a synthetic task
locally. They do not generate a hosted response. Both adapters use the Codex
adaptive policy and its bounded follow-up context via a local Python helper.
Only the decision dossier and questions go to the authenticated local `/ask`
endpoint, with `clef` required. The launcher retains up to three bounded
exchanges in memory. A fresh launch has no previous excerpts, even on resume.
The native client still owns the full conversation. Antigravity receives the
prompt as a CLI argument, which can appear in local process listings.

`--minimum` and `--maximum` constrain the classifier menu. Passing `--effort`
selects native operation for that launch. Missing capabilities, invalid
classifier results and timeouts leave the native setting in effect. These bounds
are routing preferences, not hard caps on fallback requests. Effort stays
fixed through each turn's tools. Only the next user prompt triggers a review.

* **Claude Code** loads the local Mod for this session. It uses the CLI's
  initialization catalog and the selected step model, skips subagents and
  unsupported models, and shows the selection in a UI toast. An explicit
  `CLAUDE_CODE_EFFORT_LEVEL` bypasses routing. Running `/effort LEVEL` hands
  control back to Claude for the rest of the session. Restart the launcher to
  re-enable routing. The installer builds the Mod under `~/.local/share/clef/claude-mods/` using the installation Python. Reinstall after updating. Use a
  Claude Code version supporting streamed `turn.step` hooks.
* **Antigravity CLI** uses the native `/model` and `/effort` JSON metadata.
  Choose a family with `--model` or omit it for the current selection. A full
  effort-specific variant stays pinned. The simple interactive loop uses
  native print mode and resumes the returned conversation ID on each turn.
  Use `/exit` to leave. Native TUI features and interactive tool approvals
  are unavailable in this loop. No permission bypass is added. One-shot
  `-p` accepts `--output-format text|json|stream-json` with routing notices on
  stderr. This launcher does not attach to the Antigravity desktop app.

Run offline regressions with `python3 -m unittest discover -s clients`,
`node --test clients/test_*.mjs`, and `claude plugin validate` with the generated Mod directory as its argument.
Remove only the generated `~/.local/bin/claude-adaptive` and
`~/.local/bin/agy-adaptive` launchers to uninstall.

## Legacy Auto clients with model selection

Cheap, Standard and Deep guide effort rather than limiting models or imposing
effort floors. Every available model/effort pair remains eligible in every mode.
Clef chooses one valid pair jointly, so a model cannot receive unsupported effort.
Haiku, which the installed Claude Code version reports without an effort control,
remains eligible even in Deep. Native model availability is discovered at runtime.

Install launchers from this checkout:

```sh
python3 clients/install.py --node /absolute/path/to/node
```

Node.js 22.19+ is required for the Antigravity bridge. The installer writes only
`~/.local/bin/claude-clef` and `~/.local/bin/antigravity-clef`. It preserves
unrelated launchers and does not edit native client settings or application files.

## Claude Code

```sh
claude-clef --doctor
claude-clef --mode auto
claude-clef --mode auto-cheap --print 'Reply only OK.'
claude-clef --mode auto-deep --resume SESSION_UUID
```

The small interactive controller runs the official CLI with its native JSON
control interface. It asks Clef before each user turn, applies the selected model
and effort, verifies the applied settings, then submits the original prompt.
The native CLI receives the complete conversation. Normal tool permission
requests are shown for approval; a noninteractive run denies requests needing
user approval. Permission bypasses are never enabled.

This is a separate terminal entry point using the native Claude Code engine.
The stock Claude terminal interface does not expose an automatic model selection
hook. Selection remains fixed within a turn's tool loop.
The wrapper provides a simple prompt-and-reply interface; unsupported rich
native control interactions are rejected. On the first resumed turn, Clef has
the new prompt but no prior-task excerpt. Native Claude still resumes the full
conversation; subsequent wrapped turns include bounded previous-task context.

Claude Code 2.1.110 advertises `max` but silently ignores it in runtime settings
updates. The controller handles transitions to `max` by restarting the native CLI
with `--effort max` and resuming the same session. Other changes retain the
persistent process. Initialization and runtime settings are checked before
inference; native model IDs and effort support come from that CLI's inventory.
`--doctor` performs local initialization only. A routed `--print` reply tests
native authentication as well. If Claude reports a revoked OAuth token, run
`claude auth login` in your own terminal before retrying.

## Antigravity existing chats

```sh
antigravity-clef --mode auto
antigravity-clef --status
antigravity-clef --verify
antigravity-clef --stop
```

This experimental bridge attaches to the running Antigravity app's existing
loopback debugging interface. It intercepts native user-message sends before
dispatch, asks local Clef, and changes only the model configuration of that
request. The native conversation, message content, attachments, authentication
headers and tool permissions remain intact. A small status control shows the
selected model and Auto mode. Internal tool-loop invocations keep the turn's
selected model.

On an existing conversation's first attached turn, the bridge reads a bounded
native history tail for Clef: up to two user and two assistant excerpts, without
thinking text. The full conversation stays with Antigravity. If a bounded tail
cannot be obtained, the original native selection is retained.

The adapter discovers enabled native models from the running app; their enum
identifiers differ from `agy models` CLI slugs. Queued requests cancelled during
classification are suppressed. If classification fails, the request retains
its original native model and the status reports the fallback.

This uses an internal transport interface, not an officially supported model
routing hook. Antigravity's documented `PreInvocation` hook can inject steps but
cannot override model selection. App updates can change the transport contract;
verify backend generation metadata after an update. Rewritten outgoing requests
and model labels alone do not establish the model actually used.
The native chat-box workflow was verified on Antigravity 2.21.1, including its
framed `grpc-web+json` requests, a model switch and preserved conversation history.

Keep the bridge running while using Auto. Stop it with Ctrl-C to restore the
native transport and remove its status control, or run `antigravity-clef --stop`
from another terminal. Cancel any turn still waiting for classification before
stopping. Reopen the bridge after quitting and reopening Antigravity.
App files, OAuth credential
stores and persistent native settings are untouched.

`--verify` checks fresh backend execution metadata against the chosen model,
including the actual backend model identifier. It reports unverified when
identity cannot be established; a rewritten request alone is insufficient.

## Cache and private data

Clef receives only a bounded decision dossier. The native clients receive the
original prompt and native conversation history. Model changes still receive
the full history; cache hits do not carry conversation continuity.

Identical classifier requests benefit from the adapter's 60-second in-memory
result cache. Native execution uses the client's own cache behavior. No raw
prompts or credentials are written into adapter diagnostics. Keep any manual
debugging captures private and outside tracked source.

## Adaptive effort in Antigravity desktop (macOS)

Install with `python3 clients/install.py --desktop-adaptive` from this checkout.
Run `antigravity-adaptive` when the app is closed. If already open normally,
finish outstanding work and use `antigravity-adaptive --restart`. This quits
normally and reopens the app with an ephemeral loopback debugging port. Local
processes may control the app through this port. Use only on a trusted Mac.
The background bridge follows the attached window until it closes. Launch
again after quitting the app. Keep this checkout available.

Choose a model with named effort variants, such as Gemini Neon. The selected
variant supplies the default and the enabled variants within the same family
supply the menu. Orchestrator, custom models and unrecognized families retain
native selection. Click the bottom-left Adaptive effort button to toggle native
control. The bridge uses an internal transport that may change after updates.
Check `antigravity-adaptive --status` for dispatch and `antigravity-adaptive --verify` after a completed routed turn for fresh native execution evidence.
Stop with `antigravity-adaptive --stop` when idle. Quit and reopen the app
normally to close the debugging port. Metadata and startup logs are under
`~/.local/share/clef/antigravity-adaptive/`.
