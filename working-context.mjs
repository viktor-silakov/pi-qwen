// Model-facing projection for completed user phases. Input messages are never changed.
export function projectWorking(messages) {
  if (!Array.isArray(messages)) return messages;
  const supportedTools = ["read", "write", "edit", "bash"];
  const completionUsage = ["input", "output", "cacheRead", "cacheWrite"];
  const maxPaths = 8;
  const maxHandoffBytes = 480;

  const starts = [];
  for (let index = 0; index < messages.length; index++) {
    if (messages[index]?.role === "user") starts.push(index);
  }
  if (starts.length < 2) return messages;

  const view = messages.slice(0, starts[0]);
  let lastSummary = -1;
  let appliedEdits = false;
  for (let phase = 0; phase < starts.length - 1; phase++) {
    const start = starts[phase];
    const end = starts[phase + 1];
    const validated = validatePhase(start, end);
    const summary = validated && summarizePhase(validated);
    if (!summary) {
      view.push(...messages.slice(start, end));
      continue;
    }
    view.push(messages[start], summary.message);
    lastSummary = view.length - 1;
    appliedEdits ||= summary.appliedEdits;
  }
  if (lastSummary < 0) return messages;
  if (appliedEdits) {
    view[lastSummary].content[0].text +=
      "\n\nEarlier file edits were applied to the workspace. Inspect the current file before editing it again.";
  }
  view.push(...messages.slice(starts.at(-1)));
  return view;

  function readAssistant(message) {
    if (message?.role !== "assistant") return null;
    if (typeof message.content === "string") return { calls: [], hasText: !!message.content.trim() };
    if (!Array.isArray(message.content)) return null;
    const calls = [];
    let hasText = false;
    for (const block of message.content) {
      if (block?.type === "toolCall") {
        if (typeof block.id !== "string" || !block.id || typeof block.name !== "string" || !block.name) return null;
        calls.push(block);
      } else if (block?.type === "text" && typeof block.text === "string") {
        hasText ||= !!block.text.trim();
      } else if (block?.type !== "thinking") {
        return null;
      }
    }
    return { calls, hasText };
  }

  function validatePhase(start, end) {
    const tools = [];
    const seen = new Set();
    let terminal = null;
    let completed = true;
    for (let index = start + 1; index < end; index++) {
      const message = messages[index];
      const assistant = readAssistant(message);
      if (!assistant) return null;
      const stopped = message.stopReason === undefined || message.stopReason === "stop";
      terminal = assistant.hasText && !assistant.calls.length && stopped ? message : null;
      if (["aborted", "error", "length"].includes(message.stopReason)) completed = false;
      if (!assistant.calls.length) continue;

      // A parallel batch is usable only if all its contiguous results match.
      const pending = new Map();
      for (const call of assistant.calls) {
        if (seen.has(call.id)) return null;
        seen.add(call.id);
        pending.set(call.id, call);
      }
      for (let count = 0; count < assistant.calls.length; count++) {
        if (++index >= end) return null;
        const result = messages[index];
        const call = pending.get(result?.toolCallId);
        if (!call || result.role !== "toolResult" || result.toolName !== call.name ||
            typeof result.isError !== "boolean" || !hasTextOutput(result)) {
          return null;
        }
        pending.delete(call.id);
        tools.push({ call, result });
      }
    }
    return completed && terminal && tools.length ? { terminal, tools } : null;
  }

  function hasTextOutput(result) {
    return typeof result.content === "string" || (
      Array.isArray(result.content) &&
      result.content.every(block => block?.type === "text" && typeof block.text === "string")
    );
  }

  function successful(tool) {
    if (tool.result.isError) return false;
    const exit = tool.result.details?.exitCode;
    return tool.call.name !== "bash" || exit === undefined || exit === 0;
  }

  function recordedTest(tool) {
    const details = tool.result.details;
    if (tool.call.name !== "bash" || details?.benchmarkBash !== true || details.test !== true) return null;
    if (typeof details.testPassed === "boolean") return details.testPassed;
    if (Number.isInteger(details.exitCode)) return successful(tool);
    return null;
  }

  function safeChangedPath(tool) {
    const raw = tool.call.arguments?.path;
    if (typeof raw !== "string" || raw.length > 96) return null;
    const path = raw.replace(/^\.\//, "");
    const parts = path.split("/");
    if (!parts.every(part => /^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,39}$/.test(part) && !part.includes(".."))) return null;
    if (/(?:auth|credential|secret|token|password|passwd|private|cookie|(?:^|[_.\/-])keys?(?:[_.\/-]|$)|^id_(?:rsa|ed25519))/i.test(path)) {
      return null;
    }
    if (/[a-zA-Z0-9]{24,}|\.(?:pem|key|p12|pfx)$/i.test(path)) return null;
    return /\.[a-zA-Z0-9]{1,10}$/.test(parts.at(-1)) ? path : null;
  }

  function shortHandoff(assistant) {
    let text = "";
    if (typeof assistant.content === "string") {
      text = assistant.content.trim();
    } else {
      const parts = [];
      for (const block of assistant.content) {
        if (block?.type === "text" && typeof block.text === "string") parts.push(block.text);
        else if (block?.type !== "thinking") return "";
      }
      text = parts.join("\n").trim();
    }
    if (!text || Buffer.byteLength(text, "utf8") > maxHandoffBytes) return "";
    const sensitive = /(?:\/(?:Users|home)\/[^/\s]+|-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-|ghp_|github_pat_|xox[baprs]-|AIza)[A-Za-z0-9_-]{16,}|\bBearer\s+[A-Za-z0-9._~+\/-]{12,}|\b(?:password|passwd|secret|api[_ -]?key|access[_ -]?token|authorization)\s*["']?\s*[:=]\s*["']?\s*\S+|:\/\/[^/\s:@]+:[^/\s@]+@)/i;
    return sensitive.test(text) ? "" : text;
  }

  function numericFields(source, keys) {
    return Object.fromEntries(keys.flatMap(key => Number.isFinite(source?.[key]) ? [[key, source[key]]] : []));
  }

  function summarizePhase({ terminal, tools }) {
    const counts = new Map(supportedTools.map(name => [name, { succeeded: 0, failed: 0 }]));
    const changed = new Set();
    let appliedEdits = false;
    let testsPassed = 0;
    let testsFailed = 0;
    for (const tool of tools) {
      const countsForTool = counts.get(tool.call.name);
      if (!countsForTool) return null;
      if (successful(tool)) {
        countsForTool.succeeded++;
        if (tool.call.name === "write" || tool.call.name === "edit") {
          appliedEdits = true;
          const path = safeChangedPath(tool);
          if (path) changed.add(path);
        }
      } else {
        countsForTool.failed++;
      }
      const passed = recordedTest(tool);
      if (passed === true) testsPassed++;
      if (passed === false) testsFailed++;
    }

    const evidence = ["Earlier-turn evidence from completed tool metadata."];
    for (const [tool, { succeeded, failed }] of counts) {
      if (succeeded || failed) evidence.push(tool + ": " + succeeded + " succeeded, " + failed + " failed.");
    }
    if (changed.size) {
      const paths = [...changed].sort().slice(0, maxPaths);
      evidence.push("Successful write/edit paths: " + JSON.stringify(paths) + ".");
      if (changed.size > paths.length) evidence.push("Additional safe paths omitted: " + (changed.size - paths.length) + ".");
    }
    if (testsPassed || testsFailed) {
      evidence.push("Recorded test invocations: " + testsPassed + " passed, " + testsFailed + " failed.");
    }
    const handoff = shortHandoff(terminal);
    const text = evidence.join("\n") +
      (handoff ? "\n\nPrevious assistant response (historical report):\n" + handoff : "");
    const message = { role: "assistant", content: [{ type: "text", text }] };
    for (const key of ["api", "provider", "model", "stopReason"]) {
      const value = terminal[key];
      if (typeof value === "string" && /^[a-zA-Z0-9][a-zA-Z0-9_.:/+-]{0,100}$/.test(value)) message[key] = value;
    }
    if (Number.isFinite(terminal.timestamp)) message.timestamp = terminal.timestamp;
    if (terminal.usage) {
      message.usage = numericFields(terminal.usage, [...completionUsage, "totalTokens"]);
      if (terminal.usage.cost) message.usage.cost = numericFields(terminal.usage.cost, [...completionUsage, "total"]);
    }
    return { message, appliedEdits };
  }
}
