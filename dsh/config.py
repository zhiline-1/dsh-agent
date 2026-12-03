"""配置加载：.env 文件 + 环境变量 + 命令行参数，优先级 参数 > 环境变量 > .env > 默认值。"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULT_API_BASE = "http://8.148.145.113:3000"
DEFAULT_MODEL = "deepseek-v4.1-flash"
# 老师给的模型清单，主模型不可用时按顺序兜底（中转按分组开渠道，某个模型可能暂时没有）
DEFAULT_MODEL_FALLBACK = "deepseek-v4-pro,glm-5.3,glm-5.3-flash,kimi-k3.1-pro"


def load_dotenv(path: Path | None = None) -> None:
    """极简 .env 解析（不引入第三方库）。已存在的环境变量优先，不会被覆盖。"""
    p = path or (ROOT / ".env")
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.lower().startswith("export "):
            line = line[7:].lstrip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


def _env_str(key: str, default: str = "") -> str:
    return (os.environ.get(key) or default).strip()


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env_str(key, str(default)))
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    try:
        return float(_env_str(key, str(default)))
    except ValueError:
        return default


def _split_list(raw: str) -> list[str]:
    return [x.strip() for x in (raw or "").replace(";", ",").split(",") if x.strip()]


@dataclass
class Config:
    api_base: str = DEFAULT_API_BASE
    api_key: str = ""
    model: str = DEFAULT_MODEL
    model_fallback: list[str] = field(default_factory=list)  # 主模型不可用时按序尝试
    api_style: str = "auto"          # auto | openai | anthropic
    max_tokens: int = 2048
    temperature: float = 0.3
    backend: str = "auto"            # auto | serper | tavily | deepseek | duckduckgo
    search_count: int = 5
    max_steps: int = 8
    fetch_max_chars: int = 6000
    history_budget: int = 24000
    keys: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls) -> "Config":
        load_dotenv()
        keys = {
            "serper": _env_str("SERPER_API_KEY"),
            "tavily": _env_str("TAVILY_API_KEY"),
            "deepseek": _env_str("DEEPSEEK_API_KEY"),
            "duckduckgo": "",  # 免密钥
        }
        return cls(
        api_base=_env_str("DSH_API_BASE", DEFAULT_API_BASE).rstrip("/"),
        api_key=_env_str("DSH_API_KEY") or _env_str("ANTHROPIC_AUTH_TOKEN"),
        model=_env_str("DSH_MODEL") or _env_str("ANTHROPIC_MODEL") or DEFAULT_MODEL,
        model_fallback=_split_list(_env_str("DSH_MODEL_FALLBACK", DEFAULT_MODEL_FALLBACK)),
        api_style=_env_str("DSH_API_STYLE", "auto").lower(),
            max_tokens=_env_int("DSH_MAX_TOKENS", 2048),
            temperature=_env_float("DSH_TEMPERATURE", 0.3),
            backend=_env_str("DSH_SEARCH_BACKEND", "auto").lower(),
            search_count=_env_int("DSH_SEARCH_COUNT", 5),
            max_steps=_env_int("DSH_MAX_STEPS", 8),
            fetch_max_chars=_env_int("DSH_FETCH_MAX_CHARS", 6000),
            history_budget=_env_int("DSH_HISTORY_BUDGET", 24000),
            keys=keys,
        )

    # ---------- 小工具 ----------
    @property
    def has_model(self) -> bool:
        return bool(self.api_key and self.api_base)

    def backend_chain(self, prefer: str | None = None) -> list[str]:
        """返回本次搜索要依次尝试的后端顺序。

        - 指定了具体后端：只试它（失败会抛出，方便看错误）
        - auto：按配置了密钥的后端顺序尝试，最后用免密钥的 duckduckgo 兜底
        """
        name = (prefer or self.backend or "auto").lower()
        if name != "auto":
            return [name]
        chain = [b for b in ("serper", "tavily", "deepseek") if self.keys.get(b)]
        # 无密钥兜底：bing 国内可直连，duckduckgo 作最后保险
        chain += ["bing", "duckduckgo"]
        return chain

    def masked_key(self) -> str:
        if not self.api_key:
            return "(未配置)"
        return self.api_key[:6] + "..." + self.api_key[-4:] if len(self.api_key) > 12 else "***"
