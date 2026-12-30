# xhs-cli-collect

把 [jackwener/xiaohongshu-cli](https://github.com/jackwener/xiaohongshu-cli) 接成一条可重复执行的只读采集链路：

**关键词搜索 → 笔记详情 → 评论区 → 去重累计的 JSONL / CSV**

包含两个脚本：

| 脚本 | 作用 |
|---|---|
| `xhs_collect.py` | 采集主程序：多关键词、翻页、详情、评论，输出结构化数据 |
| `refresh_cookies.py` | 把 Chrome 里已登录的小红书 Cookie 同步给 xhs CLI（走 Kimi WebBridge，不打印 Cookie 值） |

纯标准库 Python 3.10+，不需要 `pip install` 任何东西；唯一外部依赖是 `xhs` 命令本身。

> **非官方工具**。xhs CLI 走的是小红书站内 Web 接口的逆向实现，不是官方开放 API。接口可能随时变动；高频访问有验证码、限流或账号风险。只对公开内容做小规模、低频、合规的采集，详见[已知限制与风险](#已知限制与风险)。

---

## 调研结论（2026-12-30）

- **官方的确有面向 Agent 的 CLI**：npm [`@skillbuilder/minitool-cli`](https://www.npmjs.com/package/@skillbuilder/minitool-cli)（命令 `redminitool`，维护者 `fe.xiaohongshu`，当时最新 0.2.4，要求 Node >= 22.20），配套 skill 在 [red-minitool/minitool-public-skill](https://github.com/red-minitool/minitool-public-skill)。但它做的是**小红书小工具的本地模拟、真机预览、上传提审**，公开介绍里明确**不包含站内搜索或笔记文案抓取接口**。
- 同厂还有 `xhs-mp-cli`（`xmc`，小程序相关）和 `@vectorx/xhs-cloud-cli`（`rcb`，云开发相关）；截至调研时，开放平台（open.xiaohongshu.com / miniapp.xiaohongshu.com）未见面向笔记内容采集的公开 CLI。
- **能拿来做内容采集的是第三方社区 CLI**，选了 `jackwener/xiaohongshu-cli`（GitHub 约 2.8k stars，Apache-2.0，PyPI 版本 0.6.4）：有 `search / read / comments` 等命令、`--json` 结构化输出、内置 `xsec_token` 缓存与限速，支持浏览器 Cookie 和二维码登录。
- 备选方案没有选：`xpzouying/xiaohongshu-mcp`（浏览器自动化的 MCP，体量大、依赖重）、`cv-cat/catbus`、`lucasygu/redbook` 等。

## 已在本机验证

- 安装：`uv tool install xiaohongshu-cli` → `xhs 0.6.4`；`xhs status --json` 显示 `authenticated: true`。
- 鉴权：本机 Windows 上 xhs 自带的 Chrome/Edge Cookie 提取会报 `This operation requires admin. Please run as admin.`，所以用 `refresh_cookies.py` 从已登录的 Chrome 标签页同步 Cookie 并验证登录通过。
- 采集：真实跑了 `search → read → comments`，示例 `data/` 里是 1 次搜索（返回 22 条结果）→ 取 3 条不重复笔记 → 3 篇详情 + 60 条评论行（含 30 条楼中楼回复），`run.json` 状态 `ok`、`failures: []`。
- 重跑幂等：对已采过的同参数再运行，详情与评论都会被跳过（`detail_skipped` / `comments_skipped` 增加），已采数据不丢。
- 离线单测：`tests/` 下 14 个用例全部通过。

`data/` 是真实抓取结果，已在 `.gitignore` 中排除，不进版本库；clone 下来是空数据目录。

## 安装

需要 Python 3.10+，以及 [uv](https://docs.astral.sh/uv/)（没有 uv 也可以自行 `pip install xiaohongshu-cli`）：

```powershell
# Windows
%USERPROFILE%\.local\bin\uv.exe tool install xiaohongshu-cli
# 把 %USERPROFILE%\.local\bin 加进 PATH 后：
xhs --version    # xhs, version 0.6.4
```

Linux / macOS：`uv tool install xiaohongshu-cli`。

> Windows PowerShell 里如果直接运行 xhs 看到 `UnicodeEncodeError` / cp1252 报错，先 `$env:PYTHONUTF8='1'`。本仓库的两个脚本会在调用 xhs 时自动设置它。

## 认证（Cookie）

xhs CLI 从 `~/.xiaohongshu-cli/cookies.json`（Windows：`%USERPROFILE%\.xiaohongshu-cli\cookies.json`）读取 Cookie，文件格式为 `{ "<cookie名>": "<值>", ..., "saved_at": <epoch秒> }`。

### 方式 A：从 Chrome 已登录会话同步（Windows 推荐）

前提：Chrome 已登录小红书（浏览器打开 <https://www.xiaohongshu.com/explore> 能看到自己的账号），本机 Kimi WebBridge daemon 在跑、扩展已连接（默认 `http://127.0.0.1:10086`，可用 `curl.exe http://127.0.0.1:10086/status` 看 `extension_connected`）。

```powershell
python refresh_cookies.py --dry-run   # 先看能不能读到；不写文件
python refresh_cookies.py             # 写入 cookies.json，并跑 xhs status 校验
```

脚本做的事情：

1. 用 WebBridge 的 `list_tabs` / `find_tab` 复用会话 `xhs-cli-recon` 里已有的 xhs 标签（没有就 `navigate` 新开一个，标签分组名「xhs CLI 调研」）。
2. 通过 CDP `Network.getCookies`，**只**请求 `https://www.xiaohongshu.com/` 等 3 个 URL 的 Cookie；过滤到 `xiaohongshu.com` 域，同名时优先父域 `.xiaohongshu.com`；要求有 `a1`。
3. 以 0600 权限原子写入 xhs CLI 自己的 Cookie 位置和格式，`saved_at` 重置为当前时间。
4. 调用 `xhs status --json` 确认 `authenticated: true`。

输出里只会出现 Cookie 的名字和数量，不会打印值；源码可查 `refresh_cookies.py`。脚本不会关闭标签页（按 WebBridge 约定，关闭由用户决定）。`--session`、`--daemon` 可改会话名和地址。

> xhs CLI 自带的 Cookie 有效期常量为 **7 天**（`COOKIE_TTL_DAYS = 7`，看 `saved_at`）。过期后它会尝试自己从浏览器提取，而 Windows 上这一步可能因权限失败。所以超过 7 天、或看到 `not_authenticated` / 登录校验失败时，再跑一次 `refresh_cookies.py` 即可。

### 方式 B：扫码登录（备选）

```powershell
xhs login --qrcode
xhs status --json
```

二维码会显示在终端里，需要手机小红书扫码确认。浏览器辅助扫码依赖 Camoufox 运行时（未安装时会走 HTTP 轮询回退）。

### 校验

```powershell
xhs status --json
# ok:true, data.authenticated:true, data.user.{id,nickname,red_id,guest}
```

## 采集用法

```powershell
# 最小示例：一个关键词，取 10 条笔记，抓评论首页
python xhs_collect.py "AI工具" --pages 1 --max-notes 10 --comments top

# 多关键词、按热度、取评论（CLI --all，最多 20 页）
python xhs_collect.py "AI工具" "效率工具" --pages 2 --sort popular --max-notes 50 --comments all --delay 3

# 只搜不读详情（更快）：先攒候选
python xhs_collect.py "副业" --no-detail

# 重新拉已采过的详情和评论
python xhs_collect.py "AI工具" --comments top --refresh --max-notes 10
```

参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `keywords ...` | 必填 | 一个或多个搜索关键词 |
| `--pages N` | 1 | 每个关键词翻几页（1..，直到接口 `has_more=false`） |
| `--sort general\|popular\|latest` | general | 排序：综合 / 最热 / 最新 |
| `--type all\|video\|image` | all | 笔记类型过滤（透传 xhs CLI，原始 `note_type` 仍可能是 `video` / `normal`） |
| `--max-notes N` | 0 | **本轮**最多纳入多少条不重复笔记；0 = 不限。跨轮次按 `note_id` 累计去重 |
| `--no-detail` | 关 | 只采搜索结果，不调用 `read`（`desc`、`tags` 等详情字段就没有了） |
| `--comments none\|top\|all` | none | `top` = 评论首页；`all` = 调用 `xhs comments --all`（最多 20 页）；`none` = 不抓 |
| `--refresh` | 关 | 忽略已采标记，本轮重新拉详情/评论 |
| `--delay S` | 2.0 | 每次 API 调用后等待秒数；建议 ≥2，跑量时建议 3–5 |
| `--retries N` | 1 | 非致命错误（超时、坏输出等）重试次数；`not_authenticated`、`verification_required`、`ip_blocked`、`signature_error` 立即停止，不重试 |
| `--out DIR` | 脚本同目录 `data/` | 数据根目录 |

增量规则：详情看 `detail_fetched`；评论看 `comments_fetched`（`none` < `top` < `all`），只有请求的级别更高或带 `--refresh` 才重抓。评论、笔记都按 id 合并，同一 id 再次出现不会重复。

> 小提醒：`--max-notes` 限制的是**本轮新出现**的唯一笔记数。重复跑同一关键词会再次取到排在最前的那几条（详情/评论会跳过），不会自动往下取新的。要换批次可换排序、换关键词或加 `--pages`。

### 退出码与状态

- `run.json` 的 `status`：`ok`（无失败）/ `partial`（有可重试失败但流程跑完）/ `failed`（遇到致命错误）/ `interrupted`（Ctrl+C，已采集部分会保存）。
- 退出码 `0` 仅当 `status == ok`；其余为 `1`；参数/环境导致的提前退出见 argparse 或 stderr。

## 输出结构

```text
data/
├─ notes.jsonl            # 累计去重笔记（一行一条 JSON）
├─ comments.jsonl         # 累计去重评论/回复（一行一条 JSON）
├─ notes.csv              # 同上的表格快照（utf-8-sig，Excel 可直接打开）
├─ comments.csv
└─ runs/
   └─ 20261230-153122-AI工具/
      ├─ run.json          # 本次参数、status、耗时、counts、failures、fatal_error
      ├─ notes.csv         # 本次触及的笔记
      ├─ comments.csv      # 本次新增/更新的评论
      └─ raw/              # xhs 原生 JSON 响应：search_* / note_<id> / comments_<id>_<mode>
```

### notes.jsonl 字段

`note_id, title, desc, note_type, author_id, author_name, liked_count, collected_count, comment_count, share_count, publish_date, publish_time_ms, ip_location, tags[], image_count, url, xsec_token, keywords[], detail_fetched, comments_fetched, first_seen_at, last_updated_at`

- `title / desc / tags / publish_time_ms / ip_location` 来自详情（`read`）；搜索结果只有 `display_title`、封面等。
- **计数**：搜索结果里是精确数字（如 `"213953"`）；详情里常是约数（如 `"10万+"`）。合并时，已有搜索数字就不会被详情约数覆盖；只有搜索缺失时才用详情值。数字是字符串，保留原样。
- `publish_date`：搜索卡片里是 `corner_tag_info` 的文本（如 `2023-12-28`）；缺失时由详情 `time` 毫秒时间戳按东八区补出。
- `keywords[]`：这条笔记是在哪些关键词下被发现的（跨轮累计）。
- `url`：`https://www.xiaohongshu.com/explore/<note_id>?xsec_token=...&xsec_source=pc_search`；`xsec_token` 是 `read` / `comments` 需要的参数，会过期，过期后重新搜索即可刷新（再次出现会更新）。
- `detail_fetched`：是否已拉过详情；`comments_fetched`：`none` / `top` / `all`。
- 不下载图片/视频文件，只保留元数据（`image_count` 等）。原生响应里的视频/图片 URL 在 `raw/` 中，可能带时效签名。

### comments.jsonl 字段

`comment_id, note_id, root_comment_id, parent_comment_id, reply_to_comment_id, is_reply, content, like_count, sub_comment_count, sub_comment_has_more, ip_location, create_time_ms, create_time_iso, author_id, author_name, fetched_at`

- 每条顶层评论和它内嵌的回复（`sub_comments`）各占一行。回复行：`is_reply=true`，`root_comment_id` 是顶层评论 id，`parent_comment_id` 是本页里它所属的顶层评论 id，`reply_to_comment_id` 来自 `target_comment.id`（回复谁）。
- 顶层评论的 `root_comment_id == comment_id`，`parent_comment_id` 为空。
- `sub_comment_has_more=true` 表示这篇笔记某条评论还有没取完的回复；`top` 模式只拿首页里内嵌的那部分，`all` 只是把顶层评论翻到最多 20 页，**不会**逐条调用 `sub-comments` 展开所有楼中楼。
- 评论 `content` 偶尔可能为空（例如纯梗图/贴纸评论），不是采集错误。

### run.json

`status, started_at, finished_at, elapsed_seconds, xhs_bin, args, counts{search_calls, search_items, detail_fetched, detail_skipped, comments_fetched_notes, comments_skipped, comments_added, unique_notes_this_run, touched_notes, touched_comments, notes_total, comments_total, failures}, failures[], fatal_error`

`failures[]` 是单条失败记录：`{stage, code, message, keyword?, page?, note_id?}`。`raw/` 可能包含比 CSV 更多的原始字段（如分享信息、用户头像链接等），请按原始数据一样妥善处理。

## 已知限制与风险

- **非官方、可能失效**：`xhs` 依赖小红书 Web 接口和签名参数；接口变动、风控、验证码、`xsec_token` 失效都会让调用失败。脚本会记录 `failures` 并在致命错误（未登录/需验证/IP 限制/签名错误）时立即停止，避免空转。
- **账号风险**：不要用主账号高频/批量跑。默认每次调用后等 2 秒；实际使用建议更低频（`--delay 3` 以上），先小批量验证，遵守平台条款和适用的个人信息/数据保护规定。只采集公开可见内容，不要绕过验证码、权限或反爬界限。
- **评论并非穷尽**：`top` 为首页；`all` 最多 20 页顶层评论；楼中楼只取随顶层评论返回的那部分（见上）。需要完整回复时得另写逻辑调用 `xhs sub-comments` 翻页。
- **数字是抓取时的快照**：点赞/收藏等会变；详情约数是平台展示值，不是精确统计。`publish_date` 可能是搜索卡片的文本或由时间戳推算的日期。
- **依赖本机登录态**：Cookie 只存在用户目录（0600），不进仓库；`xhs` CLI 的 Cookie 约 7 天到期，到期/失效后跑 `refresh_cookies.py` 或 `xhs login --qrcode`。
- **本仓库不含上游代码**：只包装调用 `xhs` 命令。上游项目是 Apache-2.0；本项目是独立脚本，MIT 许可。

## 开发与测试

```powershell
python -m unittest discover -s tests -v
```

离线单测覆盖：搜索/详情字段归一化与精确计数保护、评论展开与去重、Store 的 JSONL/CSV 往返、CSV 公式注入防护、Cookie 域过滤与父域优先等；不访问网络、不读写真实 Cookie。
