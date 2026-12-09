import { clampThinkingLevel, createProvider, openAICompletionsApi } from "@earendil-works/pi-ai";
import type { StreamOptions, OpenAICompletionsOptions } from "@earendil-works/pi-ai";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

interface Settings {
  endpoint: string;
  variant: string;
  model: string;
  provider: string;
  context: number;
  maxTokens: number;
  backend: "splash" | "ollama";
  sampling: Record<string, number>;
  remote?: boolean;
  memory?: string;
}

export default function (pi: ExtensionAPI) {
  const config = process.env.PI_QWEN4_CONFIG;
  if (!config) throw new Error("Start the Qwen4 provider through pi-qwen4 or pi-qwen4-remote.");
  const settings: Settings = JSON.parse(config);
  const baseUrl = `${settings.endpoint}/v1`;
  const openai = openAICompletionsApi();

  function requestOptions(options?: StreamOptions): StreamOptions {
    return {
      ...options,
      async onPayload(payload, model) {
        // Keep the Pi model ID stable across sessions with different options.
        const request = {
          ...payload as Record<string, unknown>, ...settings.sampling, model: settings.variant,
          ...(settings.remote ? { pi_qwen4: { context: settings.context, memory: settings.memory } } : {}),
        };
        return (await options?.onPayload?.(request, model)) ?? request;
      },
    };
  }

  function register() {
    pi.registerProvider(createProvider({
      id: settings.provider,
      baseUrl,
      auth: {
        apiKey: {
          name: "Local inference",
          async resolve() {
            const apiKey = settings.remote ? process.env.PI_QWEN4_API_KEY : "local";
            if (!apiKey) throw new Error("PI_QWEN4_API_KEY is required by the LAN server.");
            return { auth: { apiKey }, source: settings.remote ? "LAN server" : settings.backend };
          },
        },
      },
      models: [{
        id: settings.model,
        name: "Qwen4 35B A3B (local)",
        provider: settings.provider,
        baseUrl,
        api: "openai-completions",
        reasoning: true,
        thinkingLevelMap: {
          off: "none", minimal: null, low: "low", medium: "medium",
          high: "high", xhigh: "xhigh", max: "max",
        },
        input: settings.backend === "splash" ? ["text"] : ["text", "image"],
        cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 },
        contextWindow: settings.context,
        maxTokens: settings.maxTokens,
        compat: {
          supportsDeveloperRole: false,
          supportsReasoningEffort: true,
          maxTokensField: "max_tokens",
          thinkingFormat: "openai",
          supportsStrictMode: false,
        },
      }],
      api: {
        stream(model, context, options) {
          return openai.stream(model, context, requestOptions(options));
        },
        streamSimple(model, context, options) {
          const effort = clampThinkingLevel(model, options?.reasoning ?? "off");
          // Pi's generic 4096-token safety reserve leaves only one output token
          // at a 4k context. The server applies its configured context limit.
          const request: OpenAICompletionsOptions = {
            ...requestOptions(options),
            maxTokens: Math.min(options?.maxTokens ?? settings.maxTokens, settings.maxTokens),
            reasoningEffort: effort === "off" ? undefined : effort,
            thinkingBudgets: options?.thinkingBudgets,
            toolChoice: options?.toolChoice,
          };
          return openai.stream(model, context, request);
        },
      },
    }));
  }
  register();

  if (!settings.remote) return;

  async function control(path: string, payload?: object) {
    const response = await fetch(settings.endpoint + path, {
      method: payload ? "POST" : "GET",
      headers: { Authorization: `Bearer ${process.env.PI_QWEN4_API_KEY}`, "Content-Type": "application/json" },
      body: payload ? JSON.stringify(payload) : undefined,
      signal: AbortSignal.timeout(650_000),
    });
    if (!response.ok) throw new Error(`Server HTTP ${response.status}: ${await response.text()}`);
    return response.json();
  }

  const help = "/qwen context=128k effort=medium max-tokens=4k memory=26G temperature=0.3 top-p=0.9 top-k=40 seed=42 repeat-penalty=1.05; use default to reset a sampling option";
  function tokenCount(value: string): number {
    const match = /^([1-9][0-9]*)([km])?$/i.exec(value);
    if (!match) throw new Error(`Invalid token count: ${value}`);
    const suffix = match[2]?.toLowerCase();
    return Number(match[1]) * (suffix === "m" ? 1048576 : suffix === "k" ? 1024 : 1);
  }

  pi.registerCommand("qwen", {
    description: "Show or change live LAN model settings (context, effort, memory, sampling)",
    handler: async (args, ctx) => {
      try {
        if (!args.trim()) {
          ctx.ui.notify(JSON.stringify({ client: settings, effort: pi.getThinkingLevel(), server: await control("/status") }, null, 2), "info");
          return;
        }
        if (args.trim() === "help") { ctx.ui.notify(help, "info"); return; }
        const next: Settings = { ...settings, sampling: { ...settings.sampling } };
        let effort = pi.getThinkingLevel();
        let explicitMaximum = false;
        for (const item of args.trim().split(/\s+/)) {
          const parts = /^([a-z-]+)=(\S+)$/.exec(item);
          if (!parts) throw new Error(help);
          const [, key, value] = parts;
          if (key === "context") next.context = tokenCount(value);
          else if (key === "max-tokens") { next.maxTokens = tokenCount(value); explicitMaximum = true; }
          else if (key === "memory") {
            if (!/^[1-9][0-9]*[MG]$/i.test(value)) throw new Error("memory must be a positive size in M or G");
            next.memory = value.toUpperCase();
          } else if (key === "effort") {
            if (!["off", "low", "medium", "high", "xhigh", "max"].includes(value)) throw new Error("Invalid effort");
            effort = value as typeof effort;
          } else {
            const names: Record<string, string> = { temperature: "temperature", "top-p": "top_p", "top-k": "top_k", seed: "seed", "repeat-penalty": "repetition_penalty" };
            const name = names[key];
            if (!name) throw new Error(`Unknown setting: ${key}. ${help}`);
            if (value === "default") { delete next.sampling[name]; continue; }
            const number = Number(value);
            if (!Number.isFinite(number) || number < 0 ||
                (["top_k", "seed"].includes(name) && !Number.isSafeInteger(number)) ||
                (name === "temperature" && number > 2) ||
                (name === "top_p" && (number <= 0 || number > 1)) ||
                (name === "repetition_penalty" && number === 0)) throw new Error(`Invalid ${key}`);
            next.sampling[name] = number;
          }
        }
        if (!Number.isSafeInteger(next.context) || next.context < 2048 || next.context > 1048576) throw new Error("context must be between 2048 and 1048576");
        if (next.maxTokens >= next.context) {
          if (explicitMaximum) throw new Error("max-tokens must be less than context");
          next.maxTokens = Math.min(16384, Math.floor(next.context / 2));
        }
        await ctx.waitForIdle();
        if (next.context !== settings.context || next.memory !== settings.memory) {
          ctx.ui.notify("Waiting for the server to apply context/memory settings…", "info");
          await control("/configure", { context: next.context, memory: next.memory });
        }
        Object.assign(settings, next);
        register();
        const model = ctx.modelRegistry.find(settings.provider, settings.model);
        if (!model || !await pi.setModel(model)) throw new Error("Could not activate the updated model");
        pi.setThinkingLevel(effort);
        ctx.ui.setStatus("qwen4", `Qwen LAN ${settings.context / 1024}K · ${effort}`);
        ctx.ui.notify(`Context ${settings.context}, memory ${settings.memory}, effort ${effort}, output ${settings.maxTokens}; sampling ${JSON.stringify(settings.sampling)}`, "info");
      } catch (error) {
        ctx.ui.notify(error instanceof Error ? error.message : String(error), "error");
      }
    },
  });
}
