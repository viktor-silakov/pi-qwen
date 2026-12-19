# Asset setup and verification

Use the transfer path to reproduce a working installation. Use the download path
for a fresh Mac without access to the source machine. Allow extra disk space for
the upstream checkpoint and temporary model preparation when downloading.

## Transfer a working installation

Set `SOURCE` to the authorized SSH account and host on the source Mac. Run on the
target Mac:

```sh
SOURCE='user@source-mac'
SPLASH_HOME="$HOME/.local/share/pi-qwen4-splash"
mkdir -p "$SPLASH_HOME"
rsync -aP --exclude='/data/' "${SOURCE}:.local/share/pi-qwen4-splash/" "$SPLASH_HOME/"
```

This transfers the official runtime, the prepared NVFP4 target and the DFlash2
draft. The known working layout is about 32 GiB. The target Mac creates its own
Splash data directory.

## Download from upstream

Download the pinned [Splash 1.8.2 runtime](https://github.com/incoai/splash/releases/tag/1.8.2).
The checksum comparison must succeed before extracting the archive.

```sh
SPLASH_HOME="$HOME/.local/share/pi-qwen4-splash"
mkdir -p "$SPLASH_HOME"
DOWNLOAD_DIR="$(mktemp -d)"
(
  set -eu
  cd "$DOWNLOAD_DIR"
  ASSET='splash-1.8.2-arm64-macos26.tar.gz'
  RELEASE='https://github.com/incoai/splash/releases/download/1.8.2'
  curl -fLO "$RELEASE/$ASSET"
  curl -fLO "$RELEASE/$ASSET.sha256"
  test "$(shasum -a 256 "$ASSET" | awk '{print $1}')" = "$(awk 'NR == 1 {print $1}' "$ASSET.sha256")"
  tar -xzf "$ASSET" -C "$SPLASH_HOME"
)
```

Install the [Hugging Face CLI](https://huggingface.co/docs/huggingface_hub/guides/cli)
and download the [NVFP4 target](https://huggingface.co/RadixArk/Qwen4-35B-A3B-NVFP4)
and its [matching draft](https://huggingface.co/RadixArk/Qwen4-35B-A3B-Dflash2).
The directory name `ollama-qwen4-splash` is also used by transferred installations.

```sh
hf download RadixArk/Qwen4-35B-A3B-NVFP4 \
  --revision b5e5f103d0413640b83981af5b9cb932fd0e6d53 \
  --include '*.safetensors' --include '*.json' --include 'tokenizer-compat/*' \
  --local-dir "$SPLASH_HOME/ollama-qwen4-splash"
hf download RadixArk/Qwen4-35B-A3B-Dflash2 \
  --revision 162f0a55c9d0649a91eaf7d4514df15f6c5c95c8 \
  --include config.json --include model.safetensors \
  --local-dir "$SPLASH_HOME/qwen4-draft"
```

Splash 1.8.2 supports the upstream RadixArk checkpoint. A layout transferred from
an older installation also needs the 1.8.2 runtime folder next to it. Run the smoke test after
download to validate preparation and inference on the target Mac. The wrapper's
recommended transfer path uses the prepared layout already tested on a working Mac.

## Verify on the target Mac

Close any existing wrapper sessions before changing the defaults. Start the
following smoke test without passing `--context`.

```sh
pi-qwen4 --effort off --max-tokens 64 -- --no-session --no-tools -p 'Reply with exactly OK.'
grep 'Ready' "$HOME/Projects/pi-qwen/.state/qwen4/splash.log" | tail -1
```

Expect an `OK` reply and a fresh `Ready` line showing `context 1024K` with the
1M default. This verifies startup and a short generation. To validate a long
workload, try a representative long prompt and check the actual input token count
in the log.

On a 32 GB Mac, start with these overrides and repeat the smoke test. The 26G
budget is a starting point. Available memory and model layout determine whether
the engine can start. The 256K preset with a 26G budget passed the short smoke
test on an M5 Pro with 48 GB of unified memory. Verify it on the target Mac.

```sh
export PI_QWEN4_CONTEXT=256k
export PI_QWEN4_SPLASH_MEMORY=26G
```

If the working context meets your needs, put the overrides in your shell
configuration. Try larger windows one at a time and keep the largest one that
passes your workload. A smaller window reduces cache pressure. Startup can
still fail if the weights exceed available memory.

- `PI_QWEN4_SPLASH_DIR` overrides the asset directory.
- Splash serves images once the target holds the vision tower and its processor
  files: `./qwen4_vision.py install` adds them to a transferred target.
  `PI_QWEN4_VISION=0` keeps text only.
- `PI_QWEN4_CONTEXT` overrides the Splash context default. An explicit
  `--context` takes precedence.
- `PI_QWEN4_SPLASH_MEMORY` sets the initial Splash memory budget. It defaults to
  `34G`. It accepts sizes in `M` or `G`.
- `PI_QWEN4_SPLASH_KV` sets the KV cache format: `int8` (default), `bf16` or
  `nvfp4`. `nvfp4` takes about 0.58× the memory of `int8`; a short-prompt test
  gave the same decode speed.
- The first wrapper session establishes the server's capacity and memory budget.
  Later sessions can request that context or a smaller one. Close all sessions
  before increasing capacity or changing the budget.
- If startup fails, inspect `.state/qwen4/splash.log` in the checkout. If output
  is truncated, use a larger `--max-tokens` value within the current window or
  lower `--effort` to leave more of the output budget for the answer.
- If Pi warns that `fd` or `ripgrep` is unavailable in offline mode, install
  them with `brew install fd ripgrep` and confirm that they are on `PATH`.

The optional `--backend ollama` uses an existing Ollama installation with
`qwen4:35b-a3b-nvfp4` already available. Its default context is 8k.
