import assert from "node:assert/strict";
import { test } from "node:test";
import { projectAdaptive } from "../adaptive-context.mjs";

const user = content => ({ role: "user", content });

function phase(name, size, failed = false) {
  const call = { type: "toolCall", name: "write", id: name, arguments: { path: "main.py" } };
  return [
    user(name),
    { role: "assistant", content: [call], stopReason: "toolUse" },
    { role: "toolResult", toolCallId: name, toolName: "write", isError: failed, content: ".".repeat(size) },
    { role: "assistant", content: "Updated the report.", stopReason: "stop" },
  ];
}

test("adaptive has the measured phase thresholds and preserves live messages", () => {
  const first = phase("First", 34_000);
  const second = phase("Second", 9_000);
  const live = phase("Current", 40_000);
  const history = [...first, ...second, ...live];
  const view = projectAdaptive(history);
  assert.strictEqual(view[0], first[0]);
  assert.strictEqual(view[2], second[0]);
  assert.deepEqual(view.slice(4), live);

  const short = [...phase("Small first", 8_000), ...phase("Small second", 100), ...live];
  assert.strictEqual(projectAdaptive(short), short);
});

test("adaptive retains a giant initial input, failed traces and its two-turn minimum", () => {
  const live = user("Current");
  const giant = [...phase("A".repeat(131_073), 40_000), ...phase("Second", 9_000), live];
  assert.strictEqual(projectAdaptive(giant), giant);
  const failures = [...phase("First", 40_000, true), ...phase("Second", 9_000, true), live];
  assert.strictEqual(projectAdaptive(failures), failures);
  const twoTurns = [...phase("First", 40_000), live];
  assert.strictEqual(projectAdaptive(twoTurns), twoTurns);
});

test("adaptive does not rewrite a projected prefix when another phase finishes", () => {
  const first = phase("First", 34_000);
  const second = phase("Second", 9_000);
  const live = phase("Third", 9_000);
  const earlier = projectAdaptive([...first, ...second, live[0]]);
  const later = projectAdaptive([...first, ...second, ...live, user("Next")]);
  assert.deepEqual(later.slice(0, 5), earlier);
});
