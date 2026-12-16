// Project a single task. Never modify Pi's transcript or split a tool batch.
export function project(messages) {
  const out = [];
  let start = 0;
  let changed = false;
  for (let i = 1; i <= messages.length; i++) {
    if (i < messages.length && messages[i].role !== "user") continue;
    const turn = messages.slice(start, i);
    const view = turn[0].role === "user" ? projectTurn(turn) : turn;
    if (view !== turn) changed = true;
    out.push(...view);
    start = i;
  }
  return changed ? out : messages;
}

function projectTurn(messages) {
  const start = 0;
  for (let i = messages.length - 1; i > start + 1; i--) {
    const result = messages[i];
    if (result.role !== "toolResult") {
      // Preserve custom instructions, summaries and other extension messages.
      if (result.role !== "assistant") return messages;
      continue;
    }
    if (result.toolName !== "step_state" || result.isError ||
        result.details?.version !== 1) continue;
    const call = messages[i - 1];
    if (call.role !== "assistant" || !Array.isArray(call.content)) continue;
    const tools = call.content.filter(c => c.type === "toolCall");
    if (tools.length !== 1 || tools[0].name !== "step_state" ||
        tools[0].id !== result.toolCallId) continue;
    const old = messages.slice(start + 1, i - 1);
    if (old.some(m => !["assistant", "toolResult"].includes(m.role))) return messages;
    // Only replay the checkpoint call, its result and subsequent steps.
    return [...messages.slice(0, start + 1),
      { ...call, content: tools }, result, ...messages.slice(i + 1)];
  }
  return messages;
}

export function snapshot(params) {
  const state = {};
  for (const field of ["done", "evidence", "pending", "next"]) {
    const value = params[field];
    if (typeof value !== "string" || !value.trim() || value.length > 1200)
      throw new Error(field + " must have 1–1200 characters");
    state[field] = value.trim();
  }
  return state;
}
