"""dsh —— 命令行聊天入口。

用法：
  python run.py                         交互式聊天
  python run.py --once "问题"            单轮提问（不进 REPL，适合演示/截图）
  python run.py --search "关键词"         只测搜索后端（老师在检查表里要看这个）
  python run.py --fetch https://...      只测抓取
  python run.py --selftest               自检：配置、工具、网络连通性
"""

from __future__ import annotations

import argparse
import json
import sys

from . import console as ui
from .agent import Agent
from .config import Config
from .llm import LLMError
from .tools import get_tool_specs
from .tools.web_fetch import fetch as fetch_page
from .tools.web_fetch import web_fetch as run_fetch
from .tools.web_search import pretty_json, search_json
from .tools.web_search import web_search as run_search

HELP_TEXT = """命令：
  /help                    显示帮助
  /tools                   列出可用工具
  /model <名称>             切换模型（如 deepseek-v4-pro / glm-5.3）
  /backend <名称>           切换搜索后端（serper / tavily / deepseek / duckduckgo / auto）
  /search <关键词>          直接跑一次搜索，看原始结果
  /fetch <url>             直接抓一个网页看正文
  /clear                   清空上下文，重新开始
  /exit                    退出（Ctrl+C / Ctrl+D 也行）"""


def _build_cfg(args) -> Config:
    cfg = Config.load()
    if args.model:
        cfg.model = args.model
    if args.backend:
        cfg.backend = args.backend
    if args.style:
        cfg.api_style = args.style
    return cfg


def _event_printer(kind: str, payload) -> None:
    if kind == "thinking":
        step = payload.get("step", 1)
        if step > 1:
            ui.info(f"（第 {step} 轮）")
    elif kind == "tool_call":
        name = payload.get("name", "")
        args = json.dumps(payload.get("arguments") or {}, ensure_ascii=False)
        ui.tool_call(name, args)
    elif kind == "tool_result":
        text = str(payload)
        lines = [ln for ln in text.splitlines() if ln.strip()]
        first = lines[0] if lines else "(空)"
        ui.tool_result(f"{first[:120]}" + (f"  … {len(lines)} 行" if len(lines) > 1 else ""))
    elif kind == "text":
        # 中间回合的旁白（模型在调工具前说的话）
        print(ui.dim(f"  {str(payload)[:300]}"))
    elif kind == "error":
        ui.error(str(payload))


def _print_answer(text: str, usage: dict) -> None:
    ui.assistant(text)
    if usage:
        bits = []
        if usage.get("prompt_tokens") or usage.get("input_tokens"):
            bits.append(f"in {usage.get('prompt_tokens') or usage.get('input_tokens')}")
        if usage.get("completion_tokens") or usage.get("output_tokens"):
            bits.append(f"out {usage.get('completion_tokens') or usage.get('output_tokens')}")
        if usage.get("total_tokens"):
            bits.append(f"total {usage['total_tokens']}")
        if bits:
            ui.info("tokens: " + " / ".join(bits))


# ------------------------------------------------------------------ 三种模式
def _mode_search(cfg: Config, query: str, backend: str) -> int:
    ui.heading(f'搜索: "{query}"')
    chain = cfg.backend_chain(backend or None)
    ui.info("后端顺序: " + " -> ".join(chain))
    text = run_search(query, count=cfg.search_count, backend=backend, _cfg=cfg)
    print()
    print(text)
    return 0 if "搜索失败" not in text else 1


def _mode_fetch(cfg: Config, url: str) -> int:
    ui.heading(f"抓取: {url}")
    text = run_fetch(url, max_chars=cfg.fetch_max_chars, _cfg=cfg)
    print()
    print(text)
    return 0 if "抓取失败" not in text and "参数错误" not in text else 1


def _mode_selftest(cfg: Config) -> int:
    ui.heading("自检")
    ok = True

    # 1. 配置
    print(f"  api_base : {cfg.api_base}")
    print(f"  model    : {cfg.model}")
    print(f"  api_key  : {cfg.masked_key()}")
    if cfg.api_key:
        print(ui.green("  [ok] 模型密钥已配置"))
    else:
        print(ui.red("  [!!] 未配置 DSH_API_KEY —— 聊天会失败，但 --search / --fetch 仍可用"))
        ok = False

    # 2. 工具
    print(f"  工具     : {', '.join(t['name'] for t in get_tool_specs())}")

    # 3. 搜索后端可用性
    for name in ("serper", "tavily", "deepseek"):
        state = ui.green("已配置") if cfg.keys.get(name) else ui.dim("未配置")
        print(f"  搜索后端 : {name:<10} {state}")
    print(f"  搜索后端 : duckduckgo {'（免密钥兜底）'}")

    # 4. 抓取连通性
    print("\n  测试 web_fetch ...")
    try:
        page = fetch_page("https://example.com", max_chars=200)
        good = page["status"] == "200" and "example" in (page["content"] + page["title"]).lower()
        print(ui.green("  [ok] web_fetch 可用") if good else ui.yellow("  [??] 抓到了但内容异常"))
        ok = ok and good
    except Exception as exc:  # noqa: BLE001
        print(ui.red(f"  [!!] web_fetch 失败: {exc}"))
        ok = False

    # 5. 搜索连通性
    print("  测试 web_search ...")
    try:
        result = run_search("DeepSeek", count=2, _cfg=cfg)
        if result.startswith("搜索失败"):
            print(ui.yellow("  [??] 搜索暂不可用（多半是没配 key 且 duckduckgo 被限流）"))
        else:
            print(ui.green("  [ok] web_search 可用"))
    except Exception as exc:  # noqa: BLE001
        print(ui.red(f"  [!!] web_search 失败: {exc}"))
        ok = False

    print()
    print(ui.green("自检通过，可以开始聊天了。") if ok else ui.yellow("自检有未通过项，见上面的提示。"))
    return 0 if ok else 1


def _mode_chat(cfg: Config, once: str | None) -> int:
    agent = Agent(cfg, on_event=_event_printer)

    if once:
        answer = agent.ask(once)
        _print_answer(answer, agent.last_usage)
        return 0

    ui.banner(cfg.model, cfg.api_base, cfg.backend)
    if not cfg.api_key:
        ui.warn("还没配置 DSH_API_KEY：可以在 .env 里填，或先用 /search 试搜索")
    while True:
        try:
            line = ui.user_prompt()
        except (EOFError, KeyboardInterrupt):
            print(ui.dim("\n再见。"))
            return 0
        if not line:
            continue
        if line in ("/exit", "/quit", ":q"):
            print(ui.dim("再见。"))
            return 0
        if line in ("/help", "/?"):
            print(HELP_TEXT)
            continue
        if line == "/clear":
            agent.reset()
            ui.info("上下文已清空")
            continue
        if line == "/tools":
            for spec in get_tool_specs():
                print(f"  {ui.bold(spec['name'])}: {spec['description'].splitlines()[0]}")
            continue
        if line.startswith("/model"):
            name = line[6:].strip()
            if name:
                cfg.model = name
                agent.reset()
                ui.info(f"已切换到 {name}")
            else:
                ui.info(f"当前模型 {cfg.model}")
            continue
        if line.startswith("/backend"):
            name = line[8:].strip()
            if name:
                cfg.backend = name.lower()
                ui.info(f"搜索后端已设为 {cfg.backend}")
            else:
                ui.info(f"当前搜索后端 {cfg.backend}（链路 {cfg.backend_chain()}）")
            continue
        if line.startswith("/search"):
            query = line[7:].strip()
            if query:
                print()
                print(run_search(query, count=cfg.search_count, _cfg=cfg))
            else:
                ui.warn("用法：/search 关键词")
            continue
        if line.startswith("/fetch"):
            url = line[6:].strip()
            if url:
                print()
                print(run_fetch(url, max_chars=cfg.fetch_max_chars, _cfg=cfg))
            else:
                ui.warn("用法：/fetch https://...")
            continue
        if line.startswith("/"):
            ui.warn("未知命令，输入 /help 查看")
            continue

        answer = agent.ask(line)
        _print_answer(answer, agent.last_usage)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dsh", description="极简命令行 Agent（web-search + web-fetch）")
    parser.add_argument("--model", help="覆盖模型名")
    parser.add_argument("--backend", help="覆盖搜索后端 (serper/tavily/deepseek/duckduckgo/auto)")
    parser.add_argument("--style", choices=["auto", "openai", "anthropic"], help="接口协议风格")
    parser.add_argument("--once", metavar="问题", help="单轮提问后退出")
    parser.add_argument("--search", metavar="关键词", help="只测搜索")
    parser.add_argument("--fetch", metavar="URL", help="只测抓取")
    parser.add_argument("--selftest", action="store_true", help="自检")
    parser.add_argument("--json", action="store_true", help="配合 --search 输出 JSON")
    args = parser.parse_args(argv)

    cfg = _build_cfg(args)

    if args.search:
        if args.json:
            try:
                print(pretty_json(search_json(args.search, cfg.search_count, args.backend or "", cfg)))
                return 0
            except Exception as exc:  # noqa: BLE001
                ui.error(str(exc))
                return 1
        return _mode_search(cfg, args.search, args.backend or "")
    if args.fetch:
        return _mode_fetch(cfg, args.fetch)
    if args.selftest:
        return _mode_selftest(cfg)
    return _mode_chat(cfg, args.once)


if __name__ == "__main__":
    sys.exit(main())
