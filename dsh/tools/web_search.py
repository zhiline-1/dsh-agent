"""web_search 工具：多后端搜索 + 自动回落。

支持 4 个后端，结果统一成同一份结构，方便模型阅读、也方便随时换：
  serper      谷歌搜索（serper.dev，注册送额度）
  tavily      面向 Agent 的搜索（tavily.com，带直接答案）
  deepseek    DeepSeek 官方 Search API（/v1/tools/search，带重排分数）
  duckduckgo  免密钥兜底（抓 html 结果页，可能被限流）

auto 模式下按「已配置 key 的后端」顺序尝试，失败就换下一个，返回时会注明真正生效的后端。
"""

from __future__ import annotations

import html
import json
import re
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlencode, urlparse

from .. import http
from ..config import Config

SUPPORTED = ("serper", "tavily", "deepseek", "bing", "duckduckgo")
KEYLESS = {"bing", "duckduckgo", "so"}  # 不需要 API Key 的后端（so = 360 图片）


class SearchError(RuntimeError):
    pass


# ------------------------------------------------------------------ 各后端实现
def _serper(query: str, count: int, key: str) -> list[dict[str, str]]:
    resp = http.request(
        "POST",
        "https://google.serper.dev/search",
        headers={"X-API-KEY": key, "Content-Type": "application/json"},
        json_body={"q": query, "num": count, "hl": "zh-cn"},
        timeout=30,
    )
    data = json.loads(resp.text() or "{}")
    results: list[dict[str, str]] = []
    box = data.get("answerBox") or {}
    if box.get("answer") or box.get("snippet"):
        results.append(
            {
                "title": box.get("title") or "Google 精选摘要",
                "url": box.get("link") or "",
                "snippet": (box.get("answer") or box.get("snippet") or "")[:500],
            }
        )
    for item in data.get("organic") or []:
        results.append(
            {
                "title": item.get("title") or "",
                "url": item.get("link") or "",
                "snippet": item.get("snippet") or "",
            }
        )
    return results[:count]


def _tavily(query: str, count: int, key: str) -> list[dict[str, str]]:
    resp = http.request(
        "POST",
        "https://api.tavily.com/search",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json_body={
            "query": query,
            "max_results": count,
            "search_depth": "basic",
            "include_answer": True,
        },
        timeout=40,
    )
    data = json.loads(resp.text() or "{}")
    results: list[dict[str, str]] = []
    if data.get("answer"):
        results.append({"title": "Tavily 直接答案", "url": "", "snippet": str(data["answer"])[:600]})
    for item in data.get("results") or []:
        results.append(
            {
                "title": item.get("title") or "",
                "url": item.get("url") or "",
                "snippet": (item.get("content") or "")[:600],
            }
        )
    return results[:count]


def _deepseek(query: str, count: int, key: str) -> list[dict[str, str]]:
    resp = http.request(
        "POST",
        "https://api.deepseek.com/v1/tools/search",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        json_body={"query": query, "count": max(1, min(count, 50)), "need_content": False},
        timeout=30,
    )
    data = json.loads(resp.text() or "{}")
    results: list[dict[str, str]] = []
    for item in data.get("results") or []:
        results.append(
            {
                "title": item.get("title") or "",
                "url": item.get("url") or "",
                "snippet": (item.get("summary") or item.get("snippet") or "")[:600],
                "date": (item.get("date") or "")[:10],
            }
        )
    return results[:count]


_RESULT_A = re.compile(r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_RESULT_SNIP = re.compile(r'class="result__snippet"[^>]*>(.*?)</a>', re.S)


def _duckduckgo(query: str, count: int, key: str = "") -> list[dict[str, str]]:
    """免密钥兜底：抓 DuckDuckGo 的 html 版结果页。"""
    resp = http.request(
        "POST",
        "https://html.duckduckgo.com/html/",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        form={"q": query, "kl": "cn-zh"},
        timeout=30,
    )
    page = resp.text()
    links = _RESULT_A.findall(page)
    if not links:  # 结构变了就退化成宽松匹配
        links = re.findall(r'<a[^>]+class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page, re.S)
        if not links:
            links = [(h, t) for h, t in re.findall(r'href="(https?://[^"]+)"[^>]*>(.*?)</a>', page, re.S)][:count]
    snippets = _RESULT_SNIP.findall(page)

    results: list[dict[str, str]] = []
    for i, (href, title) in enumerate(links[:count]):
        url = href
        if "uddg=" in href:
            parsed = urlparse(href if href.startswith("http") else "https:" + href)
            url = unquote(parse_qs(parsed.query).get("uddg", [""])[0]) or href
        snippet = html.unescape(re.sub(r"<[^>]+>", "", snippets[i])).strip() if i < len(snippets) else ""
        results.append(
            {
                "title": html.unescape(re.sub(r"<[^>]+>", "", title)).strip(),
                "url": url,
                "snippet": snippet,
            }
        )
    return results


_BING_BLOCK = re.compile(r'<li class="b_algo".*?</li>', re.S)
_BING_TITLE = re.compile(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_BING_SNIP = re.compile(r'<p[^>]*>(.*?)</p>', re.S)


def _bing_rss(query: str, count: int) -> list[dict[str, str]]:
    """Bing 的 RSS 输出：结构稳定、摘要完整，比解析 HTML 结果页可靠得多。"""
    url = "https://www.bing.com/search?" + urlencode(
        {"q": query, "format": "rss", "count": max(count, 10)}
    )
    resp = http.request(
        "GET",
        url,
        headers={"Accept": "application/rss+xml,text/xml", "User-Agent": UA},
        timeout=25,
    )
    xml = resp.text()
    out: list[dict[str, str]] = []
    for block in re.findall(r"<item>(.*?)</item>", xml, re.S):
        def grab(tag: str) -> str:
            found = re.search(rf"<{tag}[^>]*>(.*?)</{tag}>", block, re.S)
            if not found:
                return ""
            value = found.group(1)
            value = re.sub(r"^<!\[CDATA\[|\]\]>$", "", value.strip())
            return html.unescape(value).strip()

        link = grab("link")
        if not link.startswith("http"):
            continue
        out.append(
            {
                "title": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", grab("title"))) or "(无标题)",
                "url": link,
                "snippet": re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", grab("description"))).strip(),
            }
        )
        if len(out) >= count:
            break
    return out


def _bing(query: str, count: int, key: str = "") -> list[dict[str, str]]:
    """免密钥兜底之一：优先用 RSS（摘要完整），失败再解析结果页 HTML。"""
    try:
        results = _bing_rss(query, count)
        if results:
            return results
    except Exception:  # noqa: BLE001 - RSS 不可用就退回 HTML
        pass
    return _bing_html(query, count)


def _bing_html(query: str, count: int, key: str = "") -> list[dict[str, str]]:
    """免密钥兜底之一：抓 Bing 结果页（国内多数网络可直连）。"""
    url = "https://cn.bing.com/search?" + urlencode({"q": query, "setlang": "zh-CN", "count": max(count, 10)})
    resp = http.request(
        "GET",
        url,
        headers={"Accept": "text/html", "Accept-Language": "zh-CN,zh;q=0.9"},
        timeout=25,
    )
    page = resp.text()
    results: list[dict[str, str]] = []
    for block in _BING_BLOCK.findall(page):
        title_match = _BING_TITLE.search(block)
        if not title_match:
            continue
        url, title = title_match.group(1), title_match.group(2)
        snip_match = _BING_SNIP.search(block)
        snippet = re.sub(r"<[^>]+>", "", snip_match.group(1)) if snip_match else ""
        results.append(
            {
                "title": html.unescape(re.sub(r"<[^>]+>", "", title)).strip(),
                "url": html.unescape(url),
                "snippet": html.unescape(re.sub(r"\s+", " ", snippet)).strip(),
            }
        )
        if len(results) >= count:
            break
    return results


_IMPL: dict[str, Callable[..., list[dict[str, str]]]] = {
    "serper": _serper,
    "tavily": _tavily,
    "deepseek": _deepseek,
    "bing": _bing,
    "duckduckgo": _duckduckgo,
}


# ------------------------------------------------------------------ 图片搜索
# 网页搜索只返回网页；用户要「图片/照片/壁纸/海报素材」时得走图片通道，
# 拿到的 murl 是图片文件直链，可以直接在浏览器打开。
def _serper_images(query: str, count: int, key: str) -> list[dict[str, str]]:
    resp = http.request(
        "POST",
        "https://google.serper.dev/images",
        headers={"X-API-KEY": key, "Content-Type": "application/json"},
        json_body={"q": query, "num": count, "hl": "zh-cn"},
        timeout=30,
    )
    data = json.loads(resp.text() or "{}")
    out: list[dict[str, str]] = []
    for item in data.get("images") or []:
        url = (item.get("imageUrl") or "").strip()
        if not url.startswith("http"):
            continue
        out.append(
            {
                "title": item.get("title") or "(无标题)",
                "url": url,
                "snippet": "来源页: " + (item.get("link") or ""),
            }
        )
    return out[:count]


def _so_images(query: str, count: int, key: str = "") -> list[dict[str, str]]:
    """360 图片（image.so.com）的公开 JSON 接口，免密钥、国内直连、结果相关度好。

    注：Bing 的 /images/search 对非浏览器 UA 会返回一批与查询无关的缓存结果，
    看着有数据其实全是错的，所以这里不用它。
    """
    url = "https://image.so.com/j?" + urlencode({"q": query, "src": "srp", "sn": 0, "pn": max(count, 10) * 2})
    resp = http.request(
        "GET",
        url,
        headers={
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
            ),
            "Referer": "https://image.so.com/",
        },
        timeout=25,
    )
    data = json.loads(resp.text() or "{}")
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in data.get("list") or []:
        img = (item.get("img") or item.get("https") or "").strip()
        if not img.startswith("http") or img in seen:
            continue
        seen.add(img)
        size = ""
        if item.get("width") and item.get("height"):
            size = f"，{item['width']}×{item['height']}"
        out.append(
            {
                "title": (item.get("title") or item.get("litetitle") or "(无标题)").strip(),
                "url": img,
                "snippet": f"来源页: {item.get('link') or ''}{size}",
            }
        )
        if len(out) >= count:
            break
    return out


IMAGE_IMPL: dict[str, Callable[..., list[dict[str, str]]]] = {
    "serper": _serper_images,
    "so": _so_images,
}


# ------------------------------------------------------------------ 对模型暴露的入口
def _image_chain(cfg: Config, prefer: str) -> list[str]:
    if prefer and prefer in IMAGE_IMPL:
        return [prefer]
    chain = ["serper"] if cfg.keys.get("serper") else []
    chain.append("so")
    return chain


def web_search(
    query: str,
    count: int = 5,
    backend: str = "",
    kind: str = "web",
    _cfg: Config | None = None,
) -> str:
    cfg = _cfg or Config.load()
    query = (query or "").strip()
    if not query:
        return "错误：query 不能为空。"
    try:
        count = max(1, min(int(count or cfg.search_count), 10))
    except (TypeError, ValueError):
        count = cfg.search_count

    kind = (kind or "web").lower()
    is_image = kind in ("image", "images", "img", "图片")
    impls = IMAGE_IMPL if is_image else _IMPL
    chain = _image_chain(cfg, backend or "") if is_image else cfg.backend_chain(backend or None)

    errors: list[str] = []
    for name in chain:
        if name not in impls:
            errors.append(f"{name}: 不支持的后端")
            continue
        key = cfg.keys.get(name, "")
        if name not in KEYLESS and not key:
            errors.append(f"{name}: 未配置 API Key")
            continue
        try:
            results = impls[name](query, count, key)
        except http.HttpError as exc:
            errors.append(f"{name}: HTTP {exc.status} {exc.body[:120]}")
            continue
        except http.NetworkError as exc:
            errors.append(f"{name}: 网络错误 {exc}")
            continue
        except (ValueError, json.JSONDecodeError) as exc:
            errors.append(f"{name}: 返回解析失败 {exc}")
            continue

        results = [r for r in results if r.get("url") or r.get("snippet")]
        if not results:
            errors.append(f"{name}: 无结果")
            continue
        return _render(query, name, results, errors, kind="image" if is_image else "web")

    kind_cn = "图片搜索" if is_image else "搜索"
    return f"{kind_cn}失败，所有后端都不可用：\n" + "\n".join(f"- {e}" for e in errors)


def _render(
    query: str,
    backend: str,
    results: list[dict[str, str]],
    errors: list[str],
    kind: str = "web",
) -> str:
    if kind == "image":
        lines = [f'图片搜索: "{query}"   生效后端: {backend}   结果: {len(results)} 张']
        if errors:
            lines.append("（已跳过: " + "; ".join(errors) + "）")
        lines.append("")
        for i, item in enumerate(results, 1):
            lines.append(f"[{i}] {item.get('title') or '(无标题)'}")
            if item.get("url"):
                lines.append(f"    图片直链: {item['url']}")
            if item.get("snippet"):
                clean = re.sub(r"\s+", " ", str(item["snippet"])).strip()
                lines.append(f"    {clean[:300]}")
            lines.append("")
        lines.append("提示：图片直链可直接在浏览器打开；需要图片所在页面的文字说明时，用 web_fetch 打开来源页。")
        return "\n".join(lines)

    lines = [f'搜索词: "{query}"   生效后端: {backend}   结果: {len(results)} 条']
    if errors:
        lines.append("（已跳过: " + "; ".join(errors) + "）")
    lines.append("")
    for i, item in enumerate(results, 1):
        lines.append(f"[{i}] {item.get('title') or '(无标题)'}")
        if item.get("url"):
            lines.append(f"    URL: {item['url']}")
        if item.get("date"):
            lines.append(f"    时间: {item['date']}")
        if item.get("snippet"):
            lines.append("    摘要: " + re.sub(r"\s+", " ", item["snippet"])[:500])
        lines.append("")
    lines.append("提示：需要细节时，用 web_fetch 抓取上面某个 URL 的正文。")
    return "\n".join(lines)


def search_json(
    query: str,
    count: int = 5,
    backend: str = "",
    _cfg: Config | None = None,
    kind: str = "web",
) -> dict[str, Any]:
    """给命令行调试/脚本用的结构化版本：返回 {backend, results}。"""
    cfg = _cfg or Config.load()
    errors: list[str] = []
    is_image = (kind or "web").lower() in ("image", "images", "img", "图片")
    impls = IMAGE_IMPL if is_image else _IMPL
    chain = _image_chain(cfg, backend or "") if is_image else cfg.backend_chain(backend or None)
    for name in chain:
        try:
            results = impls[name](query, count, cfg.keys.get(name, ""))
            os_ok = [r for r in results if r.get("url") or r.get("snippet")]
            if os_ok:
                return {"backend": name, "query": query, "kind": "image" if is_image else "web", "results": os_ok}
            errors.append(f"{name}: 无结果")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {exc}")
    raise SearchError("; ".join(errors) or "无可用后端")


def pretty_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)
