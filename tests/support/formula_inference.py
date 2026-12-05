"""Repeatable Chat Completions responses on an isolated loopback port."""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

from finance_quant.application.formula_drafts import FormulaDraftInference

RETURN_IDEA = "今天的复权收盘价除以两个交易日前的复权收盘价再减一，结果越高越优先。"
MEAN_IDEA = "最近三个交易日的收盘均价越低越优先。"
RETURN_FORMULA = "adjusted_close / lag(adjusted_close, 2) - 1"
MEAN_FORMULA = "-(rolling_mean(close, 3))"


@dataclass
class ModelReply:
    content: str | None = None
    finish_reason: str = "stop"
    refusal: str | None = None
    gate: Event | None = None
    arrived: Event | None = None
    status: int = 200
    reasoning: str | None = None

    @classmethod
    def draft(cls, raw_formula, direction="higher", **options):
        return cls(json.dumps({"kind": "draft", "expression": raw_formula, "direction": direction}), **options)

    @classmethod
    def clarify(cls, question):
        return cls(json.dumps({"kind": "clarification", "question": question}))


@contextmanager
def inference_server(replies, *, connect_timeout=5.0):
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            received.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
            reply = replies[body["messages"][-1]["content"]]
            if reply.arrived is not None:
                reply.arrived.set()
            if reply.gate is not None:
                reply.gate.wait(timeout=10)
            payload = json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": reply.content,
                                "refusal": reply.refusal,
                                **({"reasoning_content": reply.reasoning} if reply.reasoning is not None else {}),
                            },
                            "finish_reason": reply.finish_reason,
                        }
                    ],
                }
            ).encode()
            try:
                self.send_response(reply.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def log_message(self, _format, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield (
                FormulaDraftInference(
                    f"http://127.0.0.1:{server.server_port}/draft", "test-model", "fixture", connect_timeout
                ),
                received,
            )
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()
