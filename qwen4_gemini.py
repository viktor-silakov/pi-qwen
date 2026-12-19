"""Serve the Gemini API that Antigravity CLI (agy) speaks on top of a pi-qwen4-server (stdlib only).

agy sends Gemini streamGenerateContent requests when it runs with modelProvider "gemini" and
GOOGLE_GEMINI_BASE_URL. This adapter listens on 127.0.0.1, turns each request into an OpenAI
chat completion for the gateway and turns the answer back into Gemini responses.
"""
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import Request

from qwen4_common import HTTP

EFFORTS = {"MINIMAL": "low", "LOW": "low", "MEDIUM": "medium", "HIGH": "high"}
STATUS = {400: "INVALID_ARGUMENT", 401: "UNAUTHENTICATED", 403: "PERMISSION_DENIED", 404: "NOT_FOUND",
          429: "RESOURCE_EXHAUSTED", 500: "INTERNAL", 503: "UNAVAILABLE", 504: "DEADLINE_EXCEEDED"}
FINISH = {"stop": "STOP", "tool_calls": "STOP", "function_call": "STOP", "length": "MAX_TOKENS",
          "content_filter": "SAFETY"}


def schema(value):
    """Gemini Schema (upper-case types) or JSON Schema -> plain JSON Schema."""
    if isinstance(value, list):
        return [schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for key, item in value.items():
        if key == "$schema":
            continue
        if key == "type" and isinstance(item, str):
            out[key] = item.lower()
        elif key in ("properties", "$defs", "definitions") and isinstance(item, dict):
            out[key] = {name: schema(sub) for name, sub in item.items()}
        else:
            out[key] = schema(item)
    return out


def text_of(part):
    if "text" in part:
        return part["text"]
    if "inlineData" in part or "fileData" in part:
        data = part.get("inlineData") or part.get("fileData") or {}
        return f"[{data.get('mimeType', 'file')} attachment omitted: the model cannot read it here]"
    if "executableCode" in part:
        return part["executableCode"].get("code", "")
    if "codeExecutionResult" in part:
        return part["codeExecutionResult"].get("output", "")
    return ""


def image_of(part):
    """An inline image part as an OpenAI image_url part, or None for anything else."""
    data = part.get("inlineData") or {}
    mime = str(data.get("mimeType", ""))
    if not mime.startswith("image/") or not data.get("data"):
        return None
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data['data']}"}}


def user_content(items):
    """Text alone stays a string; with images it becomes OpenAI content parts in their order."""
    if all(isinstance(item, str) for item in items):
        return "".join(items)
    parts = []
    for item in items:
        if isinstance(item, str):
            if not item:
                continue
            if parts and parts[-1]["type"] == "text":
                parts[-1]["text"] += item
            else:
                parts.append({"type": "text", "text": item})
        else:
            parts.append(item)
    return parts


def tool_output(response):
    if isinstance(response, dict) and set(response) <= {"output", "content"}:
        value = response.get("output", response.get("content"))
        if isinstance(value, str):
            return value
    return json.dumps(response, ensure_ascii=False)


def to_openai(body, model, effort=None, max_tokens=None, sampling=None, identity=None, vision=False):
    """Gemini GenerateContentRequest -> OpenAI chat completion request. With vision, inline images
    go to the model; without it, each one becomes a note that it was left out."""
    messages = []
    system = "\n\n".join(text_of(p) for p in (body.get("systemInstruction") or {}).get("parts", []) if text_of(p))
    if identity and system:
        system += "\n\n" + identity
    config = body.get("generationConfig") or {}
    mime = config.get("responseMimeType")
    shape = config.get("responseJsonSchema") or config.get("responseSchema")
    if mime == "application/json":
        rule = "Answer with one JSON value only, without Markdown fences."
        if shape:
            rule += " It must match this JSON Schema: " + json.dumps(schema(shape), ensure_ascii=False)
        system = (system + "\n\n" + rule).strip()
    if system:
        messages.append({"role": "system", "content": system})
    pending = []  # tool call ids of the last assistant turn, matched by name then order
    counter = 0
    # Images in tool results: tool messages carry text only, so they follow the tool messages as user content.
    tool_images = []

    def emit_tool_images():
        if tool_images:
            messages.append({"role": "user", "content": [
                {"type": "text", "text": "Images returned by the tool calls above:"}, *tool_images]})
            tool_images.clear()

    def media(part):
        return (image_of(part) if vision else None) or text_of(part)

    for content in body.get("contents") or []:
        model_turn = content.get("role") == "model"
        said, calls, asked = [], [], []

        def flush():
            nonlocal said, calls, asked, pending
            if said or calls or any(asked):
                emit_tool_images()
            if said or calls:
                message = {"role": "assistant", "content": "".join(said) or (None if calls else "")}
                if calls:
                    message["tool_calls"] = calls
                    pending = [(c["id"], c["function"]["name"]) for c in calls]
                messages.append(message)
            if any(asked):
                messages.append({"role": "user", "content": user_content(asked)})
            said, calls, asked = [], [], []

        # agy sends function responses in "model" turns too, so parts decide the message type.
        for part in content.get("parts") or []:
            if part.get("thought"):
                continue
            if "functionCall" in part:
                if asked:
                    flush()
                call = part["functionCall"]
                counter += 1
                calls.append({"id": call.get("id") or f"call_{counter}", "type": "function", "function": {
                    "name": call.get("name", ""), "arguments": json.dumps(call.get("args") or {}, ensure_ascii=False)}})
            elif "functionResponse" in part:
                flush()
                result = part["functionResponse"]
                call_id = result.get("id")
                if not call_id:
                    match = next((p for p in pending if p[1] == result.get("name")), pending[0] if pending else None)
                    call_id = match[0] if match else f"call_{counter}"
                pending = [p for p in pending if p[0] != call_id]
                extra = [media(p) for p in result.get("parts") or [] if "inlineData" in p or "fileData" in p]
                notes = [item for item in extra if isinstance(item, str)]
                tool_images.extend(item for item in extra if not isinstance(item, str))
                messages.append({"role": "tool", "tool_call_id": call_id,
                                 "content": "\n".join([tool_output(result.get("response")), *notes])})
            elif model_turn:
                if asked:
                    flush()
                said.append(text_of(part))
            else:
                if said or calls:
                    flush()
                asked.append(media(part))
        flush()
    emit_tool_images()
    request = {"model": model, "messages": messages, "stream": True,
               "stream_options": {"include_usage": True}}
    tools = [{"type": "function", "function": {
                "name": f["name"], "description": f.get("description", ""),
                "parameters": schema(f.get("parametersJsonSchema") or f.get("parameters") or {"type": "object", "properties": {}})}}
             for tool in body.get("tools") or [] for f in tool.get("functionDeclarations") or []]
    if tools:
        request["tools"] = tools
        mode = ((body.get("toolConfig") or {}).get("functionCallingConfig") or {}).get("mode")
        if mode in ("ANY", "VALIDATED"):
            request["tool_choice"] = "required"
        elif mode == "NONE":
            request["tool_choice"] = "none"
    limit = config.get("maxOutputTokens")
    if max_tokens:
        limit = min(limit or max_tokens, max_tokens)
    if limit:
        request["max_tokens"] = int(limit)
    for source, target in (("temperature", "temperature"), ("topP", "top_p"), ("topK", "top_k"), ("seed", "seed")):
        if source in config:
            request[target] = config[source]
    if config.get("stopSequences"):
        request["stop"] = config["stopSequences"][:4]
    request.update(sampling or {})
    thinking = config.get("thinkingConfig") or {}
    if effort:
        chosen = effort
    elif thinking.get("thinkingBudget") == 0 or thinking.get("includeThoughts") is False:
        chosen = "none"
    else:
        chosen = EFFORTS.get(str(thinking.get("thinkingLevel", "")).upper(), "low")
    request["reasoning_effort"] = "none" if chosen == "off" else chosen
    return request


class Stream:
    """OpenAI stream chunks -> Gemini GenerateContentResponse chunks."""

    def __init__(self, model):
        self.model = model
        self.calls = {}
        self.usage = None
        self.finish = None

    def response(self, parts=None, finish=None):
        candidate = {"content": {"role": "model", "parts": parts or []}, "index": 0}
        if finish:
            candidate["finishReason"] = finish
        value = {"candidates": [candidate], "modelVersion": self.model}
        if finish and self.usage:
            prompt = self.usage.get("prompt_tokens", 0)
            output = self.usage.get("completion_tokens", 0)
            value["usageMetadata"] = {"promptTokenCount": prompt, "candidatesTokenCount": output,
                                      "totalTokenCount": prompt + output}
            reasoning = (self.usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
            if reasoning:
                value["usageMetadata"]["thoughtsTokenCount"] = reasoning
        return value

    def feed(self, chunk):
        """One OpenAI chunk -> list of Gemini responses to send now."""
        if chunk.get("usage"):
            self.usage = chunk["usage"]
        out = []
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or choice.get("message") or {}
            parts = []
            thought = delta.get("reasoning_content") or delta.get("reasoning")
            if thought:
                parts.append({"text": thought, "thought": True})
            if delta.get("content"):
                parts.append({"text": delta["content"]})
            for call in delta.get("tool_calls") or []:
                slot = self.calls.setdefault(call.get("index", len(self.calls)), {"id": None, "name": "", "arguments": ""})
                slot["id"] = call.get("id") or slot["id"]
                function = call.get("function") or {}
                slot["name"] += function.get("name") or ""
                slot["arguments"] += function.get("arguments") or ""
            if parts:
                out.append(self.response(parts))
            if choice.get("finish_reason"):
                self.finish = choice["finish_reason"]
        return out

    def close(self):
        parts = []
        for index in sorted(self.calls):
            call = self.calls[index]
            try:
                args = json.loads(call["arguments"] or "{}")
            except json.JSONDecodeError:
                args = {"_raw_arguments": call["arguments"]}
            parts.append({"functionCall": {"id": call["id"] or "call_" + secrets.token_hex(6),
                                           "name": call["name"], "args": args if isinstance(args, dict) else {"value": args}}})
        return self.response(parts, FINISH.get(self.finish or "stop", "STOP"))


def merge(responses):
    """Gemini stream chunks -> one GenerateContentResponse (for generateContent)."""
    parts, last = [], None
    for value in responses:
        last = value
        for part in value["candidates"][0]["content"]["parts"]:
            if parts and "text" in part and "text" in parts[-1] and part.get("thought") == parts[-1].get("thought"):
                parts[-1] = dict(parts[-1], text=parts[-1]["text"] + part["text"])
            else:
                parts.append(dict(part))
    result = dict(last)
    result["candidates"] = [dict(last["candidates"][0], content={"role": "model", "parts": parts})]
    return result


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "PiQwenGemini/1"

    def log_message(self, fmt, *args):
        if self.server.verbose:
            super().log_message(fmt, *args)

    def send_json(self, code, value, close=False):
        body = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def error(self, code, message):
        self.send_json(code, {"error": {"code": code, "message": message, "status": STATUS.get(code, "UNKNOWN")}})

    def model_info(self, name):
        server = self.server
        return {"name": "models/" + name, "baseModelId": name, "version": "1", "displayName": server.label,
                "inputTokenLimit": server.context, "outputTokenLimit": server.max_tokens,
                "supportedGenerationMethods": ["generateContent", "streamGenerateContent", "countTokens"],
                "thinking": True}

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        prefix = "/v1beta/models"
        if path in (prefix, prefix + "/"):
            self.send_json(200, {"models": [self.model_info(self.server.label_id)]})
        elif path.startswith(prefix + "/"):
            self.send_json(200, self.model_info(path[len(prefix) + 1:]))
        else:
            self.error(404, "Unknown endpoint")

    def do_POST(self):
        path, _, query = self.path.partition("?")
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        if ":" not in path or not path.startswith(("/v1beta/models/", "/v1/models/", "/v1alpha/models/")):
            self.error(404, "Unknown endpoint")
            return
        name, method = path.rsplit("/", 1)[-1].split(":", 1)
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            self.error(400, "Invalid JSON")
            return
        if method == "countTokens":
            request = body.get("generateContentRequest") or body
            self.send_json(200, {"totalTokens": len(json.dumps(request, ensure_ascii=False)) // 4})
            return
        if method not in ("generateContent", "streamGenerateContent"):
            self.error(404, f"Unsupported method {method}")
            return
        server = self.server
        request = to_openai(body, server.variant, server.effort, server.max_tokens, server.sampling, server.identity,
                            server.vision)
        if server.control:
            request["pi_qwen4"] = server.control
        upstream = Request(server.endpoint + "/v1/chat/completions", json.dumps(request).encode(),
                           {"Content-Type": "application/json", "Authorization": "Bearer " + server.token})
        try:
            response = HTTP.open(upstream, timeout=900)
        except HTTPError as error:
            detail = error.read(8192).decode(errors="replace")
            try:
                detail = json.loads(detail)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                pass
            self.error(error.code, f"pi-qwen4-server: {detail}")
            return
        except (URLError, OSError) as error:
            self.error(503, f"pi-qwen4-server is unreachable: {error}")
            return
        stream = Stream(name)
        streaming = method == "streamGenerateContent"
        collected = []
        with response:
            if streaming:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True

            def emit(value):
                if not streaming:
                    collected.append(value)
                    return
                self.wfile.write(b"data: " + json.dumps(value, ensure_ascii=False).encode() + b"\r\n\r\n")
                self.wfile.flush()

            for line in response:
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if chunk.get("error"):
                    message = chunk["error"].get("message", str(chunk["error"]))
                    if streaming:
                        emit({"error": {"code": 500, "message": message, "status": "INTERNAL"}})
                        return
                    self.error(500, message)
                    return
                for value in stream.feed(chunk):
                    emit(value)
            emit(stream.close())
        if not streaming:
            self.send_json(200, merge(collected))


class GeminiAdapter(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, endpoint, token, variant, context, max_tokens, control=None, sampling=None,
                 effort=None, label="Qwen4 35B A3B", port=0, verbose=False, vision=False):
        self.endpoint, self.token, self.variant = endpoint.rstrip("/"), token, variant
        self.context, self.max_tokens, self.control = context, max_tokens, control
        self.sampling, self.effort, self.label, self.verbose = sampling or {}, effort, label, verbose
        self.label_id = "qwen4"
        self.vision = vision
        self.identity = (f"The model answering in this session is {label}, served by pi-qwen4-server; "
                         "name it when asked which model you are.")
        super().__init__(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"

    def start(self):
        threading.Thread(target=self.serve_forever, name="qwen4-gemini", daemon=True).start()
        return self
