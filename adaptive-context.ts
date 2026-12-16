import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { projectAdaptive } from "./adaptive-context.mjs";

export { projectAdaptive };

export default function (pi: ExtensionAPI) {
  pi.on("context", (event) => {
    const messages = projectAdaptive(event.messages);
    if (messages !== event.messages) return { messages };
  });
}
