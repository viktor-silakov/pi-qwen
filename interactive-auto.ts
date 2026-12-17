import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { installAcceptance } from "./interactive-auto.mjs";

export default function (pi: ExtensionAPI) {
  const explicit = process.env.PI_QWEN_ACCEPT;
  delete process.env.PI_QWEN_ACCEPT;
  installAcceptance(pi, Type.Object({}, { additionalProperties: false }), explicit);
}
