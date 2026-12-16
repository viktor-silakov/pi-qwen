import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { projectWorkingV2 } from "./working-v2.mjs";

export { projectWorkingV2 };

export default function (pi: ExtensionAPI) {
  pi.on("context", (event) => {
    const messages = projectWorkingV2(event.messages);
    if (messages !== event.messages) return { messages };
  });
}
