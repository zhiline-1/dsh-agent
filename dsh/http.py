"""零依赖 HTTP 客户端：只用标准库 urllib，避免 pip 装不上包。

顺手处理了三件容易踩坑的事：
  1. gzip/deflate 解压（urllib 不会自动解）
  2. 限制响应体积，防止抓到大文件卡死
  3. HTTPS 证书报错时的可选开关 DSH_INSECURE_SSL=1（学校/公司代理常导致）
自动读取 HTTP_PROXY / HTTPS_PROXY 环境变量。
"""

from __future__ import annotations

import gzip
import json as _json
import os
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


class NetworkError(RuntimeError):
    """连不上（DNS、超时、证书、代理）。"""


class HttpError(RuntimeError):
    """服务器返回了 4xx/5xx。"""

    def __init__(self, status: int, body: str, url: str):
        self.status = status
        self.body = body
        self.url = url
        super().__init__(f"HTTP {status} {url[:80]} {body[:200]}")


@dataclass
class Response:
    status: int
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def header(self, name: str, default: str = "") -> str:
        return self.headers.get(name.lower(), default)

    def text(self) -> str:
        return decode_body(self.body, self.header("content-type"))


def _ssl_context() -> ssl.SSLContext:
    flag = os.environ.get("DSH_INSECURE_SSL", "").lower() in ("1", "true", "yes", "on")
    if flag:
        return ssl._create_unverified_context()  # noqa: S501 - 用户显式开启
    return ssl.create_default_context()


_OPENERS: dict[bool, urllib.request.OpenerDirector] = {}


def _opener() -> urllib.request.OpenerDirector:
    key = _ssl_context().verify_mode == ssl.CERT_NONE
    if key not in _OPENERS:
        handlers = [
            urllib.request.ProxyHandler(),  # 自动读取 HTTP(S)_PROXY
            urllib.request.HTTPSHandler(context=_ssl_context()),
        ]
        _OPENERS[key] = urllib.request.build_opener(*handlers)
    return _OPENERS[key]


def _decompress(body: bytes, encoding: str) -> bytes:
    encoding = (encoding or "").lower()
    if not body or encoding in ("", "identity"):
        return body
    try:
        if "gzip" in encoding:
            return gzip.decompress(body)
        if "deflate" in encoding:
            try:
                return zlib.decompress(body)
            except zlib.error:
                return zlib.decompress(body, -zlib.MAX_WBITS)
    except (OSError, EOFError, zlib.error):
        return body
    return body


def request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    json_body: dict | None = None,
    form: dict | None = None,
    timeout: int = 30,
    max_bytes: int = 3 * 1024 * 1024,
) -> Response:
    """发起请求，返回 Response；4xx/5xx 抛 HttpError，网络问题抛 NetworkError。"""
    hdrs = {"User-Agent": DEFAULT_UA, "Accept-Encoding": "gzip, deflate"}
    hdrs.update(headers or {})

    data: bytes | None = None
    if json_body is not None:
        data = _json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")

    req = urllib.request.Request(url, data=data, headers=hdrs, method=method.upper())
    try:
        with _opener().open(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes + 1)
            truncated = len(raw) > max_bytes
            raw = raw[:max_bytes]
            body = _decompress(raw, resp.headers.get("Content-Encoding", ""))
            return Response(
                status=getattr(resp, "status", 200) or 200,
                url=resp.geturl() or url,
                headers={k.lower(): v for k, v in resp.headers.items()},
                body=body if not truncated else body,
            )
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(max_bytes)
            body_text = _decompress(raw, exc.headers.get("Content-Encoding", "") if exc.headers else "").decode(
                "utf-8", "replace"
            )
        except Exception:  # noqa: BLE001
            body_text = ""
        raise HttpError(exc.code, body_text, url) from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        hint = ""
        if isinstance(reason, ssl.SSLError) or "CERTIFICATE" in str(reason).upper():
            hint = "（证书校验失败，可临时设置 DSH_INSECURE_SSL=1 后重试）"
        raise NetworkError(f"{reason}{hint}") from exc
    except socket.timeout as exc:
        raise NetworkError(f"请求超时（{timeout}s）：{url[:80]}") from exc
    except (ConnectionResetError, OSError) as exc:
        raise NetworkError(f"{type(exc).__name__}: {exc}") from exc


def decode_body(raw: bytes, content_type: str = "") -> str:
    """按 meta charset / 常见编码依次尝试，中文站点不乱码。"""
    import re

    candidates: list[str] = []
    match = re.search(rb'charset=["\']?([\w\-]+)', raw[:4096], re.I)
    if match:
        candidates.append(match.group(1).decode("ascii", "ignore"))
    match = re.search(r"charset=([\w\-]+)", content_type or "", re.I)
    if match:
        candidates.append(match.group(1))
    candidates += ["utf-8", "gb18030", "big5"]
    for enc in candidates:
        try:
            return raw.decode(enc, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")
