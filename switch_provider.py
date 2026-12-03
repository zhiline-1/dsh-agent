"""切换模型供应商：交互式改写 .env，并立刻验证能不能用。

用法：python switch_provider.py
（也可以从 启动.cmd 的菜单 [9] 进入）
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENV_PATH = Path(os.environ.get("DSH_ENV_PATH") or (ROOT / ".env"))

PROVIDERS = [
    ("1", "学校中转（老师给的）", "http://8.148.145.113:3000", "deepseek-v4.1-flash", "填老师发的令牌"),
    ("2", "DeepSeek 官方", "https://api.deepseek.com", "deepseek-chat", "platform.deepseek.com 创建，需有余额"),
    ("3", "硅基流动 SiliconFlow", "https://api.siliconflow.cn", "Qwen/Qwen2.5-7B-Instruct", "cloud.siliconflow.cn 注册送额度"),
    ("4", "Ollama 本地", "http://127.0.0.1:11434", "qwen2.5:7b", "先 ollama pull qwen2.5:7b，不需要 key"),
]

MASKS = ("DSH_API_BASE", "DSH_API_KEY", "DSH_MODEL", "DSH_API_STYLE")


def read_env() -> dict[str, str]:
    data: dict[str, str] = {}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            data[k.strip()] = v.strip()
    return data


def update_env(changes: dict[str, str]) -> None:
    """只改动指定几行，保留注释和其它配置。"""
    lines: list[str] = []
    if ENV_PATH.exists():
        lines = ENV_PATH.read_text(encoding="utf-8").splitlines()

    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            key = s.split("=", 1)[0].strip()
            if key in changes:
                out.append(f"{key}={changes[key]}")
                seen.add(key)
                continue
        out.append(line)

    for key, value in changes.items():
        if key not in seen:
            out.append(f"{key}={value}")

    ENV_PATH.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")


def current_summary(data: dict[str, str]) -> str:
    base = data.get("DSH_API_BASE", "(未设置)")
    model = data.get("DSH_MODEL", "(未设置)")
    key = data.get("DSH_API_KEY", "")
    masked = (key[:6] + "..." + key[-4:]) if len(key) > 12 else ("(空)" if not key else "***")
    return f"{base}  |  {model}  |  key={masked}"


def main() -> int:
    data = read_env()
    print()
    print("  当前配置：", current_summary(data))
    print()
    print("  要接到哪家模型服务？")
    for code, name, base, model, hint in PROVIDERS:
        print(f"    [{code}]  {name:<20} {hint}")
        print(f"          {base}   model={model}")
    print()
    choice = input("  输入编号回车（直接回车=取消）: ").strip()
    if not choice:
        print("  已取消，什么都没改。")
        return 0

    picked = next((p for p in PROVIDERS if p[0] == choice), None)
    if not picked:
        print("  没有这个编号。")
        return 1
    _, name, base, model, hint = picked

    key = ""
    if picked[0] == "4":  # Ollama 不需要真 key
        key = "ollama"
        print("  本地 Ollama 不需要 key，已自动填占位值。")
    else:
        print(f"  粘贴 API Key（{hint}），直接回车=保持原来的: ", end="", flush=True)
        key = input().strip()
        if not key:
            key = data.get("DSH_API_KEY", "")

    update_env(
        {
            "DSH_API_BASE": base,
            "DSH_API_KEY": key,
            "DSH_MODEL": model,
            "DSH_API_STYLE": "auto",
        }
    )
    print(f"\n  已写入 {ENV_PATH.name}：{name}")

    # 立刻验证
    print("  正在测试连通性 ...")
    os.environ["DSH_API_BASE"] = base
    os.environ["DSH_API_KEY"] = key
    os.environ["DSH_MODEL"] = model
    os.environ["DSH_API_STYLE"] = "auto"

    try:
        from dsh.__main__ import _probe_model
        from dsh.config import Config

        ok, detail = _probe_model(Config.load(), model)
    except Exception as exc:  # noqa: BLE001
        ok, detail = False, f"测试过程出错 {exc}"

    print()
    if ok:
        print(f"  [成功] {model} 可用 -> {detail}")
        print("  现在回到菜单按 5 就能开始聊天了。")
        return 0
    print(f"  [失败] {model} 不可用：{detail}")
    print("  先按菜单 [8] 生成诊断报告，或换一家再试。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
