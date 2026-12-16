import assert from "node:assert/strict";
import { test } from "node:test";
import { projectWorking } from "../working-context.mjs";

const user = content => ({ role: "user", content });

function answer(text, extras = {}) {
  return { role: "assistant", stopReason: "stop", content: [{ type: "text", text }], ...extras };
}

function call(id, name, path) {
  return { type: "toolCall", id, name, arguments: { path } };
}

function result(tool, extras = {}) {
  return {
    role: "toolResult", toolCallId: tool.id, toolName: tool.name, isError: false,
    content: [{ type: "text", text: "Archived tool output." }], ...extras,
  };
}

function batch(...tools) {
  return [{ role: "assistant", stopReason: "toolUse", content: tools }, ...tools.map(tool => result(tool))];
}

function freeze(value) {
  if (value && typeof value === "object" && !Object.isFrozen(value)) {
    Object.values(value).forEach(freeze);
    Object.freeze(value);
  }
  return value;
}

test("projects complete phases into metadata, short handoffs and one reminder", () => {
  const prefix = { role: "system", content: "System context." };
  const request = user("Edit the report.");
  const next = user("Review the result.");
  const current = user("Continue with the final change.");
  const tail = batch(call("active", "read", "src/report.py"));
  const bash = call("test", "bash");
  const terminal = answer("The report uses the new schema.", {
    api: "openai-completions",
    provider: "local",
    model: "qwen/example",
    timestamp: 10,
    usage: { input: 12, output: 8, totalTokens: 20, extra: "ignore", cost: { input: 0 } },
  });
  const history = freeze([
    prefix, request,
    ...batch(call("write", "write", "./src/report.py"), call("hidden", "edit", "private-token.txt")),
    { role: "assistant", content: [bash] },
    result(bash, { details: { benchmarkBash: true, test: true, testPassed: true, exitCode: 0 } }),
    terminal, next, ...batch(call("read", "read", "src/report.py")),
    answer("The new schema is present."), current, ...tail,
  ]);

  const view = projectWorking(history);
  assert.notEqual(view, history);
  assert.equal(view[0], prefix);
  assert.equal(view[1], request);
  assert.equal(view[3], next);
  assert.equal(view[5], current);
  assert.equal(view[6], tail[0]);
  assert.equal(view[7], tail[1]);
  assert.deepEqual(view[2], {
    role: "assistant",
    content: [{ type: "text", text: [
      "Earlier-turn evidence from completed tool metadata.",
      "write: 1 succeeded, 0 failed.",
      "edit: 1 succeeded, 0 failed.",
      "bash: 1 succeeded, 0 failed.",
      'Successful write/edit paths: ["src/report.py"].',
      "Recorded test invocations: 1 passed, 0 failed.",
      "",
      "Previous assistant response (historical report):",
      "The report uses the new schema.",
    ].join("\n") }],
    api: "openai-completions", provider: "local", model: "qwen/example", stopReason: "stop",
    timestamp: 10, usage: { input: 12, output: 8, totalTokens: 20, cost: { input: 0 } },
  });
  assert.match(view[4].content[0].text, /The new schema is present/);
  assert.equal(JSON.stringify(view).match(/Inspect the current file/g).length, 1);
  assert.equal(projectWorking(view), view);
});

test("accepts a parallel batch with results arriving out of order", () => {
  const a = call("read", "read", "src/a.py");
  const b = call("edit", "edit", "src/b.py");
  const history = [user("Work on both."), { role: "assistant", content: [a, b] },
    result(b), result(a), answer("Both steps are complete."), user("Continue.")];
  const view = projectWorking(history);
  assert.equal(view.length, 3);
  assert.match(view[1].content[0].text, /read: 1 succeeded/);
  assert.match(view[1].content[0].text, /edit: 1 succeeded/);
});

test("leaves incomplete, ambiguous, custom and unsupported phases untouched", () => {
  const a = call("read", "read", "src/a.py");
  const b = call("read", "write", "src/b.py");
  const extra = call("other", "external");
  for (const phase of [
    batch(a, b),
    [{ role: "assistant", content: [a] }],
    [{ role: "assistant", content: [a] }, result(a, { toolName: "other" })],
    [...batch(a), { role: "custom", content: "Keep extension state." }],
    [{ role: "assistant", content: [a] }, result(a, { content: [{ type: "image", data: "abc" }] })],
    [...batch(extra)],
    [...batch(a), answer("Interrupted.", { stopReason: "aborted" })],
  ]) {
    const history = [user("Inspect."), ...phase, answer("Done."), user("Continue.")];
    assert.equal(projectWorking(history), history);
  }
});

test("keeps metadata and omits sensitive or long assistant handoffs", () => {
  for (const text of ["Bearer exampleCredential000000000", "界".repeat(161), "Stored in /home/example/private."]) {
    const history = [
      user("Inspect."), ...batch(call("read", "read", "src/report.py")),
      answer(text), user("Continue."),
    ];
    const view = projectWorking(history);
    assert.equal(view[1].content[0].text,
      "Earlier-turn evidence from completed tool metadata.\nread: 1 succeeded, 0 failed.");
  }
});

test("does not claim successful edits for failed writes and nonzero Bash exits", () => {
  const edit = call("edit", "edit", "src/trial.py");
  const bash = call("bash", "bash");
  const history = [
    user("Try the change."), { role: "assistant", content: [edit, bash] },
    result(edit, { isError: true }),
    result(bash, { details: { benchmarkBash: true, test: true, exitCode: 1 } }),
    answer("The change did not apply."), user("Continue."),
  ];
  const view = projectWorking(history);
  const text = view[1].content[0].text;
  assert.match(text, /edit: 0 succeeded, 1 failed/);
  assert.match(text, /bash: 0 succeeded, 1 failed/);
  assert.match(text, /Recorded test invocations: 0 passed, 1 failed/);
  assert.doesNotMatch(text, /Inspect the current file|src\/trial\.py/);
});

test("returns the input by identity when no prior user phase can be projected", () => {
  for (const input of [null, [], [answer("No user yet.")], [user("Still active."), ...batch(call("a", "read"))]]) {
    assert.equal(projectWorking(input), input);
  }
});
