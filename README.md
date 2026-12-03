# dsh — 极简命令行 Agent（web-search + web-fetch）

一个跑在终端里的 AI 助手：你输入问题，它**自己判断**要不要上网、**自己调用**搜索和抓取工具、
**自己读**网页正文，最后给你带链接的回答。

> 零第三方依赖，只用 Python 标准库（3.10+）。克隆下来直接 `python run.py`，不需要 `pip install`。

```
you > 帮我查一下 Python 3.13 有什么新特性，挑重点说

  · 调用 web_search  {"query": "Python 3.13 新特性", "count": 5}
    -> 搜索词: "Python 3.13 新特性"   生效后端: bing   结果: 5 条
  · 调用 web_fetch   {"url": "https://docs.python.org/3/whatsnew/3.13.html"}
    -> URL: https://docs.python.org/3/whatsnew/3.13.html   状态码: 200

dsh > 重点有四个：新的交互式解释器（多行编辑、彩色提示符）、实验性的自由线程
      模式（PEP 703，可关闭 GIL）、实验性 JIT 编译器（PEP 744）、以及……
      参考：https://docs.python.org/3/whatsnew/3.13.html
```

---

## 1. 它是怎么工作的

```
         ┌──────────────┐
  你 ───▶│  run.py REPL │
         └──────┬───────┘
                │ 用户消息
                ▼
         ┌──────────────┐   tools=[web_search, web_fetch]
         │  Agent 循环   │──────────────────────────────┐
         │  (agent.py)  │                              │
         └──────┬───────┘                              ▼
                │ ① 带着工具清单请求模型        ┌───────────────┐
                ▼                              │  模型（中转）  │
         ┌──────────────┐   ② 返回 tool_call  │  llm.py       │
         │ 工具执行器     │◀─────────────────────┤ OpenAI/Claude │
         │ tools/       │                       └───────┬───────┘
         └──────┬───────┘   ③ 结果回灌                  │
                │──────────────────────────────────────▶│
                │                              ④ 直到给出最终回答
                ▼
   serper / tavily / deepseek / bing / duckduckgo  ← 多后端搜索
   + 自研 HTML 正文提取
```

一次提问最多允许 8 轮工具调用（`DSH_MAX_STEPS`），防止模型陷入死循环。

## 2. 目录结构

```
dsh-agent/
├── 启动.cmd                双击就能用（菜单式，不用记命令）
├── 上传到GitHub.cmd        双击把代码推到 GitHub（自动处理 README 冲突）
├── switch_provider.py      切换模型供应商（自动改写 .env 并验证）
├── 诊断报告.txt             --report 生成的排查证据（可直接发老师）
├── run.py                  启动入口（python run.py）
├── dsh/
│   ├── __main__.py         命令行参数 + 交互式 REPL + /命令
│   ├── agent.py            Agent 主循环（模型 ⇄ 工具），含历史裁剪
│   ├── llm.py              模型调用层：OpenAI 与 Anthropic 双协议，自动探测
│   ├── http.py             零依赖 HTTP 客户端（gzip/编码/体积限制/代理）
│   ├── config.py           .env 与配置加载、搜索后端链路决策
│   ├── console.py          终端渲染层：卡片、Markdown（标题/列表/代码/表格）、宽度对齐
│   └── tools/
│       ├── __init__.py     工具注册表（JSON Schema）+ 统一执行入口
│       ├── web_search.py   5 个网页后端 + 2 个图片后端，自动回落
│       └── web_fetch.py    网页抓取 + HTML 正文提取
├── tests/
│   ├── fake_relay.py       假 API 中转（模拟两种协议，离线可测）
│   └── test_agent.py       离线单测：工具循环、协议转换、正文提取
├── docs/演示流程.md         中期检查怎么演示（照着念就行）
├── docs/演示卡片.md         一页纸速查版（现场用这张）
└── .env.example            配置模板
```

## 3. 三步跑起来

**① 拿密钥**：浏览器打开 `http://8.148.145.113:3000` 登录 → 左侧「API 密钥」→ 新建/复制一个令牌（`sk-...`）。

**② 填配置**：两种方式，任选其一。

*省事版*：双击 `启动.cmd` → 按 `9`（切换模型供应商）→ 选一个供应商 → 粘贴 key。
它会自动写好 `.env` 并立刻发一次请求验证，成功会显示 `[成功]`。

*手改版*：把 `.env.example` 复制成 `.env`，填两个值：

```bash
cp .env.example .env      # Windows: copy .env.example .env
```

```ini
DSH_API_BASE=http://8.148.145.113:3000
DSH_API_KEY=sk-你的令牌
DSH_MODEL=deepseek-v4.1-flash
```

**③ 启动**（两种方式，任选其一）

**最省事**：直接**双击文件夹里的 `启动.cmd`**，出现菜单后输入数字回车——
`1` 自检、`2` 探测模型、`3` 测搜索、`4` 测抓取、`5` 开始聊天、`6` 跑测试。
（报证书错误就先用 `7` 自检，它会在本窗口内跳过证书校验。）

**用命令行**：在文件管理器地址栏输入 `cmd` 回车，进入本目录后执行：

```bash
python run.py --selftest     # 先自检：密钥、模型通道、工具、网络是否都通
python run.py                # 开始聊天
```

> 没有安装 Python？装 3.10 以上版本，安装时勾选 “Add Python to PATH”。

## 4. 搜索后端（可混用，自动回落）

| 后端 | 需要 Key | 特点 | 申请地址 |
|---|---|---|---|
| `serper` | `SERPER_API_KEY` | 谷歌结果，质量最好，注册送 2500 次 | https://serper.dev/dashboard |
| `tavily` | `TAVILY_API_KEY` | 面向 Agent，自带直接答案 | https://app.tavily.com/home |
| `deepseek` | `DEEPSEEK_API_KEY` | 官方 Search API，带重排分与时间，支持 `site:` `after:` 语法 | https://api-docs.deepseek.com/zh-cn/guides/search/ |
| `bing` | 不需要 | 抓 cn.bing.com 结果页，国内可直连 | — |
| `duckduckgo` | 不需要 | 抓 html 结果页，最后兜底 | — |

默认 `DSH_SEARCH_BACKEND=auto`：**先用配了 Key 的后端，失败自动换下一个，最后用免密钥的兜底**。
返回结果里会写明「生效后端」和「已跳过的后端」，方便排查。

指定后端（演示对比用）：

```bash
python run.py --search "大语言模型 工具调用" --backend bing
python run.py --search "deepseek v4" --backend serper --json
```

### 4.1 图片搜索（同一个工具，换 kind）

网页搜索只返回网页，拿不到图片。用户要图片/照片/壁纸/海报素材时，`web_search` 换个 `kind`
就走图片通道，返回的是**图片文件直链**（可直接在浏览器打开）：

```bash
python run.py --images "巴黎世家 秀场 造型"
```

| 图片后端 | 需要 Key | 说明 |
|---|---|---|
| `serper` | `SERPER_API_KEY` | 谷歌图片，质量最好；配了 key 优先用它 |
| `so` | 不需要 | 360 图片（`image.so.com` 的 JSON 接口），国内直连、免密钥 |

对话里直接问就行，模型会自己判断该用哪种：

```
you › 给我几张巴黎世家风格的西游记服装参考图
 1 ▸ 联网搜索 {"query": "巴黎世家风格 西游记 服装 设计 概念图", "kind": "image"}
```

> 为什么不用 Bing 图片：`cn.bing.com/images/search` 对非浏览器 UA 会返回一批**与查询
> 毫不相关**的缓存结果（查"巴黎世家"返回"贯耳瓶""圣诞快乐劳伦斯先生"）。看着有数据、
> 其实全是错的，比没数据更危险，所以弃用。

## 5. 命令行用法

```bash
python run.py                            # 交互式聊天（多轮上下文）
python run.py --once "今天有什么科技新闻"   # 单轮提问后退出
python run.py --models                   # 探测这个密钥能用哪些模型（中转改配置后先跑它）
python run.py --search "关键词"            # 只测搜索
python run.py --images "关键词"            # 只测图片搜索（返回图片直链）
python run.py --fetch https://example.com # 只测抓取
python run.py --selftest                 # 自检（密钥 / 模型通道 / 工具 / 网络）
python run.py --model glm-5.3            # 换模型
```

聊天中可用命令：

| 命令 | 作用 |
|---|---|
| `/help` | 帮助 |
| `/tools` | 列出工具 |
| `/model <名称>` | 切换模型（deepseek-v4-pro / glm-5.3 / kimi-k3.1-pro …） |
| `/backend <名称>` | 切换搜索后端 |
| `/search <关键词>` | 不经过模型，直接跑一次搜索 |
| `/img <关键词>` | 不经过模型，直接跑一次图片搜索 |
| `/fetch <url>` | 不经过模型，直接抓一个网页 |
| `/clear` | 清空上下文 |
| `/exit` | 退出 |

## 6. 运行测试

```bash
python -m unittest discover -s tests -t . -v
```

5 个用例全部离线运行（`tests/fake_relay.py` 起一个假中转，模拟 OpenAI / Anthropic 两种协议），
覆盖：工具调用循环、协议格式转换、HTML 正文提取。

## 7. 常见问题

**`HTTP 503 No available channel for model ... under group default`** — 中转的 `default` 分组下没挂这个模型
的渠道。**不是代码或密钥的问题**（能收到这个 JSON 说明鉴权、路径、协议都通了）。先跑：

```bash
python run.py --models
```

它会列出 `/v1/models` 的返回并逐个真发一次请求。三种处理：
① 等老师修好服务端；② 建令牌时把「分组」从 `default` 换成别的（如 `vip`）；
③ 如果列表里别的模型可用，程序会**自动切换过去**，也可以手动 `DSH_MODEL=可用模型名`。

**`HTTP 401 / 403`** — 令牌不对：在 `http://8.148.145.113:3000` 重新复制，注意别带空格。

**`HTTP 404`** — 协议风格不匹配。中转可能只开了 claude-code 通道，试：`DSH_API_STYLE=anthropic`。

**证书报错 / `CERTIFICATE_VERIFY_FAILED`** — 学校或公司代理导致的，临时：`DSH_INSECURE_SSL=1 python run.py`。

**搜索全部失败** — 三个 key 都没配，且浏览器访问 bing 也不通。至少配一个 `SERPER_API_KEY`。

**搜到了页面，但抓下来只有脚本、没有正文** — 那是纯 JS 渲染的页面（`qwen.ai`、多数 SPA），
服务端返回的 HTML 里本来就没有内容，任何不做浏览器的抓取工具都读不到。换一个静态来源
（官方文档、GitHub、`*.github.io` 博客、arXiv）即可。

**页面很长，关键数字在后面，被 6000 字截断吃掉** — 给 `web_fetch` 传 `keyword`，
它会在**全文**里定位并返回命中片段（含前后文），而不是从头截断：

```bash
python run.py --fetch "https://qwenlm.github.io/blog/qwen3/" --keyword MMLU
```

**`huggingface.co` / `raw.githubusercontent.com` 打不开** — 国内网络常见，工具已自动换镜像：
`huggingface.co → hf-mirror.com`、`raw.githubusercontent.com → ghproxy.net`，正文开头会注明。

**PDF 能读吗** — 能。`web_fetch` 遇到 `.pdf`（含 `arxiv.org/pdf/...`）会解压 FlateDecode 流、
解析文字算子抽正文，纯标准库实现。扫描件和自定义字体编码的 PDF 抽不出来时会明确说明。

**中转一直 503，想换别家先用着？** — 本项目只要求「OpenAI 兼容」或「Anthropic 兼容」接口，
换供应商只改 `.env` 三行（`DSH_API_BASE` / `DSH_API_KEY` / `DSH_MODEL`）：

| 供应商 | DSH_API_BASE | DSH_MODEL | 说明 |
|---|---|---|---|
| DeepSeek 官方 | `https://api.deepseek.com` | `deepseek-chat` | 充 10 元够跑完整个作业 |
| 硅基流动 | `https://api.siliconflow.cn` | `Qwen/Qwen2.5-7B-Instruct` | 注册送免费额度，国内可直连 |
| Ollama 本地 | `http://127.0.0.1:11434` | `qwen2.5:7b` | 先 `ollama pull qwen2.5:7b`，完全免费、可离线 |

这三家都是 OpenAI 兼容协议，程序里 `DSH_API_STYLE=auto` 会自己认出来，不用改代码。

**抓不到正文** — 目标站点纯 JS 渲染（如部分知乎/微信公众号）或需要登录，工具会如实提示，不会瞎编。

## 8. 设计上的取舍

- **零依赖**：只用标准库，避免 `pip install` 在学校网络里卡住，也便于老师直接跑起来。
- **双协议**：中转只保证 claude-code 兼容，所以 OpenAI 风格失败时自动切 Anthropic，并记住结论。
- **工具结果容错**：工具抛异常时把错误文本回灌给模型，而不是让整个会话崩掉——模型会自己换关键词重试。
- **历史裁剪**：按字符预算丢弃最早的消息，并保证第一条业务消息始终是 user（Anthropic 协议强制要求）。
- **抓取限流保护**：单次最多下载 3MB、正文默认截断 6000 字，避免大页面拖死终端。
- **长文档与 PDF**：`web_fetch` 支持 `keyword` 在**全文**里定位片段（避免关键数字被截断吃掉），
  并可用纯标准库解析 PDF 正文；`huggingface.co` / `raw.githubusercontent.com` 自动走镜像。
- **搜索优先用 RSS**：Bing 的 `format=rss` 输出结构稳定、摘要完整，HTML 解析只作兜底
  （页面改版时前者不会整段失效）。

## 9. 发布到 GitHub

代码已在一个本地 git 仓库里，含 6 次提交。发布只需两步：

**① 网页建仓库**：访问 <https://github.com/new>

| 项 | 填什么 |
|---|---|
| Repository name | `dsh-agent` |
| 可见性 | **Public**（老师要能打开） |
| Add a README file | **不要勾** |
| Add .gitignore | None |
| License | None |

点 `Create repository`。

**② 双击 `上传到GitHub.cmd`**，按提示按任意键。

脚本会自动：设置远端 → `git push -u origin main` → 如果弹出 GitHub 登录窗口，选 `Sign in with your browser` 在浏览器里授权。

如果建仓库时误勾了 README，脚本会自动 `merge -X ours` 合并（保留本仓库的 README）后重推，不需要你手动处理冲突。

> 为什么不用密码：GitHub 早已禁用密码推送，必须走浏览器授权或 Personal Access Token。
> 本机已装 Git Credential Manager，双击脚本时弹窗点一下即可，不需要额外配置。

**安全**：`.env` 已在 `.gitignore` 里，密钥不会被提交。上传前可自查：

```bash
git ls-files | grep -c "^.env$"        # 应为 0
git grep -nE "sk-[a-zA-Z0-9]{20,}"     # 应无输出
```

## 10. 界面：终端里也能看

模型返回的是 Markdown，直接 `print` 出来满屏 `**` 和 `###`。`dsh/console.py` 做了一层轻量渲染：

| 马克元素 | 渲染成 |
|---|---|
| `## 标题` | 青色加粗 + `▍` 前缀 |
| `- 列表` / `1. 列表` | `•` / `1.` 悬挂缩进，折行后自动对齐 |
| ``` 代码块 ``` | 左侧 `┊` 竖线 + 压暗，和正文区分 |
| `\| 表格 \|` | 真正的对齐表格（列宽自适应、按显示宽度算中文占 2 列） |
| `[标题](url)` | `标题 — url`，链接压暗 |
| `> 引用` | `┃` 竖线 + 暗色 |

整段回答外面套一条左侧竖线，形成卡片；下方一行小字给统计：

```
  · 3.5s  ·  ▸ 2 次工具调用  ·  2872 tokens (in 2503 / out 369)
```

**换图标**：默认用 `▸ ✓ • ▍` 这类等宽字体一定有的符号，老控制台也不会出方块。
想要更花哨的图形图标（Windows Terminal 下效果最好）：

```bash
set DSH_EMOJI=1        # Windows cmd
export DSH_EMOJI=1     # bash
```

**关掉颜色**（日志重定向时本该自动关）：`set DSH_NO_COLOR=1`。
反过来，管道里也想保留颜色方便截图：`set DSH_FORCE_COLOR=1`。

宽度算法在 `console.py` 的 `_wrap()` 里：先按 `unicodedata.east_asian_width`
把汉字算 2 列、再贪心折行，拉丁词优先在空格断。这是纯手写实现——标准库里没有
`textwrap` 的中文版本，`curses` 在 Windows 上又不可用。
