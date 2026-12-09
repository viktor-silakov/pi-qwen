# Run Splash on a separate Mac

Install the Splash runtime and weights on the inference Mac using the
[setup guide](setup.md). The client needs the repository, Python, Node.js and
the private Pi installation from the [README](../README.md). Skip asset setup
on the client. Projects, Pi sessions and tool execution stay on the client.

## Direct connection on a trusted LAN

Replace `192.0.2.50` with the inference Mac's LAN IPv4 address. Generate a key
with `openssl rand -hex 32` and enter the same value in both terminals. These commands
read the key without echoing it or placing it in shell history.

On the inference Mac, leave this running:

```sh
read -rs SPLASH_API_KEY
export SPLASH_API_KEY
./pi-qwen4 --server-only --host 192.0.2.50 --port 8000
```

On the client, in the project you want Pi to work in:

```sh
read -rs SPLASH_API_KEY
export SPLASH_API_KEY
pi-qwen4 --remote http://192.0.2.50:8000
```

The client uses the server's effective context by default. Use `--context`
to request a smaller window, or `--system-agents` to load shared instructions
from the client. The server runs until you press Ctrl+C on the inference Mac.
Use `--remote` from any Pi session that should share this server.

The LAN listener requires a key. HTTP carries the key and requests in plain
text on the LAN. Keep the port off the public internet. Use the SSH option
below when you want encrypted transport.

## Encrypted connection over SSH

Run the server on loopback on the inference Mac:

```sh
./pi-qwen4 --server-only --port 8000
```

On the client, start a tunnel with an existing SSH account on that Mac:

```sh
ssh -N -L 127.0.0.1:8000:127.0.0.1:8000 user@192.0.2.50
```

In a second client terminal:

```sh
pi-qwen4 --remote http://127.0.0.1:8000
```

When the server shell has `SPLASH_API_KEY` set, use the same key in the client
shell, including over SSH.

If you already use VS Term to reach the inference Mac, the same loopback server
also works with VS Term port forwarding. Run this in a terminal on the client
Mac, replacing `inference-mac` with the existing VS Term tunnel name:

```sh
vsterm forward inference-mac 8000:127.0.0.1:8000
```

Leave the forwarding process running and use the same loopback URL in Pi.

## Verify from the client

```sh
pi-qwen4 --remote http://192.0.2.50:8000 --effort off --max-tokens 64 -- \
  --no-session --no-tools -p 'Reply with exactly OK.'
```

Expect `OK`. Use the loopback URL instead when testing through SSH. If
connection fails, check the address, the server's Ready message and the Mac
firewall. An authentication error means the client key is missing or differs
from the server key.
