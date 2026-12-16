import { projectWorking as compressPhase } from "./working-context.mjs";

// Freeze each phase's choice at its boundary. Keep small, mostly cached
// exchanges intact and avoid rebuilding a very large user-supplied prefix.
export function projectAdaptive(messages) {
  if (!Array.isArray(messages)) return messages;
  const starts = [];
  for (let i=0; i<messages.length; i++) if (messages[i]?.role === "user") starts.push(i);
  if (starts.length < 3) return messages;
  try {
    if (Buffer.byteLength(JSON.stringify(messages[starts[0]].content)) > 131072) return messages;
    let changed = false;
    const output = messages.slice(0, starts[0]);
    for (let index=0; index<starts.length-1; index++) {
      const phase = messages.slice(starts[index], starts[index+1]);
      const trace = phase.slice(1);
      const bytes = Buffer.byteLength(JSON.stringify(trace));
      const hasErrors = trace.some(m => m?.role === 'toolResult' && (m.isError || m.details?.exitCode > 0));
      // A phase is eligible only when it has enough tool history to offset
      // the handoff. Preserve failed traces next to the live request.
      const threshold = index === 0 ? 32768 : 8192;
      if (bytes >= threshold && !hasErrors) {
        const source = [...phase, messages[starts[index+1]]];
        const view = compressPhase(source);
        if (view !== source) {
          output.push(view[0], view[1]);
          changed = true;
          continue;
        }
      }
      for (const msg of phase) output.push(msg);
    }
    if (!changed) return messages;
    for (let i=starts.at(-1); i<messages.length; i++) output.push(messages[i]);
    return output;
  } catch { return messages; }
}
