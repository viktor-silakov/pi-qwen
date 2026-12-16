import { test } from "node:test";
import assert from "node:assert/strict";
import { project, snapshot } from "../step-context.mjs";

const user = { role: "user", content: "Keep the original request" };
const tool = { type: "toolCall", name: "step_state", id: "a" };
const call = { role: "assistant", content: [{type:"thinking"}, tool] };
const result = { role: "toolResult", toolName: tool.name, toolCallId: "a", details: {version: 1} };
const text = { role: "assistant", content: "answer" };

test("keeps prior checkpoints across turns without rewriting history", () => {
  const history = [user, text, call, result, text, user, text];
  const view = project(history);
  assert.deepEqual(view, [user, { ...call, content: [tool] }, result, text, user, text]);
  assert.equal(history[2].content.length, 2);
  assert.deepEqual(project(view), view);
});

test("skip unsafe boundaries, incomplete, failed or parallel tool batches", () => {
  for (const batch of [[call], [call, {...result, isError:true}],
    [call, {...result, toolCallId:"b"}], [{...call, content:[tool, tool]}, result],
    [{role:"custom"}, call, result], [call, result, {role:"compactionSummary"}]]) {
    const history = [user, text, ...batch];
    assert.equal(project(history), history);
  }
});

test("latest snapshot supersedes prior checkpoint and observations", () => {
  const history = [user, call, result, text, call, result, text];
  assert.deepEqual(project(history), [user, {...call, content:[tool]}, result, text]);
});

test("require a complete bounded snapshot", () => {
  const data = { done:"a", evidence:"b", pending:"c", next:"d" };
  assert.deepEqual(snapshot(data), data);
  for (const next of [" ", 1, undefined, "x".repeat(1201)])
    assert.throws(() => snapshot({...data, next}));
});
