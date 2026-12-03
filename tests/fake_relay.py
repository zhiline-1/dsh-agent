"""测试用的假 API 中转：模拟 OpenAI 与 Anthropic 两种协议，验证 Agent 的工具循环。

不联网、不需要真实密钥：起一个本地 HTTP 服务，第一次请求返回 tool_call，
第二次请求（带了 tool 结果）返回最终回答。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE: dict[str, int] = {}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # 安静模式
        pass

    def _send(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        payload = json.loads(raw or "{}")
        has_tool_result = self._has_tool_result(payload)

        if self.path.endswith("/v1/chat/completions"):
            if not has_tool_result:
                self._send(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": "我先查一下。",
                                    "tool_calls": [
                                        {
                                            "id": "call_1",
                                            "type": "function",
                                            "function": {
                                                "name": "web_search",
                                                "arguments": json.dumps({"query": "dsh 是什么"}, ensure_ascii=False),
                                            },
                                        }
                                    ],
                                },
                                "finish_reason": "tool_calls",
                            }
                        ],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
                    },
                )
                return
            self._send(
                200,
                {
                    "choices": [
                        {"message": {"role": "assistant", "content": "答案：已经查到资料了。"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
                },
            )
            return

        if self.path.endswith("/v1/messages"):
            if not has_tool_result:
                self._send(
                    200,
                    {
                        "content": [
                            {"type": "text", "text": "我先查一下。"},
                            {
                                "type": "tool_use",
                                "id": "tu_1",
                                "name": "web_search",
                                "input": {"query": "dsh 是什么"},
                            },
                        ],
                        "stop_reason": "tool_use",
                        "usage": {"input_tokens": 10, "output_tokens": 5},
                    },
                )
                return
            self._send(
                200,
                {
                    "content": [{"type": "text", "text": "答案：已经查到资料了。"}],
                    "stop_reason": "end_turn",
                    "usage": {"input_tokens": 20, "output_tokens": 8},
                },
            )
            return

        self._send(404, {"error": {"message": "not found"}})

    @staticmethod
    def _has_tool_result(payload: dict) -> bool:
        for msg in payload.get("messages") or []:
            if msg.get("role") == "tool":
                return True
            content = msg.get("content")
            if isinstance(content, list) and any(b.get("type") == "tool_result" for b in content):
                return True
        return False


def start() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"
