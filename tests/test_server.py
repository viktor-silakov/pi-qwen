"""Exercise the HTTP boundary, streaming lifecycle and failed reconfiguration."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from qwen4_common import HTTP
from qwen4_server import Engine, Gateway

TOKEN = "integration-test-token-1234567890"


class Process:
    def poll(self):
        return None


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.payloads.append(payload)
        self.send_response(200)
        if payload.get("stream"):
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\n')
            self.wfile.flush()
            self.server.stream_started.set()
            self.server.finish_stream.wait(5)
            self.wfile.write(b'data: [DONE]\n\n')
        else:
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"choices":[{"message":{"content":"OK"}}]}')


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.upstream.payloads = []
        self.upstream.stream_started = threading.Event()
        self.upstream.finish_stream = threading.Event()
        self.starts, self.stops = [], []
        self.fail_context = None

        @contextmanager
        def factory(context, memory):
            if context == self.fail_context:
                raise RuntimeError("simulated capacity failure")
            self.starts.append((context, memory))
            try:
                yield f"http://127.0.0.1:{self.upstream.server_port}", Process()
            finally:
                self.stops.append((context, memory))

        self.engine = Engine(8192, "26G", 1048576, "26G", factory)
        self.engine.configure(8192, "26G")
        self.gateway = Gateway(("127.0.0.1", 0), self.engine, TOKEN)
        self.threads = []
        for server in (self.upstream, self.gateway):
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            thread.start()
            self.threads.append(thread)

    def tearDown(self):
        self.upstream.finish_stream.set()
        for server in (self.gateway, self.upstream):
            server.shutdown()
            server.server_close()
        self.engine.stop()
        for thread in self.threads:
            thread.join(5)

    def request(self, path, payload=None, token=TOKEN):
        headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json"}
        body = None if payload is None else json.dumps(payload).encode()
        return HTTP.open(Request(f"http://127.0.0.1:{self.gateway.server_port}" + path, body, headers), timeout=5)

    def completion(self, **values):
        return dict(model="local/qwen4", messages=[{"role": "user", "content": "hello"}], max_tokens=64, **values)

    def idle_clock(self):
        # Control elapsed time without sleeping; HTTP requests still use the real gateway.
        self.gateway.idle_stop.set()
        self.gateway.idle_thread.join(2)
        self.now = 0
        self.engine.clock = lambda: self.now
        self.engine.last_activity = self.now
        self.engine.idle_timeout = 10

    def test_idle_pause_status_polling_and_wake_with_requested_settings(self):
        self.idle_clock()
        self.now = 11
        with self.request("/status") as response:
            self.assertFalse(json.load(response)["paused"])
        self.assertTrue(self.engine.pause_if_idle())
        self.assertEqual(len(self.stops), 1)
        with self.request("/status") as response:
            status = json.load(response)
            self.assertTrue(status["paused"])
            self.assertFalse(status["ready"])
            self.assertEqual(status["context"], 8192)
        self.assertFalse(self.engine.pause_if_idle())
        # Invalid and unauthenticated requests must not wake a paused engine.
        with self.assertRaises(HTTPError):
            self.request("/configure", {"context": 16384}, token="wrong")
        with self.assertRaises(HTTPError):
            self.request("/configure", {"context": 0})
        self.assertEqual(len(self.starts), 1)
        with self.request("/v1/chat/completions", self.completion(
                pi_qwen4={"context": 16384, "memory": "24G"})) as response:
            self.assertEqual(json.load(response)["choices"][0]["message"]["content"], "OK")
        self.assertEqual(self.starts, [(8192, "26G"), (16384, "24G")])
        self.assertFalse(self.engine.status()["paused"])
        self.assertTrue(self.engine.status()["ready"])

    def test_idle_pause_never_interrupts_stream_and_restarts_timer_on_completion(self):
        self.idle_clock()
        stream = self.request("/v1/chat/completions", self.completion(stream=True))
        self.assertTrue(self.upstream.stream_started.wait(2))
        stream.readline()
        self.now = 100
        self.assertFalse(self.engine.pause_if_idle())
        self.assertEqual(self.stops, [])
        self.upstream.finish_stream.set()
        stream.read()
        stream.close()
        # Acquire the request lock to wait until completion bookkeeping is done.
        with self.engine.lock:
            self.assertEqual(self.engine.last_activity, 100)
        self.now = 109
        self.assertFalse(self.engine.pause_if_idle())
        self.now = 110
        self.assertTrue(self.engine.pause_if_idle())

    def test_pause_unloads_now_and_the_next_request_wakes(self):
        with self.request("/pause", {}) as response:
            status = json.load(response)
        self.assertTrue(status["paused"])
        self.assertFalse(status["ready"])
        self.assertEqual(len(self.stops), 1)
        with self.request("/pause", {}) as response:
            self.assertTrue(json.load(response)["paused"])
        self.assertEqual(len(self.stops), 1)
        with self.request("/v1/chat/completions", self.completion()) as response:
            self.assertEqual(json.load(response)["choices"][0]["message"]["content"], "OK")
        self.assertEqual(len(self.starts), 2)
        self.assertTrue(self.engine.status()["ready"])

    def test_pause_never_interrupts_a_stream(self):
        stream = self.request("/v1/chat/completions", self.completion(stream=True))
        self.assertTrue(self.upstream.stream_started.wait(2))
        stream.readline()
        with self.assertRaises(HTTPError) as caught:
            self.request("/pause", {})
        self.assertEqual(caught.exception.code, 409)
        self.assertEqual(self.stops, [])
        self.upstream.finish_stream.set()
        stream.read()
        stream.close()

    def test_pause_requires_the_token(self):
        with self.assertRaises(HTTPError) as caught:
            self.request("/pause", {}, token="wrong")
        self.assertEqual(caught.exception.code, 401)
        self.assertEqual(self.stops, [])

    def test_idle_pause_can_be_disabled(self):
        self.idle_clock()
        self.engine.idle_timeout = 0
        self.now = 100000
        self.assertFalse(self.engine.pause_if_idle())
        self.assertEqual(self.stops, [])

    def test_status_reports_whether_images_are_served(self):
        self.assertFalse(json.load(self.request("/status"))["vision"])
        self.assertTrue(Engine(8192, "26G", 1048576, "26G", vision=True).status()["vision"])

    def test_authentication_protects_status_and_configuration(self):
        for path, body in (("/status", None), ("/configure", {"context": 16384})):
            with self.assertRaises(HTTPError) as error:
                self.request(path, body, token="wrong")
            self.assertEqual(error.exception.code, 401)
        self.assertEqual(self.starts, [(8192, "26G")])

    def test_per_request_capacity_and_sampling(self):
        with self.request("/v1/chat/completions", self.completion(
                pi_qwen4={"context": 16384, "memory": "24G"}, temperature=0.2, reasoning_effort="medium")) as response:
            self.assertEqual(json.load(response)["choices"][0]["message"]["content"], "OK")
        self.assertEqual(self.starts, [(8192, "26G"), (16384, "24G")])
        forwarded = self.upstream.payloads[-1]
        self.assertNotIn("pi_qwen4", forwarded)
        self.assertEqual(forwarded["reasoning_effort"], "medium")
        self.assertEqual(forwarded["temperature"], 0.2)
        # A subsequent client requests a smaller capacity and must get it.
        with self.request("/v1/chat/completions", self.completion(pi_qwen4={"context": 8192})):
            pass
        self.assertEqual(self.engine.status()["context"], 8192)

    def test_sampling_and_effort_do_not_restart_engine(self):
        for effort in ("none", "high"):
            with self.request("/v1/chat/completions", self.completion(reasoning_effort=effort, top_k=20)):
                pass
        self.assertEqual(len(self.starts), 1)

    def test_unspecified_output_budget_fits_small_context(self):
        payload = self.completion()
        del payload["max_tokens"]
        with self.request("/v1/chat/completions", payload):
            pass
        self.assertEqual(self.upstream.payloads[-1]["max_tokens"], 4096)

    def test_invalid_capacity_and_sampling_do_not_touch_engine(self):
        for payload in (
                {"context": 0}, {"context": True}, {"memory": "100G"}, {"unexpected": 1}):
            with self.assertRaises(HTTPError) as error:
                self.request("/configure", payload)
            self.assertEqual(error.exception.code, 400)
        for values in ({"temperature": float("nan")}, {"top_p": 0}, {"seed": 1.5}, {"reasoning_effort": "bad"}):
            with self.assertRaises(HTTPError) as error:
                self.request("/v1/chat/completions", self.completion(**values))
            self.assertEqual(error.exception.code, 400)
        self.assertEqual(len(self.starts), 1)

    def test_failed_restart_restores_previous_capacity(self):
        self.fail_context = 32768
        with self.assertRaises(HTTPError) as error:
            self.request("/configure", {"context": 32768})
        self.assertEqual(error.exception.code, 503)
        state = self.engine.status()
        self.assertTrue(state["ready"])
        self.assertEqual(state["context"], 8192)
        with self.request("/v1/chat/completions", self.completion()):
            pass

    def test_stream_is_flushed_and_restart_waits_for_it(self):
        stream = self.request("/v1/chat/completions", self.completion(stream=True))
        self.assertTrue(self.upstream.stream_started.wait(2))
        self.assertTrue(stream.readline().startswith(b"data:"))
        configured = threading.Event()
        errors = []

        def configure():
            try:
                with self.request("/configure", {"context": 16384}):
                    pass
            except Exception as error:
                errors.append(error)
            finally:
                configured.set()

        thread = threading.Thread(target=configure)
        thread.start()
        self.assertFalse(configured.wait(0.1))
        # Status must remain responsive during a stream and a queued restart.
        with self.request("/status") as response:
            self.assertEqual(json.load(response)["context"], 8192)
        self.assertEqual(len(self.starts), 1)
        self.upstream.finish_stream.set()
        self.assertIn(b"[DONE]", stream.read())
        stream.close()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.engine.status()["context"], 16384)

    def test_warmup_prefix_wakes_and_configures_without_forwarding(self):
        with self.request("/pause", {}) as response:
            self.assertTrue(json.load(response)["paused"])
        with self.request("/v1/chat/completions", dict(
                model="local/qwen4", messages=[{"role": "system", "content": "system prompt"}],
                max_tokens=1, stream=False,
                pi_qwen4={"context": 16384, "memory": "24G", "warmup_prefix": True})) as response:
            body = json.load(response)
        self.assertEqual(body["id"], "chatcmpl-warmup")
        self.assertEqual(body["model"], "local/qwen4")
        self.assertEqual(body["choices"][0]["finish_reason"], "length")
        self.assertEqual(body["usage"]["total_tokens"], 0)
        self.assertEqual(self.upstream.payloads, [])
        self.assertEqual(self.starts, [(8192, "26G"), (16384, "24G")])
        status = self.engine.status()
        self.assertTrue(status["ready"])
        self.assertFalse(status["paused"])

        for bad in (
                self.completion(pi_qwen4={"warmup_prefix": "yes"}),
                self.completion(pi_qwen4={"warmup_prefix": 1}),
                dict(model="local/qwen4", messages="not-a-list", pi_qwen4={"warmup_prefix": True}),
        ):
            with self.assertRaises(HTTPError) as error:
                self.request("/v1/chat/completions", bad)
            self.assertEqual(error.exception.code, 400)
        self.assertEqual(len(self.starts), 2)
        self.assertEqual(self.upstream.payloads, [])


if __name__ == "__main__":
    unittest.main()
