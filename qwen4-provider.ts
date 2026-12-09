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
}

export default function (pi: ExtensionAPI) {
  const config = process.env.PI_QWEN4_CONFIG;
  if (!config) throw new Error("Start the Qwen4 provider through pi-qwen4.");
  const settings: Settings = JSON.parse(config);
  const baseUrl = `${settings.endpoint}/v1`;
  const openai = openAICompletionsApi();

  function requestOptions(options?: StreamOptions): StreamOptions {
    return {
      ...options,
      async onPayload(payload, model) {
        // Keep the Pi model ID stable across sessions with different options.
        const request = { ...payload as Record<string, unknown>, ...settings.sampling, model: settings.variant };
        return (await options?.onPayload?.(request, model)) ?? request;
      },
    };
  }

  pi.registerProvider(createProvider({
    id: settings.provider,
    baseUrl,
    auth: {
      apiKey: {
        name: "Local inference",
        async resolve() {
          const apiKey = settings.backend === "splash" ? process.env.SPLASH_API_KEY : undefined;
          return { auth: { apiKey: apiKey || "local" }, source: settings.backend };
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
