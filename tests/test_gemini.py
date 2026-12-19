"""Verify the Gemini API adapter that lets Antigravity CLI (agy) use the Qwen4 server."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from qwen4_gemini import GeminiAdapter, Stream, merge, to_openai  # noqa: E402

TOOLS = [{"functionDeclarations": [{"name": "read_file", "description": "Read a file.", "parametersJsonSchema": {
    "$schema": "https://json-schema.org/draft/2020-12/schema", "type": "object",
    "properties": {"Path": {"type": "string"}}, "required": ["Path"]}}]},
    {"googleSearch": {}}]


def request_body(**extra):
    body = {
        "systemInstruction": {"role": "user", "parts": [{"text": "You are a test agent."}]},
        "contents": [
            {"role": "user", "parts": [{"text": "Read notes.txt"}]},
            {"role": "model", "parts": [{"text": "plan", "thought": True},
                                        {"functionCall": {"id": "call_a", "name": "read_file", "args": {"Path": "/w/notes.txt"}},
                                         "thoughtSignature": "c2ln"}]},
            # agy sends tool results in a "model" turn.
            {"role": "model", "parts": [{"functionResponse": {"id": "call_a", "name": "read_file",
                                                              "response": {"output": "secret number: 21"}}}]},
        ],
        "tools": TOOLS,
        "generationConfig": {"maxOutputTokens": 65536, "thinkingConfig": {"includeThoughts": True, "thinkingLevel": "MEDIUM"}},
    }
    body.update(extra)
    return body


class ConversionTests(unittest.TestCase):
    def test_tool_turns_become_openai_messages(self):
        request = to_openai(request_body(), "variant", max_tokens=16384)
        self.assertEqual([m["role"] for m in request["messages"]], ["system", "user", "assistant", "tool"])
        call = request["messages"][2]["tool_calls"][0]
        self.assertEqual((call["id"], call["function"]["name"], json.loads(call["function"]["arguments"])),
                         ("call_a", "read_file", {"Path": "/w/notes.txt"}))
        self.assertEqual(request["messages"][3], {"role": "tool", "tool_call_id": "call_a", "content": "secret number: 21"})
        self.assertNotIn("plan", json.dumps(request["messages"]))
        self.assertEqual(len(request["tools"]), 1)
        self.assertNotIn("$schema", request["tools"][0]["function"]["parameters"])
        self.assertEqual((request["max_tokens"], request["reasoning_effort"], request["model"]), (16384, "medium", "variant"))
        self.assertTrue(request["stream"])

    def test_responses_without_ids_match_calls_by_name(self):
        body = request_body()
        del body["contents"][1]["parts"][1]["functionCall"]["id"]
        del body["contents"][2]["parts"][0]["functionResponse"]["id"]
        messages = to_openai(body, "variant")["messages"]
        self.assertEqual(messages[2]["tool_calls"][0]["id"], messages[3]["tool_call_id"])

    def test_effort_json_mode_schema_types_and_attachments(self):
        body = request_body(generationConfig={
            "thinkingConfig": {"thinkingBudget": 0}, "responseMimeType": "application/json",
            "responseSchema": {"type": "OBJECT", "properties": {"title": {"type": "STRING"}}}})
        body["contents"].append({"role": "user", "parts": [{"inlineData": {"mimeType": "image/png", "data": "AA=="}}]})
        request = to_openai(body, "variant", identity="You are Qwen.")
        self.assertEqual(request["reasoning_effort"], "none")
        self.assertIn('"type": "object"', request["messages"][0]["content"])
        self.assertIn("You are Qwen.", request["messages"][0]["content"])
        self.assertIn("image/png attachment omitted", request["messages"][-1]["content"])
        self.assertEqual(to_openai(request_body(), "v", effort="off")["reasoning_effort"], "none")
        self.assertEqual(to_openai(request_body(), "v", effort="high")["reasoning_effort"], "high")
        self.assertNotIn("max_tokens", to_openai(request_body(generationConfig={}), "v"))

    def test_stream_chunks_become_gemini_parts(self):
        stream = Stream("qwen4")
        out = stream.feed({"choices": [{"delta": {"reasoning_content": "think"}}]})
        out += stream.feed({"choices": [{"delta": {"content": "Hi"}}]})
        out += stream.feed({"choices": [{"delta": {"tool_calls": [
            {"index": 0, "id": "c1", "function": {"name": "read_file", "arguments": '{"Pa'}}]}}]})
        out += stream.feed({"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": 'th": "/x"}'}}]},
                                         "finish_reason": "tool_calls"}]})
        stream.feed({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                                              "completion_tokens_details": {"reasoning_tokens": 2}}})
        last = stream.close()
        self.assertEqual([p for value in out for p in value["candidates"][0]["content"]["parts"]],
                         [{"text": "think", "thought": True}, {"text": "Hi"}])
        self.assertEqual(last["candidates"][0]["content"]["parts"],
                         [{"functionCall": {"id": "c1", "name": "read_file", "args": {"Path": "/x"}}}])
        self.assertEqual(last["candidates"][0]["finishReason"], "STOP")
        self.assertEqual(last["usageMetadata"], {"promptTokenCount": 10, "candidatesTokenCount": 5,
                                                 "totalTokenCount": 15, "thoughtsTokenCount": 2})
        merged = merge(out + [last])
        self.assertEqual(len(merged["candidates"][0]["content"]["parts"]), 3)

    def test_length_limit_maps_to_max_tokens(self):
        stream = Stream("qwen4")
        stream.feed({"choices": [{"delta": {"content": "x"}, "finish_reason": "length"}]})
        self.assertEqual(stream.close()["candidates"][0]["finishReason"], "MAX_TOKENS")


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append((self.path, self.headers.get("Authorization"), body))
        if self.server.fail:
            data = json.dumps({"error": {"message": "Server is busy"}}).encode()
            self.send_response(503)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for chunk in ({"choices": [{"delta": {"reasoning_content": "hmm"}}]},
                      {"choices": [{"delta": {"content": "pong"}, "finish_reason": "stop"}]},
                      {"choices": [], "usage": {"prompt_tokens": 3, "completion_tokens": 1}}):
            self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.upstream.seen, self.upstream.fail = [], False
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        endpoint = f"http://127.0.0.1:{self.upstream.server_address[1]}"
        self.adapter = GeminiAdapter(endpoint, "test-token", "variant", 262144, 8192,
                                     control={"context": 262144, "memory": "26G"}, sampling={"temperature": 0.3}).start()

    def tearDown(self):
        for server in (self.adapter, self.upstream):
            server.shutdown()
            server.server_close()

    def post(self, method, body=None):
        request = Request(f"{self.adapter.url}/v1beta/models/qwen4:{method}", json.dumps(body or request_body()).encode(),
                          {"Content-Type": "application/json", "x-goog-api-key": "ignored"})
        with urlopen(request, timeout=10) as response:
            return response.read().decode()

    def test_stream_reaches_the_server_with_its_token_and_returns_sse(self):
        events = [json.loads(line[6:]) for line in self.post("streamGenerateContent?alt=sse").splitlines()
                  if line.startswith("data: ")]
        path, auth, body = self.upstream.seen[0]
        self.assertEqual((path, auth), ("/v1/chat/completions", "Bearer test-token"))
        self.assertEqual((body["model"], body["pi_qwen4"], body["temperature"], body["max_tokens"]),
                         ("variant", {"context": 262144, "memory": "26G"}, 0.3, 8192))
        self.assertIn("served by pi-qwen4-server", body["messages"][0]["content"])
        parts = [p for event in events for p in event["candidates"][0]["content"]["parts"]]
        self.assertEqual(parts, [{"text": "hmm", "thought": True}, {"text": "pong"}])
        self.assertEqual(events[-1]["usageMetadata"]["totalTokenCount"], 4)

    def test_generate_content_returns_one_response(self):
        value = json.loads(self.post("generateContent"))
        self.assertEqual(value["candidates"][0]["content"]["parts"][-1], {"text": "pong"})

    def test_server_errors_become_gemini_errors(self):
        self.upstream.fail = True
        with self.assertRaises(HTTPError) as caught:
            self.post("streamGenerateContent?alt=sse")
        error = json.loads(caught.exception.read())["error"]
        self.assertEqual((caught.exception.code, error["status"]), (503, "UNAVAILABLE"))
        self.assertIn("Server is busy", error["message"])

    def test_models_and_count_tokens_answer_locally(self):
        with urlopen(f"{self.adapter.url}/v1beta/models/qwen4", timeout=10) as response:
            self.assertEqual(json.load(response)["inputTokenLimit"], 262144)
        self.assertGreater(json.loads(self.post("countTokens", {"contents": [{"parts": [{"text": "x" * 40}]}]}))["totalTokens"], 0)
        self.assertEqual(self.upstream.seen, [])


class ImageTests(unittest.TestCase):
    PNG = {"inlineData": {"mimeType": "image/png", "data": "iVBORw0K"}}

    def body(self, *contents):
        return {"contents": list(contents)}

    def test_inline_images_reach_the_model_only_with_vision(self):
        body = self.body({"role": "user", "parts": [{"text": "What is "}, {"text": "this?"}, self.PNG,
                                                    {"inlineData": {"mimeType": "application/pdf", "data": "JVBE"}}]})
        content = to_openai(body, "local/qwen4", vision=True)["messages"][0]["content"]
        self.assertEqual(content[0], {"type": "text", "text": "What is this?"})
        self.assertEqual(content[1], {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0K"}})
        self.assertIn("application/pdf attachment omitted", content[2]["text"])
        text_only = to_openai(body, "local/qwen4")["messages"][0]["content"]
        self.assertIsInstance(text_only, str)
        self.assertIn("image/png attachment omitted", text_only)

    def test_tool_images_follow_the_tool_messages_and_precede_the_reply(self):
        body = self.body(
            {"role": "user", "parts": [{"text": "Look at a.png and b.png"}]},
            {"role": "model", "parts": [{"functionCall": {"id": "c1", "name": "view", "args": {"p": "a.png"}}},
                                        {"functionCall": {"id": "c2", "name": "view", "args": {"p": "b.png"}}}]},
            {"role": "model", "parts": [
                {"functionResponse": {"id": "c1", "name": "view", "response": {"output": "a.png"}, "parts": [self.PNG]}},
                {"functionResponse": {"id": "c2", "name": "view", "response": {"output": "b.png"}}}]},
            {"role": "model", "parts": [{"text": "Both are charts."}]})
        roles = [(m["role"], m.get("tool_call_id")) for m in to_openai(body, "local/qwen4", vision=True)["messages"]]
        self.assertEqual(roles, [("user", None), ("assistant", None), ("tool", "c1"), ("tool", "c2"),
                                 ("user", None), ("assistant", None)])
        images = to_openai(body, "local/qwen4", vision=True)["messages"][4]["content"]
        self.assertEqual(images[1]["type"], "image_url")
        without = to_openai(body, "local/qwen4")["messages"]
        self.assertEqual([m["role"] for m in without], ["user", "assistant", "tool", "tool", "assistant"])
        self.assertIn("image/png attachment omitted", without[2]["content"])


if __name__ == "__main__":
    unittest.main()