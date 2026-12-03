"""终端输出：颜色、横幅、状态行。Windows 下强制 UTF-8，避免 GBK 控制台报错。"""

from __future__ import annotations

import os
import sys

# Windows 控制台默认 GBK，遇到中文/框线字符容易 UnicodeEncodeError
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:
        pass

_NO_COLOR = os.environ.get("NO_COLOR") or os.environ.get("DSH_NO_COLOR")
_USE_COLOR = (not _NO_COLOR) and bool(getattr(sys.stdout, "isatty", lambda: False)())


def _c(code: str) -> str:
    return (lambda s: f"\033[{code}m{s}\033[0m") if _USE_COLOR else (lambda s: s)


dim = _c("2")
bold = _c("1")
cyan = _c("36")
green = _c("32")
yellow = _c("33")
red = _c("31")
magenta = _c("35")
blue = _c("34")

BANNER = r"""
  ____   ____   _   _
 |  _ \ / ___| | | | |
 | | | |\___ \ | |_| |
 | |_| | ___) ||  _  |
 |____/ |____/ |_| |_|   minimal agent · web-search + web-fetch
"""


def banner(model: str, base: str, backend: str) -> None:
    print(cyan(BANNER))
    print(f"  {dim('model')}    {bold(model)}")
    print(f"  {dim('endpoint')} {base}")
    print(f"  {dim('search')}   {backend}")
    print(f"  {dim('命令')}     /help 查看帮助，/exit 退出\n")


def user_prompt() -> str:
    return input(green("\nyou > ")).strip()


def assistant(text: str) -> None:
    print(cyan("\ndsh > ") + text)


def tool_call(name: str, args: str) -> None:
    preview = args if len(args) <= 160 else args[:160] + "..."
    print(dim(f"  · 调用 {name}  {preview}"))


def tool_result(summary: str) -> None:
    print(dim(f"    -> {summary}"))


def info(msg: str) -> None:
    print(dim(f"  {msg}"))


def warn(msg: str) -> None:
    print(yellow(f"  ! {msg}"))


def error(msg: str) -> None:
    print(red(f"  x {msg}"), file=sys.stderr)


def heading(msg: str) -> None:
    print(magenta(f"\n{msg}"))
