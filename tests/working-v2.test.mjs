import assert from "node:assert/strict";
import { test } from "node:test";
import { projectWorkingV2 } from "../working-v2.mjs";

const user = content => ({ role: "user", content });
const assistant = text => ({ role: "assistant", stopReason: "stop", content: text });
const active = user("Continue.");
const reminder = /Earlier file edits were applied/;

function toolPhase(request, name, id, output = "Result") {
  return [
    user(request),
    { role: "assistant", stopReason: "toolUse", content: [
      { type: "toolCall", id, name, arguments: { path: "src/main.py" } },
    ] },
    { role: "toolResult", toolCallId: id, toolName: name, isError: false, content: output },
    assistant("Done."),
  ];
}

test("keeps a bounded first phase and freezes each later projection", () => {
  const prefix = [{ role: "system", content: "Project context." }, ...toolPhase("Start.", "write", "first")];
  const edited = toolPhase("Update the file.", "edit", "second");
  const inspected = toolPhase("Inspect the file.", "read", "third");
  const before = Object.freeze([...prefix, ...edited, ...inspected]);
  const original = structuredClone(before);
  const first = projectWorkingV2(before);
  const second = projectWorkingV2([...before, active]);
  assert.deepEqual(first.slice(0, prefix.length), prefix);
  assert.deepEqual(first.slice(0, prefix.length + 2), second.slice(0, prefix.length + 2));
  assert.deepEqual(first.slice(prefix.length + 2), inspected);
  assert.match(second[prefix.length + 1].content[0].text, reminder);
  assert.doesNotMatch(second[prefix.length + 3].content[0].text, reminder);
  assert.equal(second.at(-1), active);
  assert.deepEqual(before, original);
  assert.equal(projectWorkingV2(second), second);
});

test("excludes the initial request from the budget and compresses oversized first-phase tools", () => {
  const largeRequest = "Large request. ".repeat(10_000);
  const phase = toolPhase(largeRequest, "write", "first");
  const short = [...phase, active];
  assert.equal(projectWorkingV2(short), short);

  for (const [request, output] of [
    [largeRequest, "Large result. ".repeat(10_000)],
    ["Start.", "界".repeat(24_000)],
  ]) {
    const phase = toolPhase(request, "write", "first", output);
    const edit = toolPhase("Apply another edit.", "edit", "second");
    const first = projectWorkingV2([...phase, edit[0]]);
    const second = projectWorkingV2([...phase, ...edit, active]);
    assert.equal(first.length, 3);
    assert.equal(first[0], phase[0]);
    assert.deepEqual(first.slice(0, 2), second.slice(0, 2));
    assert.match(first[1].content[0].text, reminder);
    assert.match(second[3].content[0].text, reminder);
  }
});

test("preserves short sessions and malformed phases", () => {
  const phase = toolPhase("Start.", "read", "first");
  for (const input of [null, [], phase, [...phase, active]]) {
    assert.equal(projectWorkingV2(input), input);
  }

  const malformed = toolPhase("Read.", "read", "broken");
  malformed[2].toolCallId = "mismatch";
  const malformedRequest = toolPhase(null, "read", "broken-request");
  const complete = toolPhase("Read.", "read", "second");
  const original = [...phase, ...malformed, ...malformedRequest];
  const view = projectWorkingV2([...original, ...complete, active]);
  assert.deepEqual(view.slice(0, original.length), original);
  assert.match(view.at(-2).content[0].text, /read: 1 succeeded/);
});
