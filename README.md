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
  @earendil-works/pi-coding-agent@0.84.2
ln -s "$PWD/pi-qwen4" "$HOME/.local/bin/pi-qwen4"
export PATH="$HOME/.local/bin:$PATH"
```

Pi 0.84.2 is installed privately for the wrapper. Add the PATH export to your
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

## Use a separate inference Mac

Run Splash alone on the Mac with the model. Run Pi and the launcher on the
client. The client keeps its project, tools and sessions locally and sends
inference requests to Splash. See the [LAN setup guide](docs/lan.md).

For setup and maintenance tasks, see [AGENTS.md](AGENTS.md).
