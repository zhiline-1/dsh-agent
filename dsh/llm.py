"""模型调用层：同一套「中性消息格式」同时适配 OpenAI 风格与 Anthropic(claude-code) 风格接口。

老师的中转只保证 claude-code 兼容，所以这里两种协议都实现：
  DSH_API_STYLE=auto 时先按 OpenAI 试一次，接口不存在就自动切 Anthropic 并记住。

中性消息格式（agent.py 只认这个）：
  {"role": "user",      "content": "..."}
  {"role": "assistant", "content": "...", "tool_calls": [{"id","name","arguments": {...}}]}
  {"role": "tool",      "tool_call_id": "...", "name": "...", "content": "..."}
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from . import http
from .config import Config


class LLMError(RuntimeError):
    """调用模型失败（网络、鉴权、额度、协议不匹配等），消息面向人类可读。"""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    raw_arguments: str = ""


@dataclass
class ChatResult:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    usage: dict[str, Any] = field(default_factory=dict)


def _post_json(url: str, headers: dict[str, str], payload: dict[str, Any], timeout: int = 180) -> dict[str, Any]:
    """带重试的 POST，把 HTTP / 网络错误翻译成人类能看懂的 LLMError。"""
    for attempt in range(3):
        try:
            resp = http.request("POST", url, headers=headers, json_body=payload, timeout=timeout)
            try:
                return json.loads(resp.text() or "{}")
            except ValueError as exc:
                raise LLMError(f"接口返回的不是 JSON：{resp.text()[:300]}") from exc
        except http.NetworkError as exc:
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise LLMError(f"网络错误：{exc}（检查 DSH_API_BASE 是否可达）") from exc
        except http.HttpError as exc:
            body = (exc.body or "")[:500]
            if exc.status in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            hint = ""
            if exc.status in (401, 403):
                hint = "（API Key 无效或无权限，检查 .env 里的 DSH_API_KEY）"
            elif exc.status == 402:
                hint = "（账户余额不足）"
            elif exc.status == 404:
                hint = "（接口路径不存在：base url 或协议风格不对）"
            raise LLMError(f"HTTP {exc.status}{hint}: {body}") from exc
    raise LLMError("请求失败（重试后仍未成功）")


class LLMClient:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.style = cfg.api_style if cfg.api_style in ("openai", "anthropic") else "auto"
        self._resolved = self.style != "auto"
        # 模型兜底链：中转按分组开渠道，某个模型可能临时没有渠道
        self.candidates = [cfg.model] + [m for m in cfg.model_fallback if m and m != cfg.model]
        self.idx = 0
        self.notice: Callable[[str], None] | None = None

    @property
    def model(self) -> str:
        return self.candidates[self.idx] if self.candidates else self.cfg.model

    # ---------------- 对外入口 ----------------
    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> ChatResult:
        if not self.cfg.api_key:
            raise LLMError("没有配置 DSH_API_KEY，请先复制 .env.example 为 .env 并填写令牌")

        while True:
            try:
                return self._chat_with_style(messages, tools)
            except LLMError as exc:
                # 只有"这个模型没有渠道"才换模型，鉴权/余额问题换了也没用
                if _is_model_unavailable(exc) and self.idx + 1 < len(self.candidates):
                    self.idx += 1
                    if self.notice:
                        self.notice(f"模型不可用，自动切换到 {self.model}")
                    continue
                raise

    def _chat_with_style(self, messages, tools) -> ChatResult:
        if self._resolved:
            return self._call(self.style, messages, tools)

        # auto：先 OpenAI 再 Anthropic，记住成功的那个
        first_error: LLMError | None = None
        for style in ("openai", "anthropic"):
            try:
                result = self._call(style, messages, tools)
                self.style = style
                self._resolved = True
                return result
            except LLMError as exc:
                first_error = first_error or exc
                # 鉴权/额度问题换协议也没用，直接抛
                if "HTTP 401" in str(exc) or "HTTP 403" in str(exc) or "HTTP 402" in str(exc):
                    raise
        raise first_error or LLMError("两种协议都调用失败")

    def _call(self, style: str, messages, tools) -> ChatResult:
        if style == "anthropic":
            return self._call_anthropic(messages, tools)
        return self._call_openai(messages, tools)

    # ---------------- OpenAI: /v1/chat/completions ----------------
    def _call_openai(self, messages, tools) -> ChatResult:
        url = f"{self.cfg.api_base}/v1/chat/completions"
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": _to_openai_messages(messages),
            "max_tokens": self.cfg.max_tokens,
            "temperature": self.cfg.temperature,
            "stream": False,
        }
        if tools:
            payload["tools"] = [{"type": "function", "function": t} for t in tools]
            payload["tool_choice"] = "auto"

        headers = {
            "Authorization": f"Bearer {self.cfg.api_key}",
            "Content-Type": "application/json",
        }
        data = _post_json(url, headers, payload)
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"返回结构异常: {json.dumps(data, ensure_ascii=False)[:400]}")
        msg = choices[0].get("message") or {}
        calls: list[ToolCall] = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            calls.append(
                ToolCall(
                    id=tc.get("id") or f"call_{i}",
                    name=fn.get("name") or "",
                    arguments=_parse_args(fn.get("arguments")),
                    raw_arguments=fn.get("arguments") or "",
                )
            )
        return ChatResult(
            text=(msg.get("content") or "").strip(),
            tool_calls=calls,
            finish_reason=choices[0].get("finish_reason") or "",
            usage=data.get("usage") or {},
        )

    # ---------------- Anthropic: /v1/messages ----------------
    def _call_anthropic(self, messages, tools) -> ChatResult:
        url = f"{self.cfg.api_base}/v1/messages"
        system_text, converted = _to_anthropic_messages(messages)
        payload: dict[str, Any] = {
            "model": self.model,
            "system": system_text,
            "messages": converted,
            "max_tokens": self.cfg.max_tokens,
            "temperature": self.cfg.temperature,
        }
        if tools:
            payload["tools"] = [
                {"name": t["name"], "description": t.get("description", ""), "input_schema": t["parameters"]}
                for t in tools
            ]

        headers = {
            "x-api-key": self.cfg.api_key,
            "Authorization": f"Bearer {self.cfg.api_key}",
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        data = _post_json(url, headers, payload)
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(block.get("text") or "")
            elif block.get("type") == "tool_use":
                calls.append(
                    ToolCall(
                        id=block.get("id") or "",
                        name=block.get("name") or "",
                        arguments=block.get("input") or {},
                        raw_arguments=json.dumps(block.get("input") or {}, ensure_ascii=False),
                    )
                )
        return ChatResult(
            text="".join(text_parts).strip(),
            tool_calls=calls,
            finish_reason=data.get("stop_reason") or "",
            usage=data.get("usage") or {},
        )


# ---------------------------------------------------------------- 格式转换
_MISSING_MODEL_HINTS = (
    "model_not_found",
    "no available channel",
    "no channel",
    "model not found",
    "does not exist",
    "无可用渠道",
    "模型不存在",
)


def _is_model_unavailable(exc: Exception) -> bool:
    """区分"这个模型没渠道"和其他错误（鉴权、余额、网络）。"""
    text = str(exc).lower()
    return any(hint in text for hint in _MISSING_MODEL_HINTS)


def _parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {"value": value}
    except (ValueError, TypeError):
        return {}


def _to_openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        role = m["role"]
        if role == "tool":
            out.append(
                {"role": "tool", "tool_call_id": m.get("tool_call_id", ""), "content": m.get("content", "")}
            )
        elif role == "assistant":
            item: dict[str, Any] = {"role": "assistant", "content": m.get("content") or ""}
            calls = m.get("tool_calls") or []
            if calls:
                item["tool_calls"] = [
                    {
                        "id": c["id"],
                        "type": "function",
                        "function": {
                            "name": c["name"],
                            "arguments": c.get("raw_arguments")
                            or json.dumps(c.get("arguments") or {}, ensure_ascii=False),
                        },
                    }
                    for c in calls
                ]
            out.append(item)
        else:
            out.append({"role": role, "content": m.get("content", "")})
    return out


def _to_anthropic_messages(messages: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """把中性消息转成 Anthropic 的 user/assistant 交替结构（工具结果挂在 user 消息里）。"""
    system_parts: list[str] = []
    out: list[dict[str, Any]] = []
    pending_tool_results: list[dict[str, Any]] = []

    def flush_tools() -> None:
        nonlocal pending_tool_results
        if pending_tool_results:
            out.append({"role": "user", "content": pending_tool_results})
            pending_tool_results = []

    for m in messages:
        role = m["role"]
        if role == "system":
            system_parts.append(m.get("content", ""))
            continue

        if role == "tool":
            pending_tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": m.get("tool_call_id", ""),
                    "content": m.get("content", ""),
                }
            )
            continue

        flush_tools()

        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            if m.get("content"):
                blocks.append({"type": "text", "text": m["content"]})
            for c in m.get("tool_calls") or []:
                blocks.append(
                    {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c.get("arguments") or {}}
                )
            if not blocks:
                blocks = [{"type": "text", "text": "(空)"}]
            out.append({"role": "assistant", "content": blocks})
        else:  # user
            out.append({"role": "user", "content": [{"type": "text", "text": m.get("content", "")}]})

    flush_tools()
    return "\n\n".join(system_parts), out
