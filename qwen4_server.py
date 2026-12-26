"""Authenticated OpenAI gateway with serialized Splash reconfiguration."""
import argparse
from contextlib import contextmanager
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import signal
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request

from qwen4_common import HTTP, ROOT, local, memory_bytes, validate_capacity, validate_sampling

STATE = ROOT / ".state" / "qwen4-server"
DEFAULT_TOKEN_FILE = Path.home() / ".config/pi-qwen4/server-token"


class Engine:
    def __init__(self, context, memory, context_limit, memory_limit, factory=None,
                 idle_timeout=300, clock=time.monotonic, vision=False):
        validate_capacity(context, memory)
        if idle_timeout < 0:
            raise ValueError("idle timeout must not be negative")
        self.context_limit = context_limit
        self.memory_limit = memory_bytes(memory_limit)
        self.lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.factory = factory or local.splash_server
        self.runtime = None
        self.endpoint = None
        self.process = None
        self.closing = False
        self.clock = clock
        self.idle_timeout = idle_timeout
        self.last_activity = clock()
        self.state = dict(ready=False, active=False, paused=False, context=context, memory=memory,
                          generation=0, context_limit=context_limit, memory_limit=memory_limit,
                          vision=vision)

    def status(self):
        with self.state_lock:
            idle = max(0, self.clock() - self.last_activity)
            return dict(self.state, ready=bool(self.endpoint and self.process.poll() is None),
                        idle_timeout_seconds=self.idle_timeout, idle_seconds=int(idle))

    def update(self, **values):
        with self.state_lock:
            self.state.update(values)

    def validate(self, context, memory):
        validate_capacity(context, memory)
        if context > self.context_limit:
            raise ValueError(f"context exceeds the server limit of {self.context_limit}")
        if memory_bytes(memory) > self.memory_limit:
            raise ValueError("memory exceeds the server's --memory-limit")

    def stop(self, paused=False):
        runtime, self.runtime = self.runtime, None
        self.endpoint = None
        self.update(ready=False, paused=False)
        if runtime is not None:
            runtime.__exit__(None, None, None)
        self.update(paused=paused)

    def start(self, context, memory):
        runtime = self.factory(context, memory)
        endpoint, process = runtime.__enter__()
        self.runtime, self.endpoint, self.process = runtime, endpoint, process
        self.update(ready=True, paused=False, context=context, memory=memory,
                    generation=self.state["generation"] + 1)

    def pause_if_idle(self):
        """Never wait for, or interrupt, a request that owns the engine."""
        if not self.idle_timeout or not self.lock.acquire(blocking=False):
            return False
        try:
            if self.closing or self.runtime is None or self.clock() - self.last_activity < self.idle_timeout:
                return False
            self.stop(paused=True)
            print("Paused: idle timeout reached; Splash unloaded. The next request wakes it.", flush=True)
            return True
        finally:
            self.lock.release()

    def pause(self):
        """Unload now; returns None instead of waiting when a request owns the engine."""
        if not self.lock.acquire(blocking=False):
            return None
        try:
            if self.runtime is not None and not self.closing:
                self.stop(paused=True)
                print("Paused on request; Splash unloaded. The next request wakes it.", flush=True)
            return self.status()
        finally:
            self.lock.release()

    def configure(self, context, memory):
        """Caller owns the request lock, so an active stream cannot be interrupted."""
        if self.closing:
            raise RuntimeError("Server is shutting down")
        memory = memory.upper()
        self.validate(context, memory)
        previous = self.status()
        if previous["ready"] and (context, memory_bytes(memory)) == (
                previous["context"], memory_bytes(previous["memory"])):
            return previous
        self.stop()
        try:
            self.start(context, memory)
        except Exception as error:
            if previous["ready"]:
                try:
                    self.start(previous["context"], previous["memory"])
                except Exception as rollback:
                    raise RuntimeError(f"Reconfiguration failed: {error}; rollback failed: {rollback}") from error
            raise RuntimeError(f"Reconfiguration failed: {error}") from error
        return self.status()

    @contextmanager
    def exclusive(self):
        if not self.lock.acquire(timeout=300):
            raise TimeoutError("Server is busy; retry after the current request finishes")
        self.update(active=True)
        try:
            yield
        finally:
            with self.state_lock:
                self.last_activity = self.clock()
            self.update(active=False)
            self.lock.release()


class Gateway(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, engine, token):
        self.engine, self.token = engine, token
        self.idle_stop = threading.Event()
        self.idle_thread = None
        super().__init__(address, Handler)
        self.idle_thread = threading.Thread(target=self.watch_idle, name="qwen-idle", daemon=True)
        self.idle_thread.start()

    def watch_idle(self):
        while not self.idle_stop.wait(1):
            try:
                self.engine.pause_if_idle()
            except Exception as error:
                print(f"Idle unload failed: {error}", flush=True)

    def server_close(self):
        self.idle_stop.set()
        if self.idle_thread is not None:
            self.idle_thread.join(timeout=10)
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    # HTTP/1.0 closes streams at EOF; downstream SSE receives bytes immediately.
    server_version = "PiQwen/1"
    MAX_BODY = 32 * 1024 * 1024

    def setup(self):
        super().setup()
        self.connection.settimeout(660)

    def log_message(self, fmt, *args):
        # Never log Authorization or prompt bodies.
        print(f"{self.log_date_time_string()} {self.address_string()} {fmt % args}", flush=True)

    def send_json(self, code, value):
        body = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def dispatch(self):
        expected = "Bearer " + self.server.token
        if not secrets.compare_digest(self.headers.get("Authorization", "").encode(), expected.encode()):
            self.send_json(401, {"error": {"message": "Bearer token required"}})
            return
        engine = self.server.engine
        if self.command == "GET" and self.path == "/status":
            self.send_json(200, engine.status())
            return
        if self.command == "GET" and self.path == "/v1/models":
            self.send_json(200, {"object": "list", "data": [
                {"id": local.SPLASH_MODEL, "object": "model", "owned_by": "local"}]})
            return
        if self.command == "POST" and self.path == "/pause":
            state = engine.pause()
            if state is None:
                self.send_json(409, {"error": {"message": "A request is running; pause after it finishes"}})
            else:
                self.send_json(200, state)
            return
        if self.command != "POST" or self.path not in ("/configure", "/v1/chat/completions"):
            self.send_json(404, {"error": {"message": "Unknown endpoint"}})
            return
        if self.headers.get("Transfer-Encoding"):
            raise ValueError("Transfer-Encoding is not supported; send Content-Length")
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= self.MAX_BODY:
            raise ValueError("JSON body must be between 1 byte and 32 MiB")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("Incomplete request body")
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("Expected a JSON object")
        control = payload if self.path == "/configure" else payload.pop("pi_qwen4", {})
        if self.path == "/configure":
            if not isinstance(control, dict) or set(control) - {"context", "memory"}:
                raise ValueError("Configuration accepts only context and memory")
        else:
            if not isinstance(control, dict) or set(control) - {"context", "memory", "warmup_prefix"}:
                raise ValueError("Configuration accepts only context, memory, and warmup_prefix")
            if "warmup_prefix" in control and not isinstance(control["warmup_prefix"], bool):
                raise ValueError("warmup_prefix must be a boolean")
        # Validate before waiting, and resolve unspecified defaults under the lock.
        snapshot = engine.status()
        engine.validate(control.get("context", snapshot["context"]), control.get("memory", snapshot["memory"]))
        if self.path == "/v1/chat/completions":
            if payload.get("model") != local.SPLASH_MODEL:
                raise ValueError(f"model must be {local.SPLASH_MODEL}")
            if not isinstance(payload.get("messages"), list):
                raise ValueError("messages must be an array")
            sampling = {key: payload[key] for key in (
                "temperature", "top_p", "top_k", "seed", "repetition_penalty") if key in payload}
            validate_sampling(sampling)
            maximum = payload.get("max_tokens")
            if maximum is not None and (type(maximum) is not int or maximum <= 0):
                raise ValueError("max_tokens must be a positive integer")
            effort = payload.get("reasoning_effort")
            if effort not in (None, "none", *local.EFFORTS):
                raise ValueError("unsupported reasoning_effort")
        with engine.exclusive():
            snapshot = engine.status()
            context = control.get("context", snapshot["context"])
            if self.path == "/v1/chat/completions":
                maximum = maximum if maximum is not None else min(16384, context // 2)
                if maximum >= context:
                    raise ValueError("max_tokens must be less than context")
                payload["max_tokens"] = maximum
            state = engine.configure(context, control.get("memory", snapshot["memory"]))
            if self.path == "/configure":
                self.send_json(200, state)
                return
            if control.get("warmup_prefix"):
                self.send_json(200, {
                    "id": "chatcmpl-warmup",
                    "object": "chat.completion",
                    "model": local.SPLASH_MODEL,
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": ""}, "finish_reason": "length"}],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                })
                return
            request = Request(engine.endpoint + self.path, json.dumps(payload).encode(),
                              {"Content-Type": "application/json"})
            try:
                upstream = HTTP.open(request, timeout=600)
            except HTTPError as error:
                self.send_json(error.code, {"error": {"message": error.read(8192).decode(errors="replace")}})
                return
            with upstream:
                self.send_response(upstream.status)
                self.send_header("Content-Type", upstream.headers.get("Content-Type", "application/json"))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.response_started = True
                while True:
                    chunk = upstream.read1(16384)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()

    def handle_request(self):
        self.response_started = False
        try:
            self.dispatch()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (ValueError, TypeError) as error:
            if not self.response_started:
                self.send_json(400, {"error": {"message": str(error)}})
        except (OSError, RuntimeError, URLError) as error:
            if not self.response_started:
                self.send_json(503, {"error": {"message": str(error)}})

    do_GET = handle_request
    do_POST = handle_request


def load_token(path):
    path = path.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as stream:
            stream.write(secrets.token_urlsafe(32) + "\n")
    token = path.read_text().strip()
    if len(token) < 24 or any(char.isspace() for char in token):
        raise ValueError("token file must contain one token of at least 24 characters")
    return token


def duration(value):
    import re
    match = re.fullmatch(r"([0-9]+)([smh]?)", value.lower())
    if not match:
        raise argparse.ArgumentTypeError("expected seconds or a duration such as 30s, 5m, 1h; 0 disables idle pause")
    return int(match[1]) * {"": 1, "s": 1, "m": 60, "h": 3600}[match[2]]


def main():
    parser = argparse.ArgumentParser(description="Serve local Qwen4 persistently over an authenticated LAN API.")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (use a LAN IP or 0.0.0.0 for LAN access)")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--context", type=local.tokens, default=os.environ.get("PI_QWEN4_CONTEXT", "256k"))
    parser.add_argument("--memory", default=os.environ.get("PI_QWEN4_SPLASH_MEMORY", "26G"))
    parser.add_argument("--context-limit", type=local.tokens, default=local.MAX_CONTEXT,
                        help="largest context clients may request (default: 1m)")
    parser.add_argument("--memory-limit", help="largest memory budget clients may request (default: --memory)")
    parser.add_argument("--idle-timeout", type=duration, default=300,
                        help="unload Splash after this much inactivity (default: 5m; 0 disables); requests wake it")
    parser.add_argument("--token-file", type=Path, default=DEFAULT_TOKEN_FILE,
                        help="shared bearer token; a private random token is created if missing")
    args = parser.parse_args()
    validate_capacity(args.context_limit, args.memory_limit or args.memory)
    engine = Engine(args.context, args.memory.upper(), args.context_limit, args.memory_limit or args.memory,
                    idle_timeout=args.idle_timeout, vision=local.splash_vision())
    engine.validate(args.context, args.memory)
    token = load_token(args.token_file)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    local.STATE = STATE
    local.splash_command(args.context, args.memory)
    with local.inference_lease(), (STATE / "server.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("A pi-qwen4-server is already running from this checkout") from None
        client = local.connect()
        if client is not None:
            client.close()
            raise RuntimeError("Close local pi-qwen4 sessions before starting the LAN server")
        with Gateway((args.host, args.port), engine, token) as gateway:
            def terminate(_signal, _frame):
                raise KeyboardInterrupt
            signal.signal(signal.SIGTERM, terminate)
            try:
                with engine.exclusive():
                    engine.configure(args.context, args.memory)
                print(f"Ready: http://{args.host}:{gateway.server_port}; images {'on' if engine.state['vision'] else 'off'}; "
                      f"token file: {args.token_file}", flush=True)
                gateway.serve_forever(poll_interval=0.2)
            except KeyboardInterrupt:
                pass
            finally:
                # Handlers must finish before their engine is taken away.
                engine.closing = True
                with engine.exclusive():
                    engine.stop()
