"""终端输出：颜色、卡片式 Markdown 渲染、状态行。

设计目标：
- 模型返回的是 Markdown，直接 print 出来满屏星号和井号，很难看；这里做一遍轻量渲染
  （标题、列表、代码块、粗体、链接、引用、表格），左侧统一加竖线，形成"卡片"观感。
- 中文宽度按 2 列计算，保证换行后右边缘大致齐平。
- 只用标准库，Windows GBK 控制台也不会崩。
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import unicodedata

# Windows 控制台默认 GBK，遇到中文/框线字符容易 UnicodeEncodeError
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass

_NO_COLOR = os.environ.get("NO_COLOR") or os.environ.get("DSH_NO_COLOR")
_FORCE_COLOR = os.environ.get("DSH_FORCE_COLOR")
_USE_COLOR = bool(_FORCE_COLOR) or ((not _NO_COLOR) and bool(getattr(sys.stdout, "isatty", lambda: False)()))


def _c(code: str):
    return (lambda s: f"\033[{code}m{s}\033[0m") if _USE_COLOR else (lambda s: s)


dim = _c("2")
bold = _c("1")
cyan = _c("36")
green = _c("32")
yellow = _c("33")
red = _c("31")
magenta = _c("35")
blue = _c("34")
white = _c("97")


# ------------------------------------------------------------------ 可点击链接
# 终端里的网址默认只是一段文字：老式 cmd（conhost）根本不识别，Windows Terminal
# 和 VS Code 终端要 Ctrl+单击，而且一旦被程序硬折行就认不出完整 URL。
# 所以这里做两件事：
#   1) 支持 OSC 8 的终端，输出真正的超链接（Ctrl+单击 或直接单击打开）
#   2) 不支持的终端保持纯文本，但链接行不再硬折行，改由终端软折行，复制出来是完整 URL
_URL_RE = re.compile(r"https?://[^\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef<>\"'）】]+")
_TRAIL = ".,;:!?)]}>»\"'，。、；：！？）】》"


def _detect_hyperlinks() -> bool:
    flag = (os.environ.get("DSH_HYPERLINK") or "").strip().lower()
    if flag in ("1", "true", "yes", "on"):
        return True
    if flag in ("0", "false", "no", "off"):
        return False
    if not _USE_COLOR:                      # 重定向到文件/管道时不要塞控制序列
        return False
    if os.environ.get("WT_SESSION"):        # Windows Terminal
        return True
    program = (os.environ.get("TERM_PROGRAM") or "").lower()
    if program in ("vscode", "vscode-insiders", "iterm.app", "wezterm", "tabby", "hyper"):
        return True
    for key in ("WEZTERM_EXECUTABLE", "KITTY_WINDOW_ID", "ALACRITTY_LOG", "VTE_VERSION"):
        if os.environ.get(key):
            return True
    if sys.platform != "win32" and (os.environ.get("TERM") or "") not in ("", "dumb"):
        return True
    return False


_HYPERLINK = _detect_hyperlinks()


def hyperlink(text: str, url: str) -> str:
    """把 text 渲染成指向 url 的超链接；终端不支持时原样返回。"""
    if not _HYPERLINK:
        return text
    return f"\033]8;;{url}\033\\{text}\033]8;;\033\\"


def linkify(text: str) -> str:
    """给纯文本里所有 URL 套上 OSC 8 超链接，可见字符一个不改。"""
    if not _HYPERLINK:
        return text
    return _URL_RE.sub(lambda m: hyperlink(m.group(0), m.group(0)), text)


def extract_urls(text: str) -> list[str]:
    """按出现顺序取出文本里的 URL（去重），给 /links、/open 用。"""
    out: list[str] = []
    for match in _URL_RE.finditer(text or ""):
        url = match.group(0).rstrip(_TRAIL)
        if url not in out:
            out.append(url)
    return out


def _has_url(text: str) -> bool:
    return "http://" in text or "https://" in text


BANNER = r"""
  ____   ____   _   _
 |  _ \ / ___| | | | |
 | | | |\___ \ | |_| |
 | |_| | ___) ||  _  |
 |____/ |____/ |_| |_|   minimal agent · web-search + web-fetch
"""

# ------------------------------------------------------------------ 图标
# 默认用「纯符号」：Consolas 等宽字体一定有字形，老式控制台也不会出现方块。
# 想让界面更花哨（Windows Terminal 下效果最好），设环境变量 DSH_EMOJI=1。
_EMOJI = bool(os.environ.get("DSH_EMOJI"))

ICON = {
    "search": "🔍" if _EMOJI else "▸",
    "fetch": "📄" if _EMOJI else "▸",
    "tool": "🔧" if _EMOJI else "▸",
    "ok": "✅" if _EMOJI else "✓",
    "fail": "❌" if _EMOJI else "✗",
    "answer": "🤖" if _EMOJI else "●",
    "user": "🧑" if _EMOJI else "›",
    "clock": "⏱" if _EMOJI else "·",
    "bolt": "⚡" if _EMOJI else "▸",
    "book": "📚" if _EMOJI else "▪",
}

# ------------------------------------------------------------------ 宽度工具
_ANSI_RE = re.compile(r"\033\[[0-9;]*m")


def _wide(ch: str) -> bool:
    if unicodedata.combining(ch):
        return False
    return unicodedata.east_asian_width(ch) in ("W", "F")


def dwidth(s: str) -> int:
    """字符串在终端里占几列（ANSI 转义序列不占宽度）。"""
    return sum(2 if _wide(ch) else 1 for ch in _ANSI_RE.sub("", s))


def term_width(default: int = 88) -> int:
    try:
        cols = shutil.get_terminal_size((default, 24)).columns
    except Exception:
        cols = default
    return max(56, min(cols, 96))


def _wrap(text: str, limit: int) -> list[str]:
    """按显示宽度折行：拉丁词尽量在空格处断，中文任意位置可断。"""
    if limit < 8:
        return [text]
    out: list[str] = []
    line = ""
    width = 0
    last_space = -1
    for ch in text:
        cw = 2 if _wide(ch) else 1
        if ch == " ":
            last_space = len(line)
        if width + cw > limit:
            if 0 < last_space < len(line):
                out.append(line[:last_space])
                line = line[last_space + 1 :]
                width = dwidth(line)
            else:
                out.append(line)
                line = ""
                width = 0
            last_space = -1
        line += ch
        width += cw
    if line or not out:
        out.append(line)
    return out


# ------------------------------------------------------------------ 行内样式
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_CODE_RE = re.compile(r"`([^`]+)`")
_EMPTY_LINK_RE = re.compile(r"\((https?://[^)\s]+)\)")


def _flatten_links(text: str) -> str:
    """把 [标题](url) 拍平成「标题 — url」，让折行时宽度算得准。"""
    text = _LINK_RE.sub(lambda m: f"{m.group(1)} — {m.group(2)}", text)
    return text


def _style_inline(text: str) -> str:
    text = _BOLD_RE.sub(lambda m: bold(m.group(1)), text)
    text = _CODE_RE.sub(lambda m: cyan(m.group(1)), text)
    # 裸链接：压暗 + 包成可点击超链接（终端支持时）
    text = re.sub(
        r"(?<!\033\[2m)(https?://[^\s\u4e00-\u9fff]+)",
        lambda m: hyperlink(dim(m.group(1)), m.group(1)),
        text,
    )
    return text


def style(text: str) -> str:
    return _style_inline(_flatten_links(text))


# ------------------------------------------------------------------ 卡片渲染
_HEAD_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET_RE = re.compile(r"^(\s*)([-*+•])\s+(.*)$")
_NUM_RE = re.compile(r"^(\s*)(\d{1,2}[.)])\s+(.*)$")
_HR_RE = re.compile(r"^\s*([-*_])\1{2,}\s*$")
_FENCE_RE = re.compile(r"^\s*```(\w*)\s*$")


def _bullet_mark(level: int = 0) -> str:
    return "•" if level == 0 else "◦"


def _table_cells(row: str) -> list[str]:
    s = row.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|"):
        s = s[:-1]
    return [c.strip() for c in s.split("|")]


_SEP_CELL_RE = re.compile(r"^:?-{2,}:?$")


def _render_table(rows: list[str], inner: int) -> list[str]:
    """把 |a|b| 形式的表格排成对齐的框线表。"""
    parsed = [_table_cells(r) for r in rows]
    parsed = [r for r in parsed if not all(_SEP_CELL_RE.match(c or "-") for c in r)]
    if not parsed:
        return []
    ncol = max(len(r) for r in parsed)
    parsed = [r + [""] * (ncol - len(r)) for r in parsed]

    widths = [max(dwidth(r[i]) for r in parsed) for i in range(ncol)]
    # 总宽超限时，从最宽的列开始一点点压缩
    while sum(widths) + 3 * (ncol - 1) > inner and max(widths) > 6:
        i = widths.index(max(widths))
        widths[i] -= 1

    def cell(txt: str, w: int) -> str:
        txt = _flatten_links(txt)
        while dwidth(txt) > w and len(txt) > 1:
            txt = txt[:-1]
        return _pad(txt, w)

    out: list[str] = []
    for idx, r in enumerate(parsed):
        cells = [cell(c, widths[i]) for i, c in enumerate(r)]
        joined = dim(" │ ").join(cells)
        out.append(cyan(bold(joined)) if idx == 0 else joined)
        if idx == 0:
            out.append(dim("─┼─".join("─" * w for w in widths)))
    return out


def render_markdown(text: str, inner: int) -> list[str]:
    """把一段 Markdown 变成已经带样式的行（不含左侧竖线）。"""
    lines: list[str] = []
    in_code = False
    code_buf: list[str] = []
    table_buf: list[str] = []

    def emit_code() -> None:
        for cl in code_buf:
            if not cl.strip():
                lines.append("")
                continue
            lines.append("  " + dim("┊ ") + dim(cl[: inner - 4]))

    def emit_table() -> None:
        if not table_buf:
            return
        lines.extend(_render_table(table_buf, inner))
        table_buf.clear()

    for raw in text.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()

        if _FENCE_RE.match(line):
            emit_table()
            if in_code:
                emit_code()
                code_buf = []
                in_code = False
            else:
                in_code = True
            continue

        if in_code:
            code_buf.append(line)
            continue

        if line.lstrip().startswith("|"):
            table_buf.append(line)
            continue
        emit_table()

        if not line.strip():
            if lines and lines[-1] != "":
                lines.append("")
            continue

        if _HR_RE.match(line):
            lines.append(dim("─" * min(inner, 40)))
            continue

        head = _HEAD_RE.match(line)
        if head:
            level = len(head.group(1))
            title = head.group(2).strip()
            mark = "▍" if level <= 2 else "▪"
            color = cyan if level <= 2 else white
            for i, piece in enumerate(_wrap(title, inner - 2)):
                lead = mark + " " if i == 0 else "  "
                lines.append(color(bold(lead + piece)))
            continue

        bullet = _BULLET_RE.match(line)
        if bullet:
            indent = len(bullet.group(1)) // 2
            pad = "  " * indent
            prefix = pad + _bullet_mark(indent) + " "
            body = bullet.group(3)
            if _has_url(body):
                # 含链接的行不硬折行，否则 URL 被切断就点不动了；交给终端软折行
                lines.append(prefix + _style_inline(_flatten_links(body)))
                continue
            chunks = _wrap(body, inner - dwidth(prefix))
            for i, piece in enumerate(chunks):
                seg = _style_inline(_flatten_links(piece))
                lines.append((prefix if i == 0 else " " * dwidth(prefix)) + seg)
            continue

        num = _NUM_RE.match(line)
        if num:
            prefix = num.group(2) + " "
            body = num.group(3)
            if _has_url(body):
                lines.append(prefix + _style_inline(_flatten_links(body)))
                continue
            chunks = _wrap(body, inner - dwidth(prefix))
            for i, piece in enumerate(chunks):
                seg = _style_inline(_flatten_links(piece))
                lines.append((prefix if i == 0 else " " * dwidth(prefix)) + seg)
            continue

        if line.lstrip().startswith(">"):
            body = line.lstrip()[1:].strip()
            if _has_url(body):
                lines.append(dim("┃ ") + dim(_style_inline(body)))
                continue
            for piece in _wrap(body, inner - 2):
                lines.append(dim("┃ ") + dim(_style_inline(piece)))
            continue

        if _has_url(line):
            lines.append(_style_inline(_flatten_links(line)))
            continue
        for piece in _wrap(line, inner):
            lines.append(_style_inline(_flatten_links(piece)))

    emit_table()
    if in_code:
        emit_code()

    return lines


# ------------------------------------------------------------------ 对外接口
def _pad(s: str, target: int) -> str:
    """按显示宽度右补空格（中文占 2 列，不能用 str.ljust）。"""
    return s + " " * max(0, target - dwidth(s))


def banner(model: str, base: str, backend: str) -> None:
    print(cyan(BANNER))
    w = term_width() - 4
    print(dim("  ╭" + "─" * w + "╮"))
    rows = [
        ("model", bold(model)),
        ("endpoint", base),
        ("search", backend),
        ("命令", f"{cyan('/help')} 帮助 · {cyan('/clear')} 清空 · {cyan('/exit')} 退出"),
    ]
    for key, val in rows:
        tail = " " * max(1, w - 9 - dwidth(val))
        print(dim("  │ ") + dim(_pad(key, 9)) + val + tail + dim("│"))
    print(dim("  ╰" + "─" * w + "╯") + "\n")


def user_prompt() -> str:
    return input(green(f"you {ICON['user']} ")).strip()


def assistant(text: str) -> None:
    """以卡片形式输出模型的最终回答。"""
    width = term_width()
    inner = width - 6
    bar = dim("  │ ")
    print()
    print("  " + cyan(ICON["answer"]) + " " + dim("dsh"))
    body = render_markdown((text or "").strip(), inner)
    prev_blank = False
    for line in body:
        if line == "":
            if not prev_blank:
                print(bar.rstrip())
            prev_blank = True
            continue
        prev_blank = False
        print(bar + line)
    print()


_TOOL_LABEL = {"web_search": "联网搜索", "web_fetch": "读取网页"}
_TOOL_ICON = {"web_search": "search", "web_fetch": "fetch"}


def tool_call(name: str, args: str, index: int | None = None, total: int | None = None) -> None:
    preview = args if len(args) <= 140 else args[:140] + "…"
    label = _TOOL_LABEL.get(name, name)
    icon = blue(ICON[_TOOL_ICON.get(name, "tool")])
    seq = ""
    if index is not None:
        seq = dim(f"{index}/{total} ") if total else dim(f"{index} ")
    print(f"  {seq}{icon} {bold(label)} {dim(preview)}")


def tool_result(summary: str, ok: bool = True) -> None:
    if ok:
        print(f"    {green(ICON['ok'])} {dim(summary)}")
    else:
        print(f"    {red('✗')} {yellow(summary)}")


def info(msg: str) -> None:
    print(dim(f"  {msg}"))


def warn(msg: str) -> None:
    print(yellow(f"  ! {msg}"))


def error(msg: str) -> None:
    print(red(f"  x {msg}"), file=sys.stderr)


def heading(msg: str) -> None:
    print(magenta(f"\n{msg}"))


def footer(elapsed: float | None = None, tools: int = 0, usage: dict | None = None) -> None:
    """回答下方面板：耗时 / 工具调用次数 / token 用量。"""
    bits: list[str] = []
    if elapsed is not None:
        bits.append(f"{ICON['clock']} {elapsed:.1f}s")
    if tools:
        bits.append(f"{ICON['bolt']} {tools} 次工具调用")
    usage = usage or {}
    total = usage.get("total_tokens")
    if total:
        detail = []
        pin = usage.get("prompt_tokens") or usage.get("input_tokens")
        pout = usage.get("completion_tokens") or usage.get("output_tokens")
        if pin:
            detail.append(f"in {pin}")
        if pout:
            detail.append(f"out {pout}")
        bits.append(f"{total} tokens" + (f" ({' / '.join(detail)})" if detail else ""))
    if not bits:
        return
    print(dim("  " + "  ·  ".join(bits)))
    print()
