"""工具注册表：模型能看到的工具清单（JSON Schema）+ 实际执行函数。"""

from __future__ import annotations

from typing import Any, Callable

from ..config import Config
from .web_fetch import web_fetch
from .web_search import SUPPORTED as SEARCH_BACKENDS
from .web_search import web_search


class ToolError(RuntimeError):
    pass


def _run_web_search(cfg: Config, query: str, count: int = 5, backend: str = "", kind: str = "web") -> str:
    return web_search(query=query, count=count, backend=backend, kind=kind, _cfg=cfg)


def _run_web_fetch(cfg: Config, url: str, max_chars: int = 0, keyword: str = "") -> str:
    return web_fetch(url=url, max_chars=max_chars, keyword=keyword, _cfg=cfg)


# 模型看到的 schema（OpenAI / Anthropic 共用，Anthropic 侧会改名为 input_schema）
TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "web_search",
        "description": (
            "联网搜索，两种模式：kind=web 返回网页结果（标题、URL、摘要）；"
            "kind=image 返回图片直链（用户要图片/照片/壁纸/海报/素材/参考图时用）。"
            "需要网页细节时再用 web_fetch 打开具体链接。"
            "支持 site:/lang:/after: 等搜索语法（deepseek 后端）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词，尽量具体；可带 site:github.com 之类限定"},
                "count": {"type": "integer", "description": "返回条数，1-10，默认 5"},
                "kind": {
                    "type": "string",
                    "enum": ["web", "image"],
                    "description": "搜索类型。默认 web；用户明确要图片/照片/壁纸/海报素材时用 image",
                },
                "backend": {
                    "type": "string",
                    "enum": list(SEARCH_BACKENDS) + [""],
                    "description": "指定搜索后端；留空则用默认/自动回落",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "web_fetch",
        "description": (
            "抓取一个网页并提取正文纯文本，也支持 .pdf（自动抽正文）。"
            "用于读取搜索结果详情、官方文档、博客、技术报告。"
            "长页面的关键数据往往在后面，给它 keyword 就会在全文里定位相关片段。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "完整的 http/https 链接"},
                "max_chars": {"type": "integer", "description": "正文最多返回多少字符，默认 6000"},
                "keyword": {
                    "type": "string",
                    "description": "想找的词，如 \"MMLU\"、\"价格\"；给了就在全文里定位相关片段，适合长文档/PDF",
                },
            },
            "required": ["url"],
        },
    },
]

_HANDLERS: dict[str, Callable[..., str]] = {
    "web_search": _run_web_search,
    "web_fetch": _run_web_fetch,
}


def get_tool_specs() -> list[dict[str, Any]]:
    return TOOL_SPECS


def tool_names() -> list[str]:
    return [spec["name"] for spec in TOOL_SPECS]


def execute(name: str, arguments: dict[str, Any], cfg: Config) -> str:
    handler = _HANDLERS.get(name)
    if handler is None:
        return f"错误：没有名为 {name} 的工具，可用工具：{', '.join(tool_names())}"
    try:
        return handler(cfg, **(arguments or {}))
    except TypeError as exc:
        return f"错误：参数不匹配（{exc}）。请按 schema 传参。"
    except Exception as exc:  # noqa: BLE001 - 工具异常要回灌给模型，而不是让整个对话崩掉
        return f"错误：工具执行异常 {type(exc).__name__}: {exc}"
