# Pi Qwen

Run Qwen4-35B-A3B locally in Pi on Apple Silicon. The launcher starts Splash on
loopback, shares it across launcher sessions, and stops it when the last session
exits. The Splash preset serves text and uses a DFlash2 draft.

## Requirements

- Apple M3 or newer with macOS 26.4 or later for the pinned Splash build.
- Python 3.9 or newer, Node.js 22.19 or newer, and npm on the target Mac.
- About 70 GiB free for the known working model layout and long-context SSD cache.
- The 1M preset was verified on an M5 Pro with 48 GB of unified memory. On a
  32 GB Mac, start with the smaller settings in the [setup guide](docs/setup.md).

## Install

Run the commands in a shell on the Mac that will run inference. For a VS Term
session connected to a different Mac, use a terminal on the target Mac.

```sh
mkdir -p "$HOME/Projects" "$HOME/.local/bin"
git clone https://github.com/viktor-silakov/pi-qwen.git "$HOME/Projects/pi-qwen"
cd "$HOME/Projects/pi-qwen"

npm install --global --ignore-scripts --prefix "$HOME/.local/share/pi-qwen4/pi" \
  @earendil-works/pi-coding-agent@1.10.0
ln -s "$PWD/pi-qwen4" "$HOME/.local/bin/pi-qwen4"
export PATH="$HOME/.local/bin:$PATH"
```

Pi 1.10.0 is installed privately for the wrapper. Add the PATH export to your
shell configuration for future sessions.

Follow the [asset setup and verification guide](docs/setup.md) to install Splash
and the weights. Then launch from the project you want Pi to work in.

```sh
pi-qwen4
pi-qwen4 --context 256k
pi-qwen4 --system-agents -- --continue
pi-qwen4 --context 128k --effort medium --max-tokens 12k --temperature 0.3
```

The defaults are Splash, 1,048,576 context tokens and low effort. The output
budget is half the context, capped at 16,384 tokens unless set with
`--max-tokens`. Thinking, generated text and tool arguments share that budget.
Pass native Pi options after `--`. Use `pi-qwen4 --help` for all wrapper flags.

`--system-agents` adds `~/.agents/AGENTS.md` and explicitly loads
`~/.agents/skills/` on the target Mac. Pi also loads project instructions and
discovers shared skills automatically with its standard discovery.

For setup and maintenance tasks, see [AGENTS.md](AGENTS.md).

## Bundled Pi packages

On first launch, `pi-qwen4` and `pi-qwen4-remote` install these packages at exact
versions into their private Pi profile; later launches start offline:

| Package | Adds |
| --- | --- |
| [Pi-Agent-Goal](https://github.com/KristjanPikhof/Pi-Agent-Goal) | `/goal`: a reviewed objective with acceptance criteria and progress |
| [pi-loops](https://www.npmjs.com/package/@asm3r96/pi-loops) | `/loop`: a runtime for supervised workflows you define |
| [pi-you-should-know](https://www.npmjs.com/package/pi-you-should-know) | `/ysk`: a private briefing of the session, answered by the local model |
| [rpiv-todo](https://www.npmjs.com/package/@juicesharp/rpiv-todo) | a todo list for the model that survives compaction |
| [rpiv-ask-user-question](https://www.npmjs.com/package/@juicesharp/rpiv-ask-user-question) | structured questions instead of guesses |
| [pi-context-view](https://www.npmjs.com/package/pi-context-view) | a view of what fills the context |
| [cc-safety-net](https://www.npmjs.com/package/cc-safety-net) | blocks destructive commands and secret-file reads |

The Qwen4 provider also registers the model as a decision (`classifier`) model,
which `/ysk` uses to rank session events. `pi remove <source>` in that profile keeps
a package removed; `PI_QWEN4_PACKAGES=0` skips installing them.

## LAN server and remote Pi client

Install just the client on a Mac or Linux computer (Python 3.9+, Node.js 22.19+
and npm required):

```sh
curl -fsSL https://raw.githubusercontent.com/viktor-silakov/pi-qwen/main/install-remote.sh | bash
```

The installer adds `~/.local/bin/pi-qwen4-remote` and installs Pi 1.10.0
privately. It does not download model weights. Run the same command to update;
sessions are preserved. Copy the server token as described in the
[LAN setup guide](docs/lan.md), then connect:

Run inference on one Mac and Pi with its tools on another computer:

```sh
# Inference Mac: stays running without a Pi session
./pi-qwen4-server --host 0.0.0.0 --port 8787 --context 256k --memory 26G

# Client: use the server Mac's LAN address and a copy of its token file
pi-qwen4-remote --server http://192.0.2.10:8787 --system-agents
```

Client defaults can also be set in your shell configuration:

```sh
export PI_QWEN4_CONTEXT=128k
export PI_QWEN4_EFFORT=medium
export PI_QWEN4_MAX_TOKENS=8k
export PI_QWEN4_TEMPERATURE=0.3
```

Without a LAN route to the server, `--vsterm <tunnel>` (or
`PI_QWEN4_VSTERM`) reaches it through a vsterm tunnel; see the LAN guide.

### Antigravity CLI (agy)

`--client agy` (or `PI_QWEN4_CLIENT=agy`) runs [Antigravity CLI](https://antigravity.google)
instead of Pi on the same server, through the same `--server`, `--vsterm` and token:

```sh
pi-qwen4-remote --client agy --server http://192.0.2.10:8787
pi-qwen4-remote --client agy --vsterm devbox -- --mode plan   # agy options after --
```

agy speaks only the Gemini API, so the client starts a small adapter on
`127.0.0.1` that turns Gemini requests into OpenAI chat completions for the
gateway (text, thinking and tool calls; attachments become a text note because
the model reads text only). agy runs with `modelProvider: "gemini"` through
`--settings` for that session only, so its sign-in and `settings.json` stay as
they are. `--effort` forces a reasoning effort; without it agy's own
`/effort` applies. `/qwen` exists only in Pi. On the server machine itself,
point `--server` at `http://127.0.0.1:8787`.

Explicit flags override these defaults. See the LAN guide for memory, sampling
and global-instruction environment settings. In a running remote Pi session:

```text
/qwen
/qwen context=128k effort=medium max-tokens=8k temperature=0.3
```

Context and memory changes restart Splash between requests. Effort, output
limits and sampling change per request. The gateway streams replies, requires
a bearer token, and keeps running after clients exit. After five minutes idle,
it unloads Splash to release resources; the next request wakes it automatically.
Set `--idle-timeout 10m` to change the delay, or `--idle-timeout 0` to disable it. See the
[LAN setup guide](docs/lan.md) for installation, token transfer and API examples.

## Contributing

This repository is public, so commits must not contain host, tunnel or user
names, real IP addresses, personal paths, e-mail addresses or tokens. Enable
the check once per clone:

```sh
git config core.hooksPath .githooks
```

The hooks replace what they can and block the rest; CI runs the same check.
See "Sensitive data" in [AGENTS.md](AGENTS.md).

## Experimental step checkpoints

Pass the extension explicitly to Pi. Keep both extension files together in the
checkout on the machine running Pi. Omit `-e` and its path for the normal mode.

```sh
# From this checkout, before changing to the target project
export STEP_EXTENSION="$PWD/step-state.ts"
pi-qwen4 -- -e "$STEP_EXTENSION"
pi-qwen4-remote --vsterm devbox -- -e "$STEP_EXTENSION"
```

Ask Pi to "call step_state alone after investigation, before implementing,
and retain the failing test, constraints and file references". Each successful
standalone call replaces earlier assistant/tool messages in that user turn
for future model requests. The snapshot has four fields (done, evidence,
pending, next), each limited to 1200 characters. The transcript remains in
Pi's session, subject to normal Pi compaction and persistence settings.
User messages and later tool results remain visible. Custom messages can
prevent pruning. Parallel or failed checkpoints do not trigger pruning.

Checkpoints are voluntary and model-authored. Verify claims against the
files and tests. A snapshot may omit facts, invalidate cached prefixes or
cost more than replaying a short task. This is neither a hard context limit
nor a persistent task database. Use a new session for unrelated tasks.

Run `node --test tests/step-context.test.mjs` to check projection and validation.

## Experimental working context

Enable this optional Pi extension from the checkout root.

```sh
pi-qwen4 -- -e "$PWD/working-context.ts"
```

Use it for work you advance in separate user requests with completed tool
batches. It keeps user requests and the current turn intact while carrying
forward tool evidence and short assistant handoffs from completed steps. It
leaves the stored transcript intact.

For a stable prefix across completed phases, select the second experimental
profile instead. It preserves the initial tool trace up to 64 KiB and keeps
each later handoff fixed. Only enable one projection at a time.

```sh
pi-qwen4 -- -e "$PWD/working-v2.ts"
```

Lower context cost on long phases is a hypothesis to test. The projection
can change cached prefixes and increase uncached input tokens. Classic
remains the default. [Benchmark instructions](experiments/context/README.md)
