"""离线测试：python -m unittest discover -s tests -v

覆盖三块最容易出错的地方：
  1. 两种协议（OpenAI / Anthropic）下的工具调用循环
  2. 协议格式转换
  3. HTML 正文提取
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dsh import agent as agent_mod  # noqa: E402
from dsh.agent import Agent  # noqa: E402
from dsh.config import Config  # noqa: E402
from dsh.llm import _to_anthropic_messages  # noqa: E402
from dsh.tools.web_fetch import _TextExtractor  # noqa: E402
from tests import fake_relay  # noqa: E402


class AgentLoopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server, cls.base = fake_relay.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()

    def setUp(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        # 用假的搜索工具，避免测试依赖外网
        self._real_execute = agent_mod.execute
        agent_mod.execute = lambda name, args, cfg: self.calls.append((name, args)) or "模拟搜索结果：dsh 是一个极简 Agent"

    def tearDown(self) -> None:
        agent_mod.execute = self._real_execute

    def _cfg(self, style: str) -> Config:
        cfg = Config.load()
        cfg.api_base = self.base
        cfg.api_key = "sk-test"
        cfg.api_style = style
        cfg.model = "test-model"
        return cfg

    def _run(self, style: str) -> str:
        agent = Agent(self._cfg(style))
        answer = agent.ask("dsh 是什么？")
        # 断言工具被调用且参数正确
        self.assertTrue(self.calls, "工具没有被调用")
        self.assertEqual(self.calls[0][0], "web_search")
        self.assertEqual(self.calls[0][1].get("query"), "dsh 是什么")
        # 断言历史结构：user -> assistant(tool_calls) -> tool -> assistant
        roles = [m["role"] for m in agent.messages]
        self.assertEqual(roles[0], "system")
        self.assertIn("tool", roles)
        return answer

    def test_openai_style(self) -> None:
        self.assertIn("已经查到资料", self._run("openai"))

    def test_anthropic_style(self) -> None:
        self.assertIn("已经查到资料", self._run("anthropic"))

    def test_auto_style_falls_back(self) -> None:
        # auto 会先试 OpenAI，本地假服务两种都支持，应当成功
        self.assertIn("已经查到资料", self._run("auto"))


class ConvertTest(unittest.TestCase):
    def test_anthropic_message_shape(self) -> None:
        messages = [
            {"role": "system", "content": "你是助手"},
            {"role": "user", "content": "你好"},
            {
                "role": "assistant",
                "content": "我查一下",
                "tool_calls": [{"id": "t1", "name": "web_search", "arguments": {"query": "x"}}],
            },
            {"role": "tool", "tool_call_id": "t1", "name": "web_search", "content": "结果"},
            {"role": "assistant", "content": "回答"},
        ]
        system, converted = _to_anthropic_messages(messages)
        self.assertEqual(system, "你是助手")
        self.assertEqual([m["role"] for m in converted], ["user", "assistant", "user", "assistant"])
        # assistant 里的 tool_use
        self.assertEqual(converted[1]["content"][1]["type"], "tool_use")
        self.assertEqual(converted[1]["content"][1]["input"], {"query": "x"})
        # 工具结果挂在 user 消息里
        self.assertEqual(converted[2]["content"][0]["type"], "tool_result")
        self.assertEqual(converted[2]["content"][0]["tool_use_id"], "t1")


class ExtractTest(unittest.TestCase):
    def test_strip_noise_and_keep_headings(self) -> None:
        html = """
        <html><head><title>标题 A</title><style>.x{color:red}</style></head>
        <body>
          <script>var a=1;</script>
          <h1>第一章</h1>
          <p>正文段落一。</p>
          <div><p>正文段落&nbsp;二。</p></div>
        </body></html>
        """
        parser = _TextExtractor()
        parser.feed(html)
        parser.close()
        text = parser.text()
        self.assertEqual(parser.title, "标题 A")
        self.assertIn("# 第一章", text)
        self.assertIn("正文段落一", text)
        self.assertIn("正文段落 二", text)
        self.assertNotIn("var a=1", text)
        self.assertNotIn("color:red", text)


if __name__ == "__main__":
    unittest.main()
