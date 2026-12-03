"""Agent 核心：一个「模型 ⇄ 工具」的循环。

流程：
  用户输入 → 模型判断 → (需要资料?) 调 web_search / web_fetch → 结果回灌模型
            → 模型继续判断 …… 直到给出最终回答（或达到最大步数）
"""

from __future__ import annotations

import json
from typing import Any, Callable

from .config import Config
from .llm import ChatResult, LLMClient, LLMError
from .tools import execute, get_tool_specs, tool_names

SYSTEM_PROMPT = """你是 dsh，一个运行在终端里的极简 Agent。你能调用工具上网查资料，然后给出有依据的回答。

工作方式：
- 涉及最新信息、具体数据、官方文档、你不确定的事实时，先调用 web_search；摘要不够就挑最相关的链接用 web_fetch 读正文。
- **搜索摘要只有几十个字，不足以判断。只要结果里有相关链接，就立刻用 web_fetch 打开最相关的 1 个读正文，再作答。**
- 通常 1 次搜索 + 1 次读取就够。只有第一次搜索的结果**完全不相关**时才换关键词，最多再搜 1 次。只搜不读等于没查。
- 同一个 URL 抓取失败一次就不要再试同一篇，换来源；连续两次失败就换思路。
- **抓取工具内置镜像：huggingface.co 会自动换 hf-mirror.com、raw.githubusercontent.com 会自动换 ghproxy.net，直接用原始 URL，不用自己改写。**
- **PDF 也能直接读：给它 .pdf 链接（含 arxiv.org/pdf/…）会自动抽正文，论文里的评测数字常在这里。**
- 工具报错时如实说明，并尝试换一个后端或换一个思路。
- **用户要图片、照片、壁纸、海报、造型参考图、素材图时，用 web_search 并把 kind 设为 "image"，它返回图片直链（可直接打开）。不要拿网页搜索结果凑答案。**

回答要求：
- 用简体中文，直接给结论，别写"好的我来帮你查"这类废话。
- **失败时不要写编号复盘（"1. 搜索质量差 2. 页面打不开 3. 我的策略有问题"这种）。用一句话说卡在哪，然后给出手上已有的有用信息，或问一句要不要换方向。**
- 用了网页资料就在末尾列「参考」并附上真实 URL，只列你真正读过的。
- **只写你从工具结果里真正看到的内容。没读到正文就不要描述网页里"有什么"，更不要推测"网上流传的大概是……"。**
- 确实检索不到，就直说"我搜了 N 个关键词、读了 M 个页面，没有找到"，并说明这是检索不到还是不存在。
- 不确定就说不确定，绝不编造链接或数据。
- 默认控制在 400 字以内，用户要求详细时再展开。
"""

MAX_TOOL_OUTPUT = 12000  # 单个工具结果回灌给模型的最大字符数


def _truncate(text: str, limit: int = MAX_TOOL_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...（工具输出过长，已截断，原长 {len(text)} 字符）"


class Agent:
    def __init__(self, cfg: Config, on_event: Callable[[str, Any], None] | None = None):
        self.cfg = cfg
        self.llm = LLMClient(cfg)
        self.tools = get_tool_specs()
        self.on_event = on_event or (lambda kind, payload: None)
        self.llm.notice = lambda msg: self.on_event("notice", msg)
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        self.last_usage: dict[str, Any] = {}

    # ---------------- 会话管理 ----------------
    def reset(self) -> None:
        self.messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        self.last_usage = {}

    def _size(self) -> int:
        total = 0
        for m in self.messages:
            total += len(str(m.get("content") or ""))
            for c in m.get("tool_calls") or []:
                total += len(json.dumps(c.get("arguments") or {}, ensure_ascii=False))
        return total

    def _trim(self) -> None:
        """超出历史预算时，从最早的一轮开始丢，保证结构仍然合法（user 开头）。"""
        budget = max(2000, self.cfg.history_budget)
        while len(self.messages) > 3 and self._size() > budget:
            del self.messages[1]
            while len(self.messages) > 1 and self.messages[1]["role"] in ("tool", "assistant"):
                del self.messages[1]
        # 兜底：确保第一条业务消息是 user（Anthropic 协议要求）
        while len(self.messages) > 1 and self.messages[1]["role"] != "user":
            del self.messages[1]
            while len(self.messages) > 1 and self.messages[1]["role"] in ("tool", "assistant"):
                del self.messages[1]

    # ---------------- 主循环 ----------------
    def ask(self, user_input: str) -> str:
        user_input = (user_input or "").strip()
        if not user_input:
            return ""
        self.messages.append({"role": "user", "content": user_input})
        self._trim()

        seen_calls: set[str] = set()
        searches = 0
        fetches = 0
        for step in range(1, max(1, self.cfg.max_steps) + 1):
            self.on_event("thinking", {"step": step})
            try:
                result: ChatResult = self.llm.chat(self.messages, self.tools)
            except LLMError as exc:
                self.on_event("error", str(exc))
                # 本轮失败，把用户输入留在历史里没有意义，回滚
                self.messages.pop()
                return f"模型调用失败：{exc}"

            self.last_usage = result.usage or {}
            if result.tool_calls:
                self.messages.append(
                    {
                        "role": "assistant",
                        "content": result.text,
                        "tool_calls": [
                            {
                                "id": c.id,
                                "name": c.name,
                                "arguments": c.arguments,
                                "raw_arguments": c.raw_arguments,
                            }
                            for c in result.tool_calls
                        ],
                    }
                )
                if result.text:
                    self.on_event("text", result.text)

                for call in result.tool_calls:
                    self.on_event("tool_call", {"name": call.name, "arguments": call.arguments})
                    if call.name == "web_search":
                        searches += 1
                    elif call.name == "web_fetch":
                        fetches += 1
                    signature = f"{call.name}:{json.dumps(call.arguments or {}, ensure_ascii=False, sort_keys=True)}"
                    if signature in seen_calls:
                        # 同一调用重复执行只会白烧一步，直接点破，逼模型换策略
                        output = (
                            f"重复调用被跳过：{call.name} 用完全相同的参数刚刚已经执行过，结果不变。"
                            "请换关键词、换来源，或者直接基于已有信息作答。"
                        )
                    else:
                        seen_calls.add(signature)
                        output = execute(call.name, call.arguments, self.cfg)
                    self.on_event("tool_result", output)
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "name": call.name,
                            "content": _truncate(output),
                        }
                    )

                # 硬性纠偏：只搜不读是最常见的跑偏方式，摘要不足以支撑结论
                if searches >= 2 and fetches == 0:
                    self.messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"（系统提示：你已经连续搜索 {searches} 次，但一次网页正文都没读。"
                                "搜索摘要只有几十个字，据此下结论等于瞎猜。"
                                "现在请调用 web_fetch 打开上面结果里最相关的 1-2 个链接读正文；"
                                "如果正文也证明不了，就如实说「没搜到」，不要推测。）"
                            ),
                        }
                    )
                    searches = 0
                continue

            answer = result.text or "（模型没有返回内容）"
            self.messages.append({"role": "assistant", "content": answer})
            return answer

        tip = f"已达到最大工具调用步数（{self.cfg.max_steps} 步），先在这里停下。可以把问题拆小一点再问。"
        # 步数用完时不要空手而回：让模型用已经拿到的资料收个尾
        self.messages.append(
            {
                "role": "user",
                "content": (
                    "（系统提示：工具调用次数已达上限，请不要再调用任何工具。"
                    "基于上面已经获得的信息直接回答；查不到的部分明确说“没查到”，不要编造。）"
                ),
            }
        )
        try:
            final = self.llm.chat(self.messages, None)
            answer = final.text.strip() or tip
            self.last_usage = final.usage or self.last_usage
        except LLMError as exc:
            answer = f"{tip}\n收尾时模型调用失败：{exc}"
        self.messages.append({"role": "assistant", "content": answer})
        self.on_event("text", answer)
        return answer

    # ---------------- 便捷入口 ----------------
    def ask_once(self, question: str) -> str:
        """单轮问答（不保留历史），适合脚本/演示。"""
        self.reset()
        return self.ask(question)

    def tool_names(self) -> list[str]:
        return tool_names()
