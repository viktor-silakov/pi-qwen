// The criterion belongs to one user request. Never extract a command from a
// project file, model answer, tool output, or an embedded block of examples.
const testCommand = /^(?:(?:python3? -m )?(?:pytest|unittest)|npm (?:run )?test|pnpm (?:run )?test|yarn test|node --test|go test|cargo test|npx (?:--no-install )?playwright test)(?: [\w./:@+-]+)*$/;

export function criterion(prompt, explicit) {
  if (explicit) return explicit;
  if (typeof prompt !== "string" || /(?:```|~~~)/.test(prompt)) return;
  const last = prompt.trim().split("\n").pop().trim();
  const match = /^(?:auto|acceptance|готово,? когда|критерий готовности)\s*:\s*(.+)$/i.exec(last);
  const cmd = match?.[1].replace(/^`([^`]+)`$/, "$1").trim();
  if (cmd && testCommand.test(cmd) && !/(?:^| )-(?:-?(?:help|version|collect-only|list|dry-run|setup-only|passWithNoTests|no-run)|h)(?: |$)/.test(cmd)) return cmd;
}

export function noTests(text) {
  return /\b(?:tests 0\b|ran 0 tests?|no tests? (?:were |are )?(?:found|collected|ran|executed)|collected 0 items?|tests?\s*[:=]\s*0\b(?! (?:failed|skipped|pending))|0 passing|0 passed\b|all tests skipped)\b/i.test(text);
}

export function installAcceptance(pi, parameters, explicit) {
  let generation = 0, check, edited = false, onlyCall, first = true;
  const name = "verify_task";
  function reset() {
    generation++;
    check = undefined;
    edited = false;
    onlyCall = undefined;
  }
  pi.on("before_agent_start", (event) => {
    reset();
    if (event.messageType !== "user") return;
    const command = criterion(event.prompt, first && explicit);
    first = false;
    if (!command || !pi.getActiveTools().includes("bash") || !pi.getActiveTools().includes(name)) return;
    check = command;
    return { systemPrompt: event.systemPrompt +
      "\nThe user supplied this final acceptance command: " + JSON.stringify(check) +
      ". After completing all requested edits, call verify_task alone as your final action. " +
      "It runs that exact check and ends the current request on success. On failure, fix the problem and retry. " +
      "If any requested work would remain after this check, finish that work first." };
  });
  pi.on("message_end", ({ message }) => {
    if (message.role === "user") edited = false;
    if (message.role !== "assistant") return;
    const calls = message.content.filter(part => part.type === "toolCall");
    onlyCall = calls.length === 1 && calls[0].name === name ? calls[0].id : undefined;
  });
  pi.on("tool_result", event => {
    if (check && !event.isError && ["write", "edit"].includes(event.toolName)) edited = true;
  });
  pi.on("input", event => { if (event.streamingBehavior) reset(); });
  for (const hook of ["agent_end", "session_start", "session_shutdown"]) pi.on(hook, reset);
  pi.registerTool({
    name, label: "Auto", parameters, exposure: "model-only",
    description: "Final check for a user-specified Auto criterion. Only use when the system prompt supplies an acceptance command.",
    async execute(id, _args, signal, onUpdate, ctx) {
      if (!check || !edited || id !== onlyCall || ctx.hasPendingMessages() || signal?.aborted) {
        throw new Error("Auto needs a current acceptance criterion, a successful edit and a separate final call. Continue normally.");
      }
      const command = check;
      const invocation = generation;
      const outcome = await ctx.executeTool("bash", { command, timeout: 120 }, { signal, onUpdate });
      const text = outcome.result.content.filter(part => part.type === "text").map(part => part.text).join("\n");
      if (outcome.isError || outcome.result.details?.truncation?.truncated || outcome.durationMs === undefined || outcome.result.structuredContent?.exit_code !== 0 || noTests(text)) {
        throw new Error("Verification did not establish readiness.\n" + text);
      }
      if (signal?.aborted || ctx.hasPendingMessages() || check !== command || generation !== invocation || id !== onlyCall) {
        return { content: [{ type: "text", text: "Task changed during verification. Continue normally." }] };
      }
      reset();
      const note = "Auto ✓ " + command;
      if (ctx.hasUI) ctx.ui.notify(note, "info");
      return { content: [{ type: "text", text: note + "\n" + text }], details: { command }, terminate: true };
    },
  });
}
