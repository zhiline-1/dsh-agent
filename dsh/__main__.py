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
import time
import webbrowser

from . import console as ui
from . import http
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
  /img <关键词>             图片搜索，返回图片直链
  /fetch <url>             直接抓一个网页看正文
  /links                   列出上一条回答里的链接（编号）
  /open <序号|url>         用默认浏览器打开链接，如 /open 1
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
        _STATS["tools"] += 1
        ui.tool_call(name, args, index=_STATS["tools"])
    elif kind == "tool_result":
        text = str(payload)
        lines = [ln for ln in text.splitlines() if ln.strip()]
        first = lines[0] if lines else "(空)"
        failed = first.startswith(("错误", "抓取失败", "搜索失败", "参数错误"))
        ui.tool_result(f"{first[:110]}" + (f"  … {len(lines)} 行" if len(lines) > 1 else ""), ok=not failed)
    elif kind == "text":
        # 中间回合的旁白（模型在调工具前说的话）
        print(ui.dim(f"    {str(payload)[:300]}"))
    elif kind == "error":
        ui.error(str(payload))
    elif kind == "notice":
        ui.warn(str(payload))


def _ask(agent: Agent, question: str) -> None:
    """跑一轮问答，并输出卡片 + 底部统计。"""
    _STATS["tools"] = 0
    t0 = time.time()
    answer = agent.ask(question)
    ui.assistant(answer)
    ui.footer(elapsed=time.time() - t0, tools=_STATS["tools"], usage=agent.last_usage)
    _LAST_LINKS[:] = ui.extract_urls(answer)


_STATS = {"tools": 0}
_LAST_LINKS: list[str] = []   # 上一条回答里出现过的链接，供 /links、/open 使用


def _print_answer(text: str, usage: dict) -> None:
    ui.assistant(text)
    ui.footer(usage=usage)


# ------------------------------------------------------------------ 三种模式
def _mode_search(cfg: Config, query: str, backend: str, kind: str = "web") -> int:
    label = "图片搜索" if kind == "image" else "搜索"
    ui.heading(f'{label}: "{query}"')
    if kind == "image":
        ui.info("图片后端: serper（若配了 key） -> so（360 图片，免密钥）")
    else:
        ui.info("后端顺序: " + " -> ".join(cfg.backend_chain(backend or None)))
    text = run_search(query, count=cfg.search_count, backend=backend, kind=kind, _cfg=cfg)
    print()
    print(ui.linkify(text))
    return 0 if "失败" not in text else 1


def _mode_models(cfg: Config) -> int:
    """探测：服务器声明了哪些模型 + 逐个真实试一次。中转改配置后用它复查。"""
    ui.heading("探测可用模型")
    print(f"  endpoint : {cfg.api_base}")
    print(f"  key      : {cfg.masked_key()}")

    try:
        resp = http.request(
            "GET", f"{cfg.api_base}/v1/models",
            headers={"Authorization": f"Bearer {cfg.api_key}"}, timeout=20,
        )
        data = json.loads(resp.text() or "{}")
        ids = [m.get("id") for m in (data.get("data") or []) if m.get("id")]
        print(f"  /v1/models: {len(ids)} 个 -> {ids if ids else '(空，说明该分组没挂任何模型)'}")
    except Exception as exc:  # noqa: BLE001
        print(ui.warn(f"  /v1/models 不可用: {exc}"))

    print("\n  逐个试（发一句 ping，看有没有真渠道）:")
    candidates = [cfg.model] + [m for m in cfg.model_fallback if m != cfg.model]
    works: list[str] = []
    for model in candidates:
        ok, detail = _probe_model(cfg, model)
        mark = ui.green("[ok]  ") if ok else ui.red("[--]  ")
        print(f"  {mark}{model:<20} {detail}")
        if ok:
            works.append(model)

    print()
    if works:
        print(ui.green(f"可用模型: {', '.join(works)}"))
        if cfg.model not in works:
            print(ui.warn(f"你的 DSH_MODEL={cfg.model} 不可用，建议在 .env 里改成 {works[0]}"))
            print(ui.dim("（不改也能跑：程序会自动切到可用模型）"))
        return 0
    print(ui.red("所有候选模型都不可用 —— 这通常是中转服务端的问题，不是代码问题。"))
    print(ui.dim("把上面任意一行的报错原文发给老师，问他：default 分组下渠道是不是没开？"))
    return 1


def _probe_model(cfg: Config, model: str) -> tuple[bool, str]:
    """发一个最小请求，判断某模型是否有可用渠道。"""
    openai_body = {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 8}
    try:
        http.request(
            "POST", f"{cfg.api_base}/v1/chat/completions",
            headers={"Authorization": f"Bearer {cfg.api_key}"}, json_body=openai_body, timeout=60,
        )
        return True, "可用（OpenAI 协议）"
    except http.HttpError as exc:
        if exc.status == 404:  # 转 Anthropic 协议再试一次
            anth_body = {"model": model, "max_tokens": 8,
                         "messages": [{"role": "user", "content": [{"type": "text", "text": "ping"}]}]}
            try:
                http.request(
                    "POST", f"{cfg.api_base}/v1/messages",
                    headers={"x-api-key": cfg.api_key, "Authorization": f"Bearer {cfg.api_key}",
                             "anthropic-version": "2023-06-01"},
                    json_body=anth_body, timeout=60,
                )
                return True, "可用（Anthropic 协议）"
            except http.HttpError as exc2:
                return False, f"{exc2.status} {_err_msg(exc2)}"
            except http.NetworkError as exc2:
                return False, f"网络错误 {exc2}"
        return False, f"{exc.status} {_err_msg(exc)}"
    except http.NetworkError as exc:
        return False, f"网络错误 {exc}"


def _err_msg(exc: http.HttpError) -> str:
    try:
        return json.loads(exc.body)["error"]["message"][:150]
    except Exception:  # noqa: BLE001
        return (exc.body or "").strip()[:150]


def _mode_report(cfg: Config) -> int:
    """把排查证据汇总成一个 txt，方便直接发给老师。"""
    import datetime
    import os

    ui.heading("生成诊断报告")
    lines: list[str] = []
    add = lines.append

    add("dsh Agent 诊断报告")
    add("生成时间: " + datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    add("=" * 56)
    add("")

    add("[1] 基本配置")
    add(f"  endpoint : {cfg.api_base}")
    add(f"  model    : {cfg.model}")
    add(f"  fallback : {', '.join(cfg.model_fallback) or '(无)'}")
    add(f"  api_key  : {cfg.masked_key()}")
    add(f"  搜索后端 : {cfg.backend} -> {' -> '.join(cfg.backend_chain())}")
    add("")

    add("[2] GET /v1/models（服务器声明的模型清单）")
    try:
        resp = http.request(
            "GET", f"{cfg.api_base}/v1/models",
            headers={"Authorization": f"Bearer {cfg.api_key}"}, timeout=20,
        )
        data = json.loads(resp.text() or "{}")
        ids = [m.get("id") for m in (data.get("data") or []) if m.get("id")]
        add(f"  HTTP {resp.status}，共 {len(ids)} 个模型")
        add(f"  {ids if ids else '[]  <- 空数组：当前分组没有可用的模型'}")
    except Exception as exc:  # noqa: BLE001
        add(f"  失败: {exc}")
    add("")

    add("[3] GET /api/pricing（服务器公开的分组与模型价格）")
    try:
        resp = http.request("GET", f"{cfg.api_base}/api/pricing", timeout=20)
        add(f"  HTTP {resp.status}")
        add("  " + resp.text()[:600])
    except Exception as exc:  # noqa: BLE001
        add(f"  失败: {exc}")
    add("")

    add("[4] 逐个模型真实调用（POST /v1/chat/completions，max_tokens=8）")
    for model in [cfg.model] + [m for m in cfg.model_fallback if m != cfg.model]:
        ok, detail = _probe_model(cfg, model)
        add(f"  {'[OK]  ' if ok else '[FAIL]'} {model:<20} {detail}")
    add("")

    add("[5] 工具自检（不依赖模型）")
    try:
        page = fetch_page("https://example.com", max_chars=120)
        add(f"  web_fetch  : 状态 {page['status']}，正文 {len(page['content'])} 字")
    except Exception as exc:  # noqa: BLE001
        add(f"  web_fetch  : 失败 {exc}")
    try:
        res = run_search("DeepSeek", count=2, _cfg=cfg)
        first = res.splitlines()[0] if res else "(空)"
        add(f"  web_search : {first}")
    except Exception as exc:  # noqa: BLE001
        add(f"  web_search : 失败 {exc}")
    add("")

    add("=" * 56)
    add("说明：第 [4] 段出现 503 'No available channel' 表示中转服务端没有给")
    add("当前分组挂上该模型的渠道，与本地代码、密钥格式无关。")
    add("第 [2] 段返回空数组可佐证：服务器没向该分组分发任何模型。")

    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "诊断报告.txt")
    with open(path, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write("\n".join(lines))

    print("\n".join(f"  {ln}" if ln else "" for ln in lines[:12]))
    print()
    print(ui.green("已生成: ") + path)
    print(ui.dim("  把这个文件直接发给老师（.env 里的密钥已打码）。"))
    return 0


def _mode_fetch(cfg: Config, url: str, keyword: str = "") -> int:
    ui.heading(f"抓取: {url}" + (f"   关键词: {keyword}" if keyword else ""))
    text = run_fetch(url, max_chars=cfg.fetch_max_chars, keyword=keyword, _cfg=cfg)
    print()
    print(ui.linkify(text))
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

    # 4. 模型通道（最容易出问题的一步：中转某个分组可能没挂模型）
    if cfg.api_key:
        print("\n  测试模型通道 ...")
        good, detail = _probe_model(cfg, cfg.model)
        if good:
            print(ui.green(f"  [ok] {cfg.model} {detail}"))
        else:
            print(ui.red(f"  [!!] {cfg.model} 不可用: {detail}"))
            ok = False
            print(ui.dim("       自动找其它可用模型 ..."))
            for alt in cfg.model_fallback:
                if alt == cfg.model:
                    continue
                alt_ok, alt_detail = _probe_model(cfg, alt)
                if alt_ok:
                    print(ui.green(f"  [ok] 换个能用的：{alt}"))
                    print(ui.warn(f"       建议在 .env 里设 DSH_MODEL={alt}"))
                    break
                print(ui.dim(f"       {alt}: {alt_detail[:80]}"))
            else:
                print(ui.red("       所有候选模型都不可用 —— 多半是中转服务端的问题"))
                print(ui.dim("       把报错原文发给老师：default 分组下渠道是否没开？"))

    # 5. 抓取连通性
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
        _ask(agent, once)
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
        if line.startswith("/img"):
            query = line[4:].strip()
            if query:
                print()
                text = run_search(query, count=cfg.search_count, kind="image", _cfg=cfg)
                print(ui.linkify(text))
                _LAST_LINKS[:] = ui.extract_urls(text)
            else:
                ui.warn("用法：/img 关键词（返回图片直链）")
            continue
        if line.startswith("/search"):
            query = line[7:].strip()
            if query:
                print()
                text = run_search(query, count=cfg.search_count, _cfg=cfg)
                print(ui.linkify(text))
                _LAST_LINKS[:] = ui.extract_urls(text)
            else:
                ui.warn("用法：/search 关键词")
            continue
        if line.startswith("/fetch"):
            url = line[6:].strip()
            if url:
                print()
                print(ui.linkify(run_fetch(url, max_chars=cfg.fetch_max_chars, _cfg=cfg)))
            else:
                ui.warn("用法：/fetch https://...")
            continue
        if line in ("/links", "/urls"):
            if not _LAST_LINKS:
                ui.warn("上一条回答里没有链接。先问一个需要联网的问题，或 /search 关键词。")
            else:
                print()
                for i, url in enumerate(_LAST_LINKS, 1):
                    print(f"  {ui.cyan(str(i) + '.')} {ui.linkify(url)}")
                ui.info("用 /open 序号 直接在浏览器打开，例如 /open 1")
            continue
        if line.startswith("/open"):
            arg = line[5:].strip()
            if not arg:
                ui.warn("用法：/open 1（打开上一条回答里的第 1 个链接），或 /open https://...")
                continue
            target = arg
            if arg.isdigit():
                index = int(arg) - 1
                if 0 <= index < len(_LAST_LINKS):
                    target = _LAST_LINKS[index]
                else:
                    ui.warn(f"没有第 {arg} 个链接（上一条回答共 {len(_LAST_LINKS)} 个）。先 /links 看看。")
                    continue
            if not target.lower().startswith(("http://", "https://")):
                ui.warn("只支持 http/https 链接")
                continue
            try:
                opened = webbrowser.open(target)
            except Exception as exc:  # noqa: BLE001
                ui.warn(f"打开失败: {exc}")
                continue
            ui.info(("已在浏览器打开: " if opened else "已尝试打开: ") + target)
            continue
        if line.startswith("/"):
            ui.warn("未知命令，输入 /help 查看")
            continue

        _ask(agent, line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dsh", description="极简命令行 Agent（web-search + web-fetch）")
    parser.add_argument("--model", help="覆盖模型名")
    parser.add_argument("--backend", help="覆盖搜索后端 (serper/tavily/deepseek/duckduckgo/auto)")
    parser.add_argument("--style", choices=["auto", "openai", "anthropic"], help="接口协议风格")
    parser.add_argument("--once", metavar="问题", help="单轮提问后退出")
    parser.add_argument("--search", metavar="关键词", help="只测搜索")
    parser.add_argument("--images", metavar="关键词", help="只测图片搜索（返回图片直链）")
    parser.add_argument("--fetch", metavar="URL", help="只测抓取")
    parser.add_argument("--keyword", metavar="词", help="配合 --fetch：在全文里定位关键词片段")
    parser.add_argument("--selftest", action="store_true", help="自检")
    parser.add_argument("--models", action="store_true", help="探测该密钥能用哪些模型")
    parser.add_argument("--report", action="store_true", help="生成诊断报告 诊断报告.txt")
    parser.add_argument("--json", action="store_true", help="配合 --search 输出 JSON")
    args = parser.parse_args(argv)

    cfg = _build_cfg(args)

    if args.search or args.images:
        kind = "image" if args.images else "web"
        query = args.images or args.search
        if args.json:
            try:
                print(pretty_json(search_json(query, cfg.search_count, args.backend or "", cfg, kind=kind)))
                return 0
            except Exception as exc:  # noqa: BLE001
                ui.error(str(exc))
                return 1
        return _mode_search(cfg, query, args.backend or "", kind=kind)
    if args.fetch:
        return _mode_fetch(cfg, args.fetch, args.keyword or "")
    if args.selftest:
        return _mode_selftest(cfg)
    if args.models:
        return _mode_models(cfg)
    if args.report:
        return _mode_report(cfg)
    return _mode_chat(cfg, args.once)


if __name__ == "__main__":
    sys.exit(main())
