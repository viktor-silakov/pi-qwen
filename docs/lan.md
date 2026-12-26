# LAN inference

`pi-qwen4-server` runs the model on the inference Mac. `pi-qwen4-remote` runs
Pi on the client computer, so file access, shell tools, project instructions,
skills and sessions belong to the client. The client does not need Splash or
model weights. Both commands use Python's standard library; the Pi client
also needs Node.js 22.19+ and the pinned Pi 1.10.0.

## Start the server

Complete the normal asset setup on the inference Mac first. Close existing
local `pi-qwen4` sessions before starting the separate LAN server, and avoid
starting the local launcher alongside it: they would load separate engines.

```sh
cd /path/to/pi-qwen
./pi-qwen4-server --host 0.0.0.0 --port 8787 --context 256k --memory 26G
```

The server stays in the foreground until Ctrl+C. It starts Splash on loopback
and exposes the authenticated gateway on port 8787. There is no Pi session on
the inference Mac. Logs are in `.state/qwen4-server/splash.log`.

### Idle pause and automatic wake

By default the gateway unloads the entire Splash process after **5 minutes**
without inference or configuration activity. Model memory and its GPU resources
are released; the small HTTP gateway stays available for the next client.
An open but idle Pi session does not keep the model loaded.

```sh
# Unload after 10 minutes idle
./pi-qwen4-server --host 0.0.0.0 --context 256k --memory 26G --idle-timeout 10m
# Keep Splash loaded until the server is stopped
./pi-qwen4-server --host 0.0.0.0 --context 256k --memory 26G --idle-timeout 0
```

The timer starts after a generation or configuration operation finishes.
Active requests, including streamed replies and engine startup, are never
interrupted by idle pause. `GET /status` and `GET /v1/models` neither wake
the model nor reset the timer, so monitoring does not prevent resource release.

The next valid generation or `POST /configure` starts Splash automatically,
using the requested context/memory or the last configuration if omitted.
Clients do not need to reconnect or use a different command. Launching
interactive Pi checks `GET /status` (validating `--context` and `--memory`
against the server's limits) and opens the TUI immediately without blocking on
`POST /configure`, even when the server is paused. Once the session starts—or
after `/qwen` changes settings—the provider warms the engine and system/tool/session
prefix cache in the background; submitting a prompt aborts any in-flight warmup
right away so the real turn runs first. `--configure-only` and `--client agy`
still wait for `POST /configure` before exiting or starting. The Pi
conversation stays on the client; the engine's prompt/KV cache is lost when
unloaded.

`pi-qwen4-remote --status` and `/qwen` show `paused`, `ready`,
`idle_timeout_seconds` and `idle_seconds`. When paused, `paused` is true
and `ready` is false; the gateway remains reachable and can wake the model.

To free the memory right away, run `pi-qwen4-remote --pause` (or send an
authenticated `POST /pause` with an empty JSON body). It unloads Splash at once
and prints the status. A running request is never interrupted: the server answers
409 and leaves the model loaded. The next request wakes the model as usual.

By default the gateway binds only `127.0.0.1`. Set `--host` to the Mac's LAN
address to expose only that interface, or `0.0.0.0` to listen on all IPv4
interfaces. Allow the chosen port in the Mac's firewall if necessary.
Use plain HTTP only on a trusted LAN; the bearer token and prompts are not
encrypted. For other networks use an SSH tunnel or a TLS reverse proxy.

On first startup the server generates a random token in
`~/.config/pi-qwen4/server-token` with permissions `0600`. `--token-file`
selects a different file. The server never prints the token.

Client capacity changes are bounded by `--context-limit` (default `1m`) and
`--memory-limit` (default: the initial `--memory` value). For example:

```sh
./pi-qwen4-server --host 0.0.0.0 --context 128k --memory 24G \
  --context-limit 256k --memory-limit 26G
```

These are allowed ceilings, not a promise that every combination will fit
the host. If startup of a new configuration fails, the gateway attempts to
restore the previous configuration and returns an error to the client.

### Images

`./qwen4_vision.py install` adds the vision tower to the Splash target (see the
README). The server checks for it at startup: the `Ready` line says `images on`
or `images off`, `GET /status` carries `vision`, and `pi-qwen4-remote` passes it to
Pi (image input) and agy (inline images). Requests up to 32 MiB pass the gateway, so
several large screenshots fit in one request. Restart the server after installing or
removing the tower; `PI_QWEN4_VISION=0` in its environment keeps it text-only.

## Run in the background on macOS

On the configured inference Mac, the user LaunchAgent is installed at
`~/Library/LaunchAgents/local.pi-qwen4-server.plist`. It runs independently
of a terminal, starts at login, and is restarted by `launchd` if it exits.
It uses the checkout's absolute path and Python interpreter; moving the
checkout requires updating the plist. This is a per-user service, so startup
requires the user to log in after a reboot.

Its configured options are port 8787 on all IPv4 interfaces, context 256K,
memory 26G, and automatic idle pause after 5 minutes. The existing server token
is reused. Logs are in `~/Library/Logs/pi-qwen4/server.log` and `error.log`;
engine logs remain in `.state/qwen4-server/splash.log`.

```sh
# Status
launchctl print "gui/$(id -u)/local.pi-qwen4-server"
# Graceful restart (KeepAlive starts it again)
launchctl kill SIGTERM "gui/$(id -u)/local.pi-qwen4-server"
# Stop until loaded again, or until the next login
launchctl bootout "gui/$(id -u)/local.pi-qwen4-server"
# Start again after bootout
launchctl bootstrap "gui/$(id -u)" \
  "$HOME/Library/LaunchAgents/local.pi-qwen4-server.plist"
```

Avoid starting a foreground server while this service is running. To change
permanent server options, edit the plist, then boot it out and bootstrap it
again. Client-side `/qwen` capacity changes still work for the running process.

## Install the client

On a client Mac or Linux computer with Python 3.9+, Node.js 22.19+ and npm:

```sh
curl -fsSL https://raw.githubusercontent.com/viktor-silakov/pi-qwen/main/install-remote.sh | bash
```

No model files, Splash runtime, Git checkout or sudo are needed. This installs
the `pi-qwen4-remote` command into `~/.local/bin` and Pi 1.10.0 privately into
`~/.local/share/pi-qwen4/pi`. Add `~/.local/bin` to PATH if needed.
The installer resolves `main` to one commit before downloading client files.
Run the same command again to update. Releases are activated after successful
download and validation; sessions remain in
`~/.local/share/pi-qwen4/remote/state` across updates.

For a pinned revision or custom install location:

```sh
curl -fsSL https://raw.githubusercontent.com/viktor-silakov/pi-qwen/main/install-remote.sh | \
  bash -s -- --ref COMMIT_SHA --prefix "$HOME/.local/share/my-qwen-client"
```

`--bin-dir` and `--pi-prefix` customize command/runtime directories.
`--source-dir /path/to/pi-qwen` installs files from a local checkout.
For a private fork, download the installer with GitHub authentication and
export `GH_TOKEN`/`GITHUB_TOKEN` for subsequent downloads, or authenticate `gh`.

Alternatively, install directly from a checkout:

```sh
cd /path/to/pi-qwen
npm install --global --ignore-scripts --prefix "$HOME/.local/share/pi-qwen4/pi" \
  @earendil-works/pi-coding-agent@1.10.0
mkdir -p "$HOME/.local/bin" "$HOME/.config/pi-qwen4"
ln -s "$PWD/pi-qwen4-remote" "$HOME/.local/bin/pi-qwen4-remote"
export PATH="$HOME/.local/bin:$PATH"
```

Copy the token securely from the inference Mac to
`~/.config/pi-qwen4/client-token` on the client. For example, using an SSH
account you already have on the inference Mac:

```sh
scp user@inference-mac:.config/pi-qwen4/server-token \
  "$HOME/.config/pi-qwen4/client-token"
chmod 600 "$HOME/.config/pi-qwen4/client-token"
export PI_QWEN4_SERVER=http://192.0.2.10:8787
```

Replace the address with the inference Mac's actual LAN IP. A different token
file can be supplied with `--token-file`. `PI_QWEN4_API_KEY`, when set,
overrides the token file. Credentials are not stored in Git or session settings.

```sh
pi-qwen4-remote --status
cd /path/to/your/project
pi-qwen4-remote
pi-qwen4-remote --context 128k --effort medium --max-tokens 8k
pi-qwen4-remote --system-agents -- --continue
pi-qwen4-remote --effort off --max-tokens 64 -- \
  --no-session --no-tools -p 'Reply with exactly OK.'
```

`--system-agents` loads `~/.agents/AGENTS.md` and `~/.agents/skills` **on the
client**. These must exist there. The client's context and memory default to
the server's current values, unless supplied by CLI flags or environment defaults.
The default effort is `low`; default output is half the context, capped at 16K.
Pass native Pi options after `--`.

### Client defaults from environment variables

Set defaults in the **client's** `~/.zshrc` (or `~/.bashrc` for Bash):

```sh
export PI_QWEN4_CONTEXT=128k
export PI_QWEN4_EFFORT=medium
export PI_QWEN4_MAX_TOKENS=8k
export PI_QWEN4_TEMPERATURE=0.3
# Optional:
export PI_QWEN4_MEMORY=26G
export PI_QWEN4_TOP_P=0.9
export PI_QWEN4_TOP_K=40
export PI_QWEN4_SEED=42
export PI_QWEN4_REPEAT_PENALTY=1.05
export PI_QWEN4_SYSTEM_AGENTS=1
```

Then reload the shell config and run `pi-qwen4-remote`. Server address and API
key remain `PI_QWEN4_SERVER` and `PI_QWEN4_API_KEY` as described above.
The system-agents setting requires the client's global rules and skills to exist.
Boolean values accept `1/0`, `true/false`, `yes/no`, and `on/off`.

Explicit CLI flags override environment defaults, including
`--no-system-agents` to disable rules/skills enabled by the environment:

```sh
pi-qwen4-remote --context 256k --effort high
pi-qwen4-remote --no-system-agents
```

Unset or empty variables keep the ordinary defaults: current server context
and memory, low effort, automatic output budget, and backend sampling defaults.
Use `unset PI_QWEN4_TEMPERATURE` to stop overriding a sampling default.
Invalid values fail with an error; an explicit CLI value replaces even an
invalid environment value. Context/memory still respect server limits and may
restart Splash. `/qwen` changes options for the current session without
modifying these environment variables.

### Connect through a vsterm tunnel

When the client cannot reach the server over the LAN (another network, or a
corporate VPN that blocks local addresses), run it through a
[vsterm](https://github.com/viktor-silakov/vsterm) tunnel to the server Mac:

```sh
pi-qwen4-remote --vsterm gpu-mac --system-agents
# or as a default in ~/.zshrc
export PI_QWEN4_VSTERM=gpu-mac
```

The client starts `vsterm forward gpu-mac <free port>:127.0.0.1:8787`, sends status,
configuration and inference to `http://127.0.0.1:<free port>`, runs Pi as its
child and stops the forward when Pi exits. In this mode `--server` (or
`PI_QWEN4_SERVER`) is the server address **as seen from the tunnel machine**;
it defaults to `http://127.0.0.1:8787`, which suits a gateway on the tunnel's
own Mac. Only plain `http` is accepted: the tunnel already encrypts the link.
`--no-vsterm` connects directly even when `PI_QWEN4_VSTERM` is set.

Requirements: `vsterm` on the client's `PATH`, signed in once with
`vsterm login` in a terminal. If the server is stopped, the client reports
`nothing answers at gpu-mac:127.0.0.1:8787`. A forward carries about 0.4 MiB/s per
connection through the relay, so a request with a very long context takes a few
extra seconds to upload; streamed replies are not slowed noticeably.

## Change settings inside Pi

The remote extension adds one command:

```text
/qwen
/qwen help
/qwen effort=medium max-tokens=8k temperature=0.3
/qwen context=128k memory=24G
/qwen top-p=0.9 top-k=40 seed=42 repeat-penalty=1.05
/qwen temperature=default seed=default
```

`/qwen` shows client settings and live server status. Settings apply to this
running Pi process. Use CLI flags again when starting a new process.
Allowed effort levels are `off`, `low`, `medium`, `high`, `xhigh`, `max`.
Pi's native thinking controls also apply to subsequent requests.

- Effort, output budget and sampling do not restart Splash.
- Context or memory changes wait for active inference, then restart Splash.
  This discards the engine's prompt/KV cache, but keeps the Pi conversation.
- Lowering context also rebuilds the engine. If the old output budget no
  longer fits, `/qwen` reduces it to half the new context, capped at 16K,
  unless an explicit, invalid `max-tokens` was provided.
- Keep context large enough for the existing conversation and output. Compact
  the conversation with Pi's `/compact` before a large reduction.
- Each client includes its context/memory with every generation request. If
  another client changed the engine, it is reconfigured before serving the
  next request. Differently configured clients can cause repeated restarts;
  agree on a common configuration to avoid the cost.
- The gateway serializes inference requests and configuration changes. A
  configuration request waits up to 5 minutes for its turn. It never
  interrupts an active generation to apply a different capacity.
- If a restart and its rollback both fail, the server reports unavailable.
  A later `/configure` request can retry a viable configuration.

To change server capacity without starting Pi:

```sh
pi-qwen4-remote --context 256k --memory 26G --configure-only
```

## API for other clients

The gateway supports authenticated `GET /status`, `GET /v1/models`,
`POST /configure`, and `POST /v1/chat/completions`, including streaming SSE.
The model ID is `local/qwen4`. Other OpenAI-compatible clients can use
`http://HOST:8787/v1` as their base URL and the server token as the API key.
Their normal `reasoning_effort`, `max_tokens` and sampling fields are forwarded.

The optional extension field `pi_qwen4` requests engine capacity atomically
with the generation. Clients that omit it use the current capacity:

```json
{
  "model": "local/qwen4",
  "messages": [{"role": "user", "content": "Hello"}],
  "stream": true,
  "reasoning_effort": "medium",
  "max_tokens": 4096,
  "temperature": 0.3,
  "pi_qwen4": {"context": 131072, "memory": "26G"}
}
```

`POST /configure` accepts `{"context": 131072, "memory": "26G"}` and returns
status after the new engine is ready. Setting `"warmup_prefix": true` inside
`pi_qwen4` on `POST /v1/chat/completions` wakes/configures the engine and returns
an empty HTTP 200 completion without forwarding a prefix-only message list to
the backend (used by the Pi provider for background warmup, falling back to
`POST /configure` on older gateways). Token counts in JSON are integers;
CLI commands and `/qwen` also accept `k`/`m` suffixes (1024-based).

## Verification

```sh
python3 -m unittest discover -s tests -v
./pi-qwen4-server --help
./pi-qwen4-remote --help
```

The HTTP tests exercise authentication, streamed output, concurrent
reconfiguration, idle pause/wake, per-request settings, input validation and rollback using
a lightweight backend. For hardware validation run real remote generations
before and after changing context/memory and inspect `Ready`, `Started`, and
`Done` lines in `.state/qwen4-server/splash.log`.
