"""Shared helpers for the LAN server and its Pi client (stdlib only)."""
import importlib.machinery
import importlib.util
import json
import math
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import Request, build_opener, ProxyHandler

ROOT = Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("pi_qwen4_local", str(ROOT / "pi-qwen4"))
spec = importlib.util.spec_from_loader(loader.name, loader)
local = importlib.util.module_from_spec(spec)
loader.exec_module(local)
HTTP = build_opener(ProxyHandler({}))


def memory_bytes(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]*[MG]", value.upper()):
        raise ValueError("memory must be a positive size in M or G (for example, 26G)")
    return int(value[:-1]) * (1024**2 if value[-1].upper() == "M" else 1024**3)


def validate_capacity(context, memory):
    if type(context) is not int or not 2048 <= context <= local.MAX_CONTEXT:
        raise ValueError("context must be an integer between 2048 and 1048576 tokens")
    memory_bytes(memory)


def validate_sampling(sampling):
    for name, value in sampling.items():
        if name not in ("temperature", "top_p", "top_k", "seed", "repetition_penalty"):
            raise ValueError(f"unsupported sampling option: {name}")
        if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
            raise ValueError(f"invalid {name}")
        if name in ("seed", "top_k") and type(value) is not int:
            raise ValueError(f"{name} must be an integer")
        if name == "temperature" and value > 2:
            raise ValueError("temperature must be between 0 and 2")
        if name == "top_p" and not 0 < value <= 1:
            raise ValueError("top_p must be greater than 0 and at most 1")
        if name == "repetition_penalty" and value == 0:
            raise ValueError("repetition_penalty must be positive")


def request_json(endpoint, path, token, payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    request = Request(endpoint + path, body, {
        "Authorization": "Bearer " + token, "Content-Type": "application/json",
    })
    try:
        with HTTP.open(request, timeout=600) as response:
            return json.load(response)
    except HTTPError as error:
        message = error.read(8192).decode(errors="replace")
        raise RuntimeError(f"Server returned HTTP {error.code}: {message}") from None
