"""Tiny mock llama.cpp OpenAI-compatible router for e2e testing.

Serves:
  GET  /v1/models          (mock-model, Main, Gemma4)
  POST /v1/chat/completions (SSE streaming with reasoning_content chunks)

Responses depend on which specialist system prompt is in the request:
  Stage 1 (SPECIALIST)  -> diagnosis + revised prompt
  Stage 2 (AUDITOR)     -> sentinel-delimited prompt + change log
  Stage 3 (EVALUATOR)   -> short report
  anything else         -> generator output (OLD/NEW runs)

Usage:  python scripts/mock_router.py [port]   (default 9932)
"""

from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9932

MODELS = ["mock-model", "Main", "Gemma4"]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def _send_json(self, obj: dict, code: int = 200) -> None:
        data = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path.startswith("/v1/models"):
            self._send_json({"data": [{"id": m} for m in MODELS]})
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send_json({"error": "bad json"}, 400)
            return
        if not self.path.startswith("/v1/chat/completions"):
            self._send_json({"error": "not found"}, 404)
            return

        sys_text = "\n".join(
            m.get("content", "") for m in body.get("messages", [])
            if m.get("role") == "system"
        )
        reasoning, chunks = self._pick(sys_text)
        include_usage = bool(body.get("stream_options", {}).get("include_usage"))
        # Token-exhaustion simulation (1.5.0): with a tiny max_tokens the
        # answer is cut off after the first content chunk and the stream ends
        # with finish_reason "length" — exactly like a real server at the
        # output limit. Used by the e2e truncation tests.
        truncated = False
        try:
            truncated = int(body.get("max_tokens") or 0) <= 4
        except (TypeError, ValueError):
            truncated = False
        content_chunks = chunks[:1] if truncated else chunks

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for piece in reasoning:
            payload = {"choices": [{"delta": {"reasoning_content": piece}}]}
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()
        for piece in content_chunks:
            payload = {"choices": [{"delta": {"content": piece}}]}
            self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.flush()
        finish = "length" if truncated else "stop"
        finish_payload = {"choices": [{"delta": {}, "finish_reason": finish}]}
        self.wfile.write(f"data: {json.dumps(finish_payload)}\n\n".encode())
        if include_usage:
            total_chars = sum(len(p) for p in reasoning) + sum(len(p) for p in content_chunks)
            est_tokens = max(1, total_chars // 3)
            usage_payload = {
                "choices": [],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": est_tokens,
                    "total_tokens": 100 + est_tokens,
                },
            }
            self.wfile.write(f"data: {json.dumps(usage_payload)}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    @staticmethod
    def _pick(sys_text: str) -> tuple[list, list]:
        if "SENIOR PROMPT ENGINEERING AUDITOR" in sys_text:
            return (
                ["Checking the candidate and the sentinels...\n"],
                [
                    "The candidate is consistent.\n",
                    "# NEW SYSTEM PROMPT\n",
                    "You are a test planner V2.\n",
                    "Produce a clear two-step plan.\n",
                    "# CHANGE LOG\n",
                    "1. Clarified the output shape (intended: fewer refusals).\n",
                ],
            )
        if "SENIOR PROMPT PERFORMANCE EVALUATOR" in sys_text:
            return (
                [],
                [
                    "# 1. ОБЩАЯ ВЕРДИКТ\n\n",
                    "Незначительно лучше.\n\n",
                    "**NEXT ITERATION PRIORITIES:**\n",
                    "1. Nothing urgent.\n",
                ],
            )
        if "EXPERT PROMPT ENGINEERING SPECIALIST" in sys_text:
            return (
                ["Scanning the prompt...\n", "Found a vague instruction.\n"],
                [
                    "## Diagnosis\n\n",
                    "The prompt lacks a clear output shape.\n\n",
                    "## Revised prompt\n\n",
                    "You are a test planner V2.\n",
                    "Produce a clear two-step plan.\n",
                ],
            )
        # generator runs (OLD / NEW)
        return (
            ["Thinking about the plan...\n", "Step one, then step two.\n"],
            [
                "Plan:\n",
                "1. Analyze the request.\n",
                "2. Produce the answer.\n",
            ],
        )


if __name__ == "__main__":
    print(f"mock router on 127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
