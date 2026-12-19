#!/usr/bin/env bash
# Install only the LAN client and its private, pinned Pi runtime. No sudo or weights.
set -euo pipefail
umask 077

PI_REMOTE_PREFIX="${PI_QWEN4_REMOTE_PREFIX:-$HOME/.local/share/pi-qwen4/remote}"
PI_REMOTE_BIN_DIR="${PI_QWEN4_BIN_DIR:-$HOME/.local/bin}"
PI_REMOTE_PI_PREFIX="${PI_QWEN4_PI_PREFIX:-$HOME/.local/share/pi-qwen4/pi}"
PI_REMOTE_REF="main"
PI_REMOTE_SOURCE=""
PI_REMOTE_VERSION="1.10.0"

usage() {
  cat <<'EOF'
Usage: bash install-remote.sh [options]
  --prefix DIR       Client releases and persistent sessions
  --bin-dir DIR      Command directory (default: ~/.local/bin)
  --pi-prefix DIR    Private Pi npm prefix (default: ~/.local/share/pi-qwen4/pi)
  --ref REF          GitHub branch, tag or commit (default: main)
  --source-dir DIR   Install client files from a local checkout instead of GitHub
  -h, --help         Show help

Needs Python 3.9+, Node.js 22.19+ and npm on macOS/Linux.
For a private repository, use GH_TOKEN/GITHUB_TOKEN or an authenticated gh CLI.
EOF
}
while [ "$#" -gt 0 ]; do
  case "$1" in
    --prefix|--bin-dir|--pi-prefix|--ref|--source-dir)
      [ "$#" -ge 2 ] || { echo "Missing value for $1" >&2; exit 1; }
      case "$1" in
        --prefix) PI_REMOTE_PREFIX="$2" ;;
        --bin-dir) PI_REMOTE_BIN_DIR="$2" ;;
        --pi-prefix) PI_REMOTE_PI_PREFIX="$2" ;;
        --ref) PI_REMOTE_REF="$2" ;;
        --source-dir) PI_REMOTE_SOURCE="$2" ;;
      esac
      shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

case "$(uname -s)" in Darwin|Linux) ;; *) echo 'Supported systems: macOS and Linux.' >&2; exit 1 ;; esac
for PI_REMOTE_COMMAND in python3 node npm curl; do
  command -v "$PI_REMOTE_COMMAND" >/dev/null || { echo "Install $PI_REMOTE_COMMAND first." >&2; exit 1; }
done
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,9) else "Python 3.9+ is required")'
node -e 'const [a,b]=process.versions.node.split(".").map(Number); if(a<22||(a===22&&b<19)){console.error("Node.js 22.19+ is required");process.exit(1)}'

PI_REMOTE_TEMP="$(mktemp -d "${TMPDIR:-/tmp}/pi-qwen4-install.XXXXXX")"
trap 'rm -rf -- "$PI_REMOTE_TEMP"' EXIT
mkdir "$PI_REMOTE_TEMP/client"
PI_REMOTE_FILES=(pi-qwen4-remote pi-qwen4 qwen4_common.py qwen4_gemini.py qwen4-provider.ts)

if [ -n "$PI_REMOTE_SOURCE" ]; then
  for PI_REMOTE_FILE in "${PI_REMOTE_FILES[@]}"; do
    cp "$PI_REMOTE_SOURCE/$PI_REMOTE_FILE" "$PI_REMOTE_TEMP/client/$PI_REMOTE_FILE"
  done
  PI_REMOTE_COMMIT="$(python3 - "$PI_REMOTE_TEMP/client" <<'PY'
import hashlib,sys
from pathlib import Path
h=hashlib.sha256()
for p in sorted(Path(sys.argv[1]).iterdir()):
    h.update(p.name.encode()); h.update(p.read_bytes())
print('local-'+h.hexdigest())
PY
)"
else
  PI_REMOTE_TOKEN="${GH_TOKEN:-${GITHUB_TOKEN:-}}"
  PI_REMOTE_ENV_TOKEN="$PI_REMOTE_TOKEN"
  if [ -z "$PI_REMOTE_TOKEN" ] && command -v gh >/dev/null; then
    PI_REMOTE_TOKEN="$(gh auth token 2>/dev/null || true)"
  fi
  PI_REMOTE_HEADER="$PI_REMOTE_TEMP/github-header"
  write_header() {
    : > "$PI_REMOTE_HEADER"
    if [ -n "$PI_REMOTE_TOKEN" ]; then
      printf 'Authorization: Bearer %s\n' "$PI_REMOTE_TOKEN" > "$PI_REMOTE_HEADER"
    fi
  }
  download() {
    curl --fail --silent --show-error --location --retry 2 --connect-timeout 15 --max-time 180 \
      --proto '=https' --proto-redir '=https' --header "@$PI_REMOTE_HEADER" "$1" --output "$2"
  }
  PI_REMOTE_ENCODED_REF="$(python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1],safe=""))' "$PI_REMOTE_REF")"
  PI_REMOTE_API="https://api.github.com/repos/viktor-silakov/pi-qwen/commits/$PI_REMOTE_ENCODED_REF"
  write_header
  if ! download "$PI_REMOTE_API" "$PI_REMOTE_TEMP/commit.json"; then
    # Retry with the active gh account's token (for example after a rate limit).
    if [ -z "$PI_REMOTE_ENV_TOKEN" ] && command -v gh >/dev/null; then
      PI_REMOTE_TOKEN="$(gh auth token 2>/dev/null || true)"
      write_header
      download "$PI_REMOTE_API" "$PI_REMOTE_TEMP/commit.json" || {
        echo 'GitHub access failed. Authenticate gh or export GH_TOKEN with repository access.' >&2; exit 1;
      }
    else
      echo 'GitHub access failed. Check repository access and GH_TOKEN.' >&2; exit 1
    fi
  fi
  PI_REMOTE_COMMIT="$(python3 - "$PI_REMOTE_TEMP/commit.json" <<'PY'
import json,re,sys
sha=json.load(open(sys.argv[1]))['sha']
assert re.fullmatch('[0-9a-f]{40}',sha), 'GitHub returned an invalid commit'
print(sha)
PY
)"
  for PI_REMOTE_FILE in "${PI_REMOTE_FILES[@]}"; do
    download "https://raw.githubusercontent.com/viktor-silakov/pi-qwen/$PI_REMOTE_COMMIT/$PI_REMOTE_FILE" \
      "$PI_REMOTE_TEMP/client/$PI_REMOTE_FILE"
  done
fi

python3 - "$PI_REMOTE_TEMP/client" <<'PY'
import ast,sys
from pathlib import Path
root=Path(sys.argv[1])
for name in ('pi-qwen4-remote','pi-qwen4','qwen4_common.py','qwen4_gemini.py'):
    ast.parse((root/name).read_text(),filename=name)
PY
if [ ! -x "$PI_REMOTE_PI_PREFIX/bin/pi" ] || \
   [ "$("$PI_REMOTE_PI_PREFIX/bin/pi" --version 2>/dev/null)" != "$PI_REMOTE_VERSION" ]; then
  npm install --global --ignore-scripts --prefix "$PI_REMOTE_PI_PREFIX" \
    "@earendil-works/pi-coding-agent@$PI_REMOTE_VERSION"
fi
[ "$("$PI_REMOTE_PI_PREFIX/bin/pi" --version)" = "$PI_REMOTE_VERSION" ] || {
  echo 'Pinned Pi version verification failed.' >&2; exit 1;
}

# Activate only after download, syntax checks and runtime installation succeed.
# Sessions live outside release directories so an update does not hide them.
python3 - "$PI_REMOTE_TEMP/client" "$PI_REMOTE_PREFIX" "$PI_REMOTE_BIN_DIR" \
  "$PI_REMOTE_PI_PREFIX" "$PI_REMOTE_COMMIT" <<'PY'
import json,os,shlex,shutil,sys,tempfile,time
from pathlib import Path
source,prefix,bin_dir,pi_prefix,commit=sys.argv[1:]
prefix=Path(prefix).expanduser().resolve()
bin_dir=Path(bin_dir).expanduser().resolve()
pi_prefix=Path(pi_prefix).expanduser().resolve()
releases=prefix/'releases'
releases.mkdir(parents=True,exist_ok=True)
release=releases/commit
if not release.exists():
    stage=Path(tempfile.mkdtemp(prefix='.install-',dir=releases))
    try:
        shutil.copytree(source,stage,dirs_exist_ok=True)
        (stage/'pi-qwen4-remote').chmod(0o755)
        os.rename(stage,release)
    finally:
        if stage.exists(): shutil.rmtree(stage)
bin_dir.mkdir(parents=True,exist_ok=True)
current=prefix/'current'
temporary=prefix/('.current-'+str(os.getpid()))
temporary.symlink_to(release)
os.replace(temporary,current)
command=bin_dir/'pi-qwen4-remote'
shim='#!/bin/sh\n'
shim+='export PI_QWEN4_PI='+shlex.quote(str(pi_prefix/'bin/pi'))+'\n'
shim+='export PI_QWEN4_REMOTE_STATE='+shlex.quote(str(prefix/'state'))+'\n'
shim+='exec '+shlex.quote(sys.executable)+' '+shlex.quote(str(current/'pi-qwen4-remote'))+' "$@"\n'
if command.exists() or command.is_symlink():
    known=not command.is_symlink() and command.read_text(errors='replace').startswith('#!/bin/sh\nexport PI_QWEN4_PI=')
    if not known:
        backup=bin_dir/('pi-qwen4-remote.backup-'+str(time.time_ns()))
        shutil.copy2(command,backup,follow_symlinks=False)
        print('Previous command saved to',backup)
fd,name=tempfile.mkstemp(prefix='.pi-qwen4-remote-',dir=bin_dir)
with os.fdopen(fd,'w') as f:f.write(shim)
os.chmod(name,0o755)
os.replace(name,command)
(prefix/'install.json').write_text(json.dumps({'commit':commit,'pi_version':'1.10.0'},indent=2)+'\n')
print('Installed:',command)
print('Revision:',commit)
print('Sessions:',prefix/'state')
PY
printf '\nAdd the command directory to PATH if needed:\n  export PATH="%s:$PATH"\n' "$PI_REMOTE_BIN_DIR"
printf '\nNext: copy the server token to ~/.config/pi-qwen4/client-token, then run:\n'
printf '  pi-qwen4-remote --server http://SERVER_IP:8787\n'
