import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const checkpointGuidance = [
  "If you read three or more distinct files before your first write, call step_state once, alone, before that write.",
  "Record the requirements you observed, test cases or results, and critical facts needed to continue.",
  "After the checkpoint, use the snapshot and reread a file only if you need information it does not contain.",
].join(" ");

export default function (pi: ExtensionAPI) {
  pi.on("before_agent_start", (event) => ({
    systemPrompt: `${event.systemPrompt}\n\n${checkpointGuidance}`,
  }));
}
