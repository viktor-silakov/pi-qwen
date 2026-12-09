# Pi Qwen agent guide

- Read [README.md](README.md) and [the setup guide](docs/setup.md) before
  installing. Run OS, memory and disk checks on the target Mac before copying
  large files. In VS Term, verify which host executes each command.
- For an inference server and separate Pi client, follow the [LAN setup
  guide](docs/lan.md). Install model assets on the server.
- Keep the wrapper's pinned Pi installation separate from the user's regular
  Pi. Keep runtime packages, model weights, logs, sessions, and local settings
  out of Git.
- Use the documented context and memory overrides to tune a machine. Confirm
  startup with the wrapper's log and confirm generation with a real local
  request. Report the largest context actually tested, the input size used,
  and whether only the startup window was checked.
- `pi-qwen4` owns the server lifecycle and `qwen4-provider.ts` adapts the local
  API to Pi. Check CLI help after changing options and test the normal wrapper
  entry point after changing startup or provider behavior.
