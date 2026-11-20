"""
Scripted stand-ins for the Anthropic Messages API and the OpenAI Responses API,
so the end-to-end tests drive the real Claude Code and Codex CLIs inside a
session container without an account and without spending a token.

Copied into the workspace and run inside the container:

    python3 mock_models.py anthropic|openai PORT

Each request's body is appended to MOCK_LOG. The first turn answers with one
shell tool call running MOCK_CMD, the next with a final text: enough for the
agent to write its transcript, run its hooks and run the tool.
"""

import json
import os
import sys
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CMD = os.environ.get("MOCK_CMD", "echo hello-from-tool")
LOG = os.environ.get("MOCK_LOG", "/tmp/mock-requests.jsonl")  # the mock model's log, test machines only  # nosec B108
DONE = "Done: the command ran."


def sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    flavour = "anthropic"

    def log_message(self, *args):
        pass

    def _send(self, body: bytes, content_type: str) -> None:
        self.send_response(200)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(json.dumps({"object": "list", "data": [], "models": []}).encode(), "application/json")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or b"{}")
        with open(LOG, "a") as f:
            f.write(json.dumps({"path": self.path, "body": body}) + "\n")
        if self.flavour == "openai":
            self._openai(body)
        else:
            self._anthropic(body)

    def _anthropic(self, body: dict) -> None:
        if "count_tokens" in self.path:
            self._send(json.dumps({"input_tokens": 10}).encode(), "application/json")
            return
        messages = body.get("messages") or []
        content = messages[-1].get("content") if messages else None
        answered = isinstance(content, list) and any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
        tools = [t.get("name") for t in body.get("tools") or []]
        if "Bash" in tools and not answered:
            block = {"type": "tool_use", "id": "toolu_" + uuid.uuid4().hex[:20], "name": "Bash", "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps({"command": CMD, "description": "run"})}
            stop = "tool_use"
        else:
            block, delta, stop = {"type": "text", "text": ""}, {"type": "text_delta", "text": DONE}, "end_turn"
        message = {"id": "msg_" + uuid.uuid4().hex, "type": "message", "role": "assistant",
                   "model": body.get("model", "m"), "content": [], "stop_reason": None, "stop_sequence": None,
                   "usage": {"input_tokens": 10, "output_tokens": 1}}
        if not body.get("stream"):
            final = dict(block, **({"input": json.loads(delta["partial_json"])} if stop == "tool_use"
                                   else {"text": delta["text"]}))
            self._send(json.dumps(dict(message, content=[final], stop_reason=stop)).encode(), "application/json")
            return
        self._send(b"".join([
            sse("message_start", {"type": "message_start", "message": message}),
            sse("content_block_start", {"type": "content_block_start", "index": 0, "content_block": block}),
            sse("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": delta}),
            sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
            sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                                  "usage": {"output_tokens": 5}}),
            sse("message_stop", {"type": "message_stop"}),
        ]), "text/event-stream")

    def _openai(self, body: dict) -> None:
        items = body.get("input") or []
        answered = any(isinstance(i, dict) and str(i.get("type", "")).endswith("_output") for i in items)
        tools = [t.get("name") or t.get("type") for t in body.get("tools") or []]
        shell = next((t for t in ("exec_command", "shell_command", "shell") if t in tools), None)
        if shell and not answered:
            args = {"cmd": CMD} if shell == "exec_command" else (
                {"command": CMD} if shell == "shell_command" else {"command": ["bash", "-lc", CMD]})
            item = {"type": "function_call", "id": "fc_" + uuid.uuid4().hex, "call_id": "call_" + uuid.uuid4().hex[:12],
                    "name": shell, "arguments": json.dumps(args), "status": "completed"}
        else:
            item = {"type": "message", "id": "msg_" + uuid.uuid4().hex, "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": DONE, "annotations": []}]}
        response = {"id": "resp_" + uuid.uuid4().hex, "object": "response", "status": "in_progress", "output": []}
        usage = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15,
                 "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}
        self._send(b"".join([
            sse("response.created", {"type": "response.created", "response": response}),
            sse("response.output_item.added", {"type": "response.output_item.added", "output_index": 0, "item": item}),
            sse("response.output_item.done", {"type": "response.output_item.done", "output_index": 0, "item": item}),
            sse("response.completed", {"type": "response.completed",
                                       "response": dict(response, status="completed", output=[item], usage=usage)}),
        ]), "text/event-stream")


if __name__ == "__main__":
    Handler.flavour = sys.argv[1]
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[2])), Handler).serve_forever()
