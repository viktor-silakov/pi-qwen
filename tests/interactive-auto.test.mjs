import assert from "node:assert/strict";
import { test } from "node:test";
import { criterion, installAcceptance, noTests } from "../interactive-auto.mjs";

const command = "python3 -m unittest -v";
const prompt = "Update the parser.\nAcceptance: " + command;
const call = (id = "verify", name = "verify_task") => ({ type: "toolCall", name, id });
const success = (text = "Ran 3 tests\nOK") => ({
  result: { content: [{ type: "text", text }], structuredContent: { exit_code: 0 } },
  durationMs: 10,
});

function harness({ explicit, active = ["bash", "verify_task"], run = async () => success() } = {}) {
  const hooks = new Map();
  const commands = [];
  const notifications = [];
  let tool;
  let pending = false;
  const pi = {
    on(name, hook) { hooks.set(name, hook); },
    getActiveTools() { return active; },
    registerTool(value) { tool = value; },
  };
  installAcceptance(pi, {}, explicit);
  const ctx = {
    hasPendingMessages: () => pending,
    hasUI: true,
    ui: { notify: (...args) => notifications.push(args) },
    executeTool: (...args) => { commands.push(args); return run(...args); },
  };
  return {
    commands, notifications, tool,
    start: (text = prompt, messageType = "user") =>
      hooks.get("before_agent_start")({ messageType, prompt: text, systemPrompt: "Existing prompt." }),
    edited: (event = {}) => hooks.get("tool_result")({ toolName: "edit", isError: false, ...event }),
    assistant: (...content) => hooks.get("message_end")({ message: { role: "assistant", content } }),
    input: streamingBehavior => hooks.get("input")({ streamingBehavior }),
    pending: value => { pending = value; },
    execute: (id = "verify", signal) => tool.execute(id, {}, signal, undefined, ctx),
  };
}

function ready(h) {
  h.start();
  h.edited();
  h.assistant(call());
}

test("criterion takes a final standalone supported user command", () => {
  const commands = ["pytest tests/test_app.py", "npm run test", "pnpm test", "node --test tests/a.mjs",
    "go test ./...", "cargo test", "npx --no-install playwright test", command];
  for (const value of commands) assert.equal(criterion("Implement feature.\nAUTO: " + value), value);
  assert.equal(criterion("Доработай парсер.\nГотово, когда: `npm test`"), "npm test");
  assert.equal(criterion("No criterion in user prompt", "just verify"), "just verify");
  for (const value of [
    "Acceptance: npm test\nA trailing instruction.",
    "Example:\n```\nAcceptance: npm test\n```",
    "Acceptance: npm test && deploy",
    "Acceptance: npm test | cat",
    "Acceptance: pytest $(cat secret)",
    "Acceptance: pytest --collect-only",
    "Acceptance: npm test --passWithNoTests",
    "Acceptance: go test --help",
    "Acceptance: echo pass",
  ]) assert.equal(criterion(value), undefined, value);
});

test("empty runs are not evidence of acceptance", () => {
  for (const output of [
    "Ran 0 tests in 0.001s",
    "no tests collected",
    "collected 0 items",
    "Tests: 0 total",
    "0 passing",
    "# tests 0",
    "all tests skipped",
  ]) assert.equal(noTests(output), true, output);
  assert.equal(noTests("Ran 12 tests in 1s\nOK"), false);
  assert.equal(noTests("# tests 10\n# pass 10\n# fail 0"), false);
});

test("guard requires the active tools, a successful edit and a sole matching call", async () => {
  const missing = harness({ active: ["verify_task"] });
  assert.equal(missing.start(), undefined);
  const h = harness();
  assert.equal(h.start(prompt, "assistant"), undefined);
  assert.match(h.start().systemPrompt, /^Existing prompt\./);
  assert.match(h.start().systemPrompt, /python3 -m unittest -v/);
  h.assistant(call());
  h.edited({ isError: true });
  h.edited({ toolName: "read" });
  await assert.rejects(h.execute());
  h.edited({ toolName: "write" });
  h.assistant(call(), call("read", "read"));
  await assert.rejects(h.execute());
  h.assistant(call());
  await assert.rejects(h.execute("mismatched"));
  const aborted = AbortSignal.abort();
  await assert.rejects(h.execute("verify", aborted));
  h.pending(true);
  await assert.rejects(h.execute());
  assert.deepEqual(h.commands, []);
  h.pending(false);
  const result = await h.execute();
  assert.equal(result.terminate, true);
  assert.equal(result.details.command, command);
  assert.deepEqual(h.commands[0].slice(0, 2), ["bash", { command, timeout: 120 }]);
  assert.equal(h.notifications.length, 1);
  await assert.rejects(h.execute());
});

test("failed, missing, or empty test evidence cannot end the task", async () => {
  for (const outcome of [
    { ...success(), isError: true },
    { ...success(), durationMs: undefined },
    { ...success(), result: { ...success().result, structuredContent: { exit_code: 1 } } },
    { ...success(), result: { ...success().result, structuredContent: undefined } },
    success("Ran 0 tests"),
  ]) {
    const h = harness({ run: async () => outcome });
    ready(h);
    await assert.rejects(h.execute());
    assert.deepEqual(h.notifications, []);
  }
});

test("queued messages or an abort arriving during Bash prevent termination", async () => {
  for (const change of ["queue", "abort", "streaming input"]) {
    let complete;
    const h = harness({ run: () => new Promise(resolve => { complete = resolve; }) });
    const controller = new AbortController();
    ready(h);
    const checking = h.execute("verify", controller.signal);
    if (change === "queue") h.pending(true);
    if (change === "abort") controller.abort();
    if (change === "streaming input") h.input("steer");
    complete(success());
    const result = await checking;
    assert.notEqual(result.terminate, true, change);
    assert.deepEqual(h.notifications, [], change);
  }
});

test("switching tasks invalidates an in-flight result even if both reuse the command and tool ID", async () => {
  let complete;
  const h = harness({ run: () => new Promise(resolve => { complete = resolve; }) });
  ready(h);
  const checking = h.execute();
  h.start("Fix a different issue.\nAcceptance: " + command);
  h.edited();
  h.assistant(call());
  complete(success());
  const result = await checking;
  assert.notEqual(result.terminate, true);
  assert.deepEqual(h.notifications, []);
});

test("an explicit command applies to the first user request only", () => {
  const h = harness({ explicit: "npm test" });
  assert.equal(h.start(prompt, "assistant"), undefined);
  assert.match(h.start("First request").systemPrompt, /npm test/);
  assert.equal(h.start("Second request without a criterion"), undefined);
  assert.match(h.start(prompt).systemPrompt, /python3 -m unittest -v/);
});
