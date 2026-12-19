#!/usr/bin/env python3
"""Add the Qwen4 vision tower to the Splash target, so pi-qwen4 and pi-qwen4-server serve images.

The transferred target layout keeps only the language model. The tower (333 BF16 tensors,
about 0.9 GB) sits in one contiguous span of a shard of the upstream NVFP4 release, so only
that span is downloaded, by HTTP range requests, at a pinned revision and checked by digest.
The three processor configurations come from the same revision. Restart pi-qwen4-server (or
the local Splash) afterwards; PI_QWEN4_VISION=0 keeps it text-only without removing anything.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import sys
from urllib.request import Request, build_opener, ProxyHandler

REPOSITORY = "RadixArk/Qwen4-35B-A3B-NVFP4"
REVISION = "b5e5f103d0413640b83981af5b9cb932fd0e6d53"
BASE = f"https://huggingface.co/{REPOSITORY}/resolve/{REVISION}/"
SHARD = "model-00006-of-00011.safetensors"
TOWER = "model-vision.safetensors"
TOWER_SHA256 = "f9c14f3d6f0f644a689e3876cc5f2a262a7112d158bdbf8db916deaa9887dd7f"
CONFIGS = {
    "preprocessor_config.json": "87f21cf5bc2c54d3932ae6f9c1a7a7bae4fa08f622a78b92242ff291f1aaad3b",
    "processor_config.json": "7d9a7834fe6f1b1510142f99002d51cef1654761976925642f08997b4dc276af",
    "video_preprocessor_config.json": "c84e9c5e79d3d05b7cdd19362a03d9b41cc1cc1af4c41b7ddabe399c1628a85a",
}
INDEX = "model.safetensors.index.json"
TEXT_INDEX = "model.safetensors.index.text-only.json"
PREFIX = "model.visual."
HTTP = build_opener()
CHUNK = 8 << 20


def fetch(url, start=None, end=None):
    """The response for url, or for its bytes start..end (inclusive)."""
    headers = {} if start is None else {"Range": f"bytes={start}-{end}"}
    response = HTTP.open(Request(url, headers=headers), timeout=120)
    if start is not None and response.status != 206:
        raise RuntimeError(f"{url} ignored the byte range (HTTP {response.status})")
    return response


def digest(path):
    hasher = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            hasher.update(block)
    return hasher.hexdigest()


def tower_header(shard_url):
    """The shard's header offset and its tower tensors, which must lie in one span of their own."""
    size = struct.unpack("<Q", fetch(shard_url, 0, 7).read())[0]
    header = json.loads(fetch(shard_url, 8, 8 + size - 1).read())
    tower = {name: entry for name, entry in header.items() if name.startswith(PREFIX)}
    if not tower:
        raise RuntimeError(f"{SHARD} holds no {PREFIX}* tensors")
    start = min(entry["data_offsets"][0] for entry in tower.values())
    end = max(entry["data_offsets"][1] for entry in tower.values())
    inside = [name for name, entry in header.items() if name != "__metadata__" and name not in tower
              and entry["data_offsets"][0] < end and entry["data_offsets"][1] > start]
    if inside:
        raise RuntimeError(f"{SHARD} mixes other tensors into the tower span: {inside[:3]}")
    return 8 + size, start, end, tower


def download_tower(target, shard_url=None):
    """Write the tower tensors as a safetensors file of their own; return their names."""
    shard_url = shard_url or BASE + SHARD
    data, start, end, tower = tower_header(shard_url)
    header = {name: dict(entry, data_offsets=[entry["data_offsets"][0] - start, entry["data_offsets"][1] - start])
              for name, entry in tower.items()}
    header["__metadata__"] = {"format": "pt"}
    encoded = json.dumps(header, separators=(",", ":")).encode()
    encoded += b" " * (-len(encoded) % 8)
    part = target / (TOWER + ".part")
    print(f"Downloading the vision tower ({(end - start) / 2**30:.2f} GiB) from {REPOSITORY}...", flush=True)
    with open(part, "wb") as output:
        output.write(struct.pack("<Q", len(encoded)) + encoded)
        received = 0
        with fetch(shard_url, data + start, data + end - 1) as response:
            for block in iter(lambda: response.read(CHUNK), b""):
                output.write(block)
                received += len(block)
    if received != end - start:
        part.unlink()
        raise RuntimeError(f"the download ended after {received} of {end - start} bytes")
    if digest(part) != TOWER_SHA256:
        part.unlink()
        raise RuntimeError(f"{TOWER} does not match its pinned digest")
    part.replace(target / TOWER)
    return sorted(tower)


def tower_names(path):
    with open(path, "rb") as stream:
        size = struct.unpack("<Q", stream.read(8))[0]
        return sorted(name for name in json.loads(stream.read(size)) if name.startswith(PREFIX))


def write_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2) + "\n")
    temporary.replace(path)


def install(target, base=BASE, shard_url=None):
    index_path = target / INDEX
    if not (target / "config.json").is_file() or not index_path.is_file():
        raise RuntimeError(f"{target} is not a Splash target (config.json and {INDEX} are missing)")
    for name, expected in CONFIGS.items():
        path = target / name
        if path.is_file() and digest(path) == expected:
            continue
        part = path.with_name(name + ".part")
        with fetch(base + name) as response:
            part.write_bytes(response.read())
        if digest(part) != expected:
            part.unlink()
            raise RuntimeError(f"{name} does not match its pinned digest")
        part.replace(path)
    index = json.loads(index_path.read_text())
    weights = index["weight_map"]
    if any(name.startswith(PREFIX) and file != TOWER for name, file in weights.items()):
        print(f"{target} already holds the vision tower in its own shards; processor files are in place.")
        return
    tower = target / TOWER
    names = tower_names(tower) if tower.is_file() and digest(tower) == TOWER_SHA256 else download_tower(target, shard_url)
    if not (target / TEXT_INDEX).exists():
        write_json(target / TEXT_INDEX, index)
    weights.update({name: TOWER for name in names})
    write_json(index_path, index)
    print(f"Vision tower installed in {target}. Restart pi-qwen4-server or local pi-qwen4 sessions to serve images.")


def remove(target):
    text_index = target / TEXT_INDEX
    if text_index.is_file():
        text_index.replace(target / INDEX)
    (target / TOWER).unlink(missing_ok=True)
    print(f"{target} serves text only after the next Splash start.")


def main():
    parser = argparse.ArgumentParser(description="Install or remove the Qwen4 vision tower for Splash.")
    parser.add_argument("action", choices=("install", "remove", "status"))
    parser.add_argument("--splash-dir", type=Path, help="Splash home (default: PI_QWEN4_SPLASH_DIR or ~/.local/share/pi-qwen4-splash)")
    args = parser.parse_args()
    if args.splash_dir:
        os.environ["PI_QWEN4_SPLASH_DIR"] = str(args.splash_dir)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from qwen4_common import local
    target = local.SPLASH_HOME / local.SPLASH_TARGET_NAME
    if args.action == "install":
        install(target)
    elif args.action == "remove":
        remove(target)
    print("Images: " + ("on" if local.splash_vision() else "off") +
          (" (PI_QWEN4_VISION turns them off)" if os.environ.get("PI_QWEN4_VISION") else ""))


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, ValueError, KeyError) as error:
        sys.exit(f"qwen4_vision: {error}")
