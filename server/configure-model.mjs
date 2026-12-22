// Idempotently declare jev/auto in the embedded router's protected user-model
// overlay. Existing user-curated routes are preserved.
import {
  readUserModels,
  writeUserModels,
} from "../router/src/user-models.mjs";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const isClef = process.env.JEV_DECISION_PROVIDER?.trim().toLowerCase() === "clef";
// A service re-install can inherit its Sol selection from launchd.
const solName = { "gpt-6.1-sol": "GPT-6.1 Sol", "gpt-6.2-sol": "GPT-6.2 Sol" }[process.env.CLEF_SOL_MODEL]
  ?? "your configured Sol model";
export const JEV_MODEL = Object.freeze({
  slug: "jev/auto",
  gatewayModel: "jev-auto",
  compHash: "jev-auto-user-v1",
  upstreamModel: "auto",
  provider: "jev",
  listed: true,
  displayName: isClef ? "Auto (Clef)" : "Auto (Jev)",
  description:
    isClef
      ? `Clef chooses ${solName} or GPT-6.3 Astra within your effort bounds. The effort selector sets the maximum effort for both.`
      : "Jev chooses GPT-6.2 Sol or GPT-6.3 Astra at the reasoning depth each call needs.",
  priority: 95,
  defaultEffort: "medium",
  reasoningLevels: [
    { effort: "low", description: isClef ? "Maximum effort: low." : "Quick reasoning" },
    { effort: "medium", description: isClef ? "Maximum effort: medium." : "Balanced reasoning" },
    { effort: "high", description: isClef ? "Maximum effort: high." : "Deep reasoning" },
    { effort: "xhigh", description: isClef ? "Maximum effort: extra high." : "Extended reasoning" },
    { effort: "max", description: isClef ? "Maximum effort: max." : "Maximum reasoning" },
  ],
  contextWindow: 258400,
  autoCompact: 219640,
  searchTool: { mode: "hosted" },
  supportsSearchHistory: true,
  inputModalities: ["text", "image"],
});

const localExecutor = isClef ? JSON.parse(execFileSync(
  process.env.JEV_PYTHON || process.env.PYTHON || "python3",
  [fileURLToPath(new URL("./local_executor.py", import.meta.url)), "show"],
  { encoding: "utf8", maxBuffer: 32768 },
)).executor : null;

export const LOCAL_AUTO_MODEL = localExecutor ? Object.freeze({
  ...JEV_MODEL,
  slug: "jev/auto-local",
  gatewayModel: "jev-auto-local",
  compHash: "jev-auto-local-user-v1",
  upstreamModel: "auto-local",
  displayName: "Auto (Clef Local)",
  description: `Clef chooses your local executor or ${solName}. The effort selector sets the maximum Sol effort.`,
  priority: 94,
  reasoningLevels: JEV_MODEL.reasoningLevels.map(({ effort }) => ({
    effort,
    description: `Maximum Sol effort: ${effort}. Local execution follows its configured efforts.`,
  })),
  contextWindow: Math.min(JEV_MODEL.contextWindow, localExecutor.context_window),
  autoCompact: Math.floor(Math.min(JEV_MODEL.contextWindow, localExecutor.context_window) * 0.85),
  // Hosted search is attached to ordinary Codex requests when advertised,
  // making a local executor ineligible even for simple coding turns.
  searchTool: undefined,
  supportsSearchHistory: false,
  inputModalities: ["text"],
}) : null;

const adaptive = isClef ? JSON.parse(execFileSync(
  process.env.JEV_PYTHON || process.env.PYTHON || "python3",
  [fileURLToPath(new URL("./adaptive_effort.py", import.meta.url)), "picker"],
  { encoding: "utf8", maxBuffer: 32768 },
)) : null;

export const ADAPTIVE_MODEL = adaptive ? Object.freeze({
  slug: "jev/adaptive",
  gatewayModel: "jev-adaptive",
  upstreamModel: "adaptive",
  provider: "jev",
  listed: true,
  failoverCandidate: false,
  priority: 93,
  searchTool: adaptive.supportsSearchHistory ? { mode: "hosted" } : undefined,
  ...adaptive,
}) : null;

export const AUTO_MODELS = Object.freeze([JEV_MODEL, LOCAL_AUTO_MODEL, ADAPTIVE_MODEL].filter(Boolean));
// Keep old conversation routes usable without offering duplicate picker modes.
export const LEGACY_AUTO_MODELS = Object.freeze(isClef ? [
  {
    ...JEV_MODEL, slug: "jev/auto-cheap", gatewayModel: "jev-auto-cheap", compHash: "jev-auto-cheap-user-v1",
    upstreamModel: "auto-cheap", displayName: "Auto Cheap (Clef)",
    listed: false,
    defaultEffort: "low",
  },
  {
    ...JEV_MODEL, slug: "jev/auto-deep", gatewayModel: "jev-auto-deep", compHash: "jev-auto-deep-user-v1",
    upstreamModel: "auto-deep", displayName: "Auto Deep (Clef)",
    listed: false,
    defaultEffort: "high",
  },
] : []);

const existing = readUserModels();
const managedSlugs = new Set(["jev/auto-cheap", "jev/auto", "jev/auto-deep", "jev/auto-local", "jev/adaptive"]);
const next = [
  ...existing.filter((model) => !managedSlugs.has(model?.slug)),
  ...AUTO_MODELS,
  ...LEGACY_AUTO_MODELS,
];
writeUserModels(next);
process.stdout.write(`${JSON.stringify({
  configured: JEV_MODEL.slug,
  configuredModels: AUTO_MODELS.map(({ slug }) => slug),
  preservedModels: existing.filter((model) => !managedSlugs.has(model?.slug)).length,
})}\n`);
