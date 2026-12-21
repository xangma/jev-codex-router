# Embedded Codex Router

The JavaScript gateway in `router/` connects Codex to the model picker, the Responses transport and the native ChatGPT session. The Python service in `server/` owns the Jev and Clef routing decisions. The unified installer and updater use both from this checkout.

## Upstream snapshot

The embedded gateway comes from [duolahypercho/codex-router at `eb47686`](https://github.com/duolahypercho/codex-router/commit/eb47686d2a7304232b3a74913eeec271ee19beb7). Monorepo commit `f55730a324cacb46293fb075401bcef4db038a6d` contains that exact tree under `router/`. Both Git trees have ID `8e87a9248113c30588ed1829e619ebc92ce2bc5c`. The MIT license is in [router/LICENSE](router/LICENSE).

The [changes since the previous import](https://github.com/duolahypercho/codex-router/compare/8549189105c64d22a0503c37bb73316a22edfbcb...eb47686d2a7304232b3a74913eeec271ee19beb7) include smaller Zstandard windows for image histories, context-limit diagnostics and discovery checks at credential readers. Additional catalog entries do not expand the Sol and Astra menu in native Auto.

Upstream supplies the WebSocket implementation, interruption and reconnect handling, prompt-cache key propagation, ordinary conversation replay and tool-result aging. It also restores recorded Chat tool-call reasoning by call ID. To inspect this project's changes on top of the import, run `git diff f55730a3..HEAD -- router/`.

## Integration kept here

- **Picker and credentials.** With general discovery disabled, the gateway still publishes explicitly configured, credentialed loopback routes. Separate opt-ins control session sharing from Codex's own account and forwarding native credentials supplied by a caller. Native account catalog refresh follows the session permission.
- **Auto history.** The gateway passes Jev routes their original tool results. The Python service can archive large results and send a bounded preview with its readback path to the chosen executor. Its return hop through the gateway preserves that preview and the prompt-cache key. Ordinary gateway routes use upstream's aging behavior.
- **Execution.** An Auto stream can stay open while its selected executor thinks past the initial response deadline. The Chat bridge carries the selected effort across LiteLLM and resolves it against the model's advertised levels. A terminal tool-call item counts as assistant output.
- **Quota fallback.** The adapter can request distinct compatible candidates from the gateway when native quota is exhausted. Qualifying a local executor checks that exact route. Failed exact-route probes can cool down the affected provider.
- **Install and update.** The unified installer preserves existing Codex agent preferences and honors the skill-pack opt-out. Explicit takeover handles an existing managed router installation. macOS service checks distinguish the real account home from a test home. The embedded updater uses the enclosing repository and its installer. The optional Jev browser-choice skill follows the existing pack policy.

## Verifying an update

Import a fresh upstream tree in its own commit, then compare the integration above against it. Run the embedded suite under `router/` with `npm ci`, `npm run check` and `npm test`. The Linux browser tests use `npx playwright install --with-deps chromium`.

From the monorepo root run `python3 -m unittest discover -s server`. The focused Auto contract boots the gateway, API forwarder and Python routing service on loopback with fixture credentials and model endpoints. It checks the classifier decision, model and effort, prompt-cache key, exact contents of an archived tool result and the completed reply.

```sh
PYTHONPATH=server python3 -m unittest \
  test_decision_provider.ClefRoutingWorkflow.test_auto_through_gateway_and_forwarder_with_discovery_disabled
```
