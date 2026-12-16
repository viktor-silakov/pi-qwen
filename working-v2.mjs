import { projectWorking } from "./working-context.mjs";

const firstPhaseBudgetBytes = 64 * 1024;
const nextUser = { role: "user", content: "" };

function fitsFirstPhaseBudget(messages, start, end) {
  let bytes = 2 + Math.max(0, end - start - 1);
  try {
    for (let index = start; index < end; index++) {
      bytes += Buffer.byteLength(JSON.stringify(messages[index]), "utf8");
      if (bytes > firstPhaseBudgetBytes) return false;
    }
  } catch {
    // An unknown representation should stay in the original history.
  }
  return true;
}

function projectPhase(messages, start, end) {
  const { content } = messages[start];
  const validBlocks = Array.isArray(content) && content.every(block => (
    (block?.type === "text" && typeof block.text === "string") ||
    (block?.type === "image" && typeof block.data === "string" && typeof block.mimeType === "string")
  ));
  if (typeof content !== "string" && !validBlocks) return null;

  const phase = messages.slice(start, end);
  phase.push(nextUser);
  try {
    const projected = projectWorking(phase);
    if (projected !== phase) return projected.slice(0, -1);
  } catch {
    // The extension must still allow Pi to handle the original messages.
  }
  return null;
}

// Completed phases have a fixed projection as new messages are appended.
// The first request is always retained, so only its replies use the budget.
export function projectWorkingV2(messages) {
  if (!Array.isArray(messages)) return messages;

  let view = null;
  let first = true;
  let start = -1;
  let copiedThrough = 0;
  for (let end = 0; end < messages.length; end++) {
    if (messages[end]?.role !== "user") continue;
    if (start >= 0) {
      if (!first || !fitsFirstPhaseBudget(messages, start + 1, end)) {
        const phase = projectPhase(messages, start, end);
        if (phase) {
          view ??= [];
          for (; copiedThrough < start; copiedThrough++) view.push(messages[copiedThrough]);
          for (const message of phase) view.push(message);
          copiedThrough = end;
        }
      }
      first = false;
    }
    start = end;
  }

  if (!view) return messages;
  for (; copiedThrough < messages.length; copiedThrough++) view.push(messages[copiedThrough]);
  return view;
}
