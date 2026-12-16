import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { projectWorking } from "./working-context.mjs";

export { projectWorking };

export default function (pi: ExtensionAPI) {
  pi.on("context", (event) => {
    const messages = projectWorking(event.messages);
    if (messages !== event.messages) return { messages };
  });
}
