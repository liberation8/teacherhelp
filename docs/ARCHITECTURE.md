# 架构说明（ARCHITECTURE）

> 适用版本：TeacherHelper 1.2.0（老师授课 AI 助手）。本文描述当前代码结构；接口签名以 `app/` 源码为准，摘要见 `docs/CONTRACTS.md` v2、v3（1.1.0 扫码登录）与 v4（1.2.0 WorkBuddy 联网搜索）。

## 1. 总体架构

```text
┌──────────────────────────────────────────────────────────────────────────┐
│ MainWindow（单窗口，QStackedWidget 三视图：授课主页 / 设置 / 关于与诊断）   │
│  HomeView（主页）                           SettingsView       AboutView  │
│  ├─ 左侧边栏：工作区 / 会话 / 工作区文件      （七组设置）       （状态+    │
│  ├─ 顶部：提示条 / 标题 / 模型下拉 / 积分胶囊                  一键自检）  │
│  ├─ 中部：Markdown 回答区 + 内联「来源：」区                              │
│  ├─ 状态行：识别中/思考中/正在生成/停止（真实耗时）                        │
│  └─ 底部 composer：输入框 / 说话 / 发送 / 停止 / 复制 / 新对话 / 上课模式  │
│  WorkBuddyLoginDialog（非模态；主页积分弹层与设置页两个入口共用，仅 CN）   │
└───────────────┬──────────────────────────────────────────────────────────┘
                │ Qt 信号/槽（UI 线程）
┌───────────────▼──────────────────────────────────────────────────────────┐
│ Workers（QThread 后台线程）                                               │
│  ChatWorker / SearchWorker / ASRWorker（既有）                            │
│  WorkBuddyChatWorker / WorkBuddyCatalogWorker / WorkBuddyCreditsWorker    │
│  WorkBuddyOAuthStartWorker / WorkBuddyOAuthPollWorker（v1.1.0 扫码登录）  │
│  SearchWorker（v1.2.0 接收 workbuddy_config / storage_root）               │
└───────────────┬──────────────────────────────────────────────────────────┘
┌───────────────▼──────────────────────────────────────────────────────────┐
│ app/core                                                                  │
│  config.py  paths.py  security.py  logging_setup.py  errors.py           │
│  llm.py（OpenAI 兼容流式+超时状态机）  workbuddy.py（原生反代）            │
│  search.py  asr.py  workspaces.py  diagnostics.py  markdown_render.py    │
└───────────────┬──────────────────────────────────────────────────────────┘
                │ 仅 127.0.0.1（mock/测试）或用户配置的上游 HTTPS
                │ （含 WorkBuddy 聊天与 /agenttool/v1/search 快路径搜索）
┌───────────────▼──────────────────────────────────────────────────────────┐
│ 本地存储（默认 D:\TeacherAgent）                                          │
│  config.json  logs/  workspaces.json  conversations/<ws>/<conv>.json     │
│  workbuddy_accounts.json（DPAPI；source=vault/copy/oauth）  workbuddy_device.json │
│  cache/workbuddy_catalog_<region>.json  models/vosk-model-small-cn-0.22   │
└──────────────────────────────────────────────────────────────────────────┘
```

核心原则：

- **单进程、单窗口**：PySide6（Qt 6）主窗口 + `QStackedWidget` 切换三视图；无独立对话窗口、无托盘常驻。
- **网络与磁盘不阻塞 UI**：LLM、搜索、ASR、WorkBuddy 目录/积分/生成均在后台 `QThread` worker 执行，通过信号回传增量。
- **离线优先 / 可降级**：默认 WorkBuddy 原生通道使用本机 vault 导入账号，v1.1.0 起也可用 CN 扫码登录或账号 JSON 添加账号；无网络/无账号/无搜索给出可读提示与降级路径，不崩溃。
- **数据不出本机**：无遥测；密钥与账号 token 仅本机 DPAPI 密文。

## 2. 视图结构与上课模式

| 视图 | 类 | 职责 |
| --- | --- | --- |
| 授课主页 | `HomeView`（`app/ui/home_view.py`） | 边栏、提示条、模型下拉、积分胶囊、回答区、内联来源、状态行、composer、附件勾选 |
| 设置 | `SettingsView`（`app/ui/settings_view.py`） | 七组设置，保存即时生效；导入/导出配置；WorkBuddy 账号管理 |
| 关于与诊断 | `AboutView`（`app/ui/about_view.py`） | 版本、路径、模型来源与账号数、6 项自检、复制报告、打开数据目录 |
| 主窗口 | `MainWindow`（`app/ui/main_window.py`） | 三视图切换、F11/Esc 上课模式、全局快捷键 |
| 扫码登录对话框 | `WorkBuddyLoginDialog`（`app/ui/oauth_dialog.py`） | 非模态；二维码（segno）、只读登录链接、复制/浏览器打开、重新生成、取消；信号 `accountAdded(object)` |
| 控件 | `agent_widgets`（`app/ui/agent_widgets.py`） | 积分胶囊、`CreditsPopover`（含「扫码登录」按钮）、`AccountRow`、模型/账号文案格式化 |

- **上课模式**：字号 ≥24px、高对比；隐藏左侧边栏、风险横幅 / 回退徽标、积分胶囊、模型下拉等非授课控件；保留回答区、输入框、核心按钮。F11 切换、Esc 退出；面向 1920x1080 触摸屏。
- **提供商提示条**：`provider=="workbuddy"` 且非上课模式时显示风险横幅（"WorkBuddy 为非官方接入，存在上游收紧/账号封禁风险；仅供个人学习。积分为只读提示。"）；`provider=="openai"` 时显示回退徽标（"OpenAI 兼容回退模式（设置中可切换 WorkBuddy 接入）"），模型下拉仅显示"OpenAI 兼容：{model}（回退）"并禁用。
- **来源显示**：回答区以 Markdown 渲染，来源以内联「来源：」区（标题、来源名、URL、摘要）显示在回答下方；旧 `sourcesBrowser` 独立来源浏览器已隐藏（对象保留仅为兼容旧测试）。
- **扫码登录入口（v1.1.0）**：设置页 WorkBuddy 组「扫码登录 / 添加账号」（`wbLoginButton`）与主页积分弹层「扫码登录」（`creditsLoginButton`）共用 `WorkBuddyLoginDialog`。两入口互斥：Home/Settings 各自发出 `loginDialogOpened` 时对方关闭自己的登录框；`MainWindow` 在切页（`_set_page`，含主页/设置/关于/上课模式）与窗口关闭（`closeEvent`）时关闭活动登录框。Home 扫码成功后发 `workbuddyAccountLoggedIn(region, account_id)`，`MainWindow` 连到 `SettingsView.sync_workbuddy_account(region, account_id)`（只同步 WorkBuddy 下拉/选中，不覆盖未保存草稿）。成功只写 `region="cn"` 与 `account_id` 并保存，**不改 `provider`**。两个入口在区域非 `cn` 时只显示提示、不弹窗、不发 OAuth 请求。

## 3. 线程与 Worker 模型

UI 线程负责 QWidget 交互；阻塞操作放入 `app/ui/workers.py` 的 `QThread` 子类。新增 WorkBuddy worker 均接受 `generation` 用于丢弃过期结果：

| 类 | 构造 | 信号 |
| --- | --- | --- |
| `WorkBuddyChatWorker` | `(generation, storage_root: Path, wb_config, llm_config, messages, *, region="", account_id="", model="", parent=None)` | `first_token(int)`、`delta(int, str)`、`result_ready(int, object)`、`error_ready(int, object)` |
| `WorkBuddyCatalogWorker` | `(generation, storage_root, wb_config, llm_config, region="", account_id="", force=False, parent=None)` | `result_ready(int, object)`、`error_ready(int, object)` |
| `WorkBuddyCreditsWorker` | `(generation, storage_root, wb_config, llm_config, region="", account_ids=None, parent=None)` | `result_ready(int, object)`、`error_ready(int, object)` |
| `WorkBuddyOAuthStartWorker` | `(timeout: float = 30.0, parent=None)`；`_run` 调 `oauth_start()` | `started_ready(object)`（`WorkBuddyOAuthStart`）、`error_ready(object)`（失败包装为 code=`oauth_start_failed`） |
| `WorkBuddyOAuthPollWorker` | `(storage_root, login_id, expires_at_ms, poll_interval=2.0, request_timeout=15.0, parent=None)`；`cancel()` 置停止事件 | `completed(object)`（`WorkBuddyOAuthPoll`）、`waiting(int elapsed)`、`transient_error(str)`、`failed(str)` |

- 取消：`_WorkBuddyCancelHandle` 置位后流式读取尽快退出并保留已生成内容。
- 扫码登录轮询：`WorkBuddyOAuthPollWorker` 在 UI 线程之外约每 2 秒调 `oauth_poll`；本地过期直接 `failed`；可重试网络错误发 `transient_error` 后继续；非可重试错误 `failed`；成功发 `completed` 并退出；`finally` 中未成功则调用 `oauth_cancel(login_id)`。对话框仅接受当前 sender 为当前 worker 的信号（`sender() is None` 拒绝），关闭/重新生成时停止旧 worker，迟到信号不写入配置。
- `generation`：每次新提问/切换会话自增，worker 结果与当前 generation 不匹配时丢弃，避免串台。
- 搜索 worker（v1.2.0）：`SearchWorker(generation, config, api_key, question, parent=None, *, workbuddy_config=None, storage_root=None)`，信号 `outcome_ready(int, object)`、`failed(int, str)`；构造时深拷贝配置与 WorkBuddy 配置并规范 `storage_root`。`HomeView` 在 `provider=="workbuddy"` 时传入当前 WorkBuddy 配置与存储根目录。
- 生命周期：切换上下文（工作区/会话/模型来源等）时 HomeView 取消 LLM、搜索、目录、积分 worker 并清空属性引用；关闭窗口时额外取消 `_workers` 中所有存活且未取消的孤儿 worker（`_WorkerBase.is_cancelled()`），并按预算 join。目录/积分/搜索为协作式取消（在下一检查点或请求超时生效）；`DiagnosticWorker` 仍不可取消（低影响）。

## 4. 双层 LLM 通道与超时状态机

### 4.1 路径选择

- `config.workbuddy.provider`（`"workbuddy"` 默认 / `"openai"` 回退）决定主页「发送」走哪条路径：
  - `workbuddy` → `WorkBuddyChatWorker` → `workbuddy.stream_chat(...)` → `POST <base>/v2/chat/completions`（SSE）。
  - `openai` → 既有 `ChatWorker` → `llm.stream_chat(...)` → `POST <base_url>/chat/completions`（OpenAI 兼容 SSE）。
- 自检同样按 provider 语义：`workbuddy.quick_check` 在 provider 非 workbuddy 时返回 warn「当前使用 OpenAI 兼容回退通道」。

### 4.2 OpenAI 兼容状态机（`app/core/llm.py`）

- 首 token 超时 `first_token_timeout=8.0s`、总超时 `total_timeout=40.0s`（可调，校验 5–180s）。
- 首 token 前超时或网络错误：自动重试 1 次。
- 已生成部分内容后超时：保留部分内容并提示可「继续」（续写提示 "请接着上面未完成的回答继续输出，不要重复已经给出的内容。"）。
- 完全无响应：返回可读错误，界面显示「重试」与「设置」。
- 停止：取消读取，保留已输出内容，状态显示「已停止」。

### 4.3 WorkBuddy 流式状态机（`app/core/workbuddy.py: stream_chat`）

- 最多 2 次尝试（重试 1 次）；每次超时 `_DEFAULT_TIMEOUT=8.0s`（取首 token 超时与 8s 较小值），总预算由 `deadline_seconds` 控制。
- 请求前 `_make_session`：token 已到期/临近到期（提前 `_EXPIRY_SKEW_SECONDS=60s`）则预刷新，消耗刷新预算 1 次；401/403 时若仍有刷新预算且存在 `refresh_token`，刷新一次后重试。
- 流结束：收到 `finish_reason` 后再宽限 `_FINISH_GRACE_SECONDS=0.75s` 读取尾部（usage 等）后结束。
- 错误映射 `_map_error(status, code, message)`：
  - 业务码 `14018` 或 HTTP 402 → `LLMError(code="credits_exhausted", retryable=False)`（不重试）；
  - `14003` → `code="model_busy", retryable=True`；
  - `11140` → `code="content_policy", retryable=False`；
  - `11133` → `code="invalid_request", retryable=False`；
  - 401/403 → `code="workbuddy_auth", retryable=False`；404 → `http_404`；408 → `http_408` 可重试；429 → `http_429` 可重试；5xx → `http_<status>` 可重试；其他 4xx 不重试；其余 → `workbuddy_error`。
- 部分内容超时/网络错误 → `partial_timeout_result`（保留文本，`timed_out=True`），可「继续」；无内容 → `LLMError(code="timeout_no_content")`。
- 结果 `WorkBuddyChatResult`：`text`、`finish_reason`、`timed_out`、`first_token_seconds`、`elapsed_seconds`、`attempts`、`cancelled`、`reasoning_text`、`usage_credit`、`usage`、`model`、`wrote_back_vault`。

## 5. WorkBuddy 原生反代数据流

```text
设置页 Vault 目录（默认 D:/dsh/workbuddy-vault）
      │ 导入（只读解析 cn/global 子目录）
      ▼
<数据目录>/workbuddy_accounts.json   ← DPAPI 密文（secret）+ 账号元信息
      │ list_accounts(storage_root, vault_dir, auto_import=True)
      ▼
账号存储（不再依赖 vault；vault 仅在 token 刷新且 CAS 通过时回写）
      ├─ fetch_catalog(...) → GET /v3/config（CLI UA/App UA）或 /v2/enterprises/personal/models
      │      → 缓存 <数据目录>/cache/workbuddy_catalog_<region>.json
      │      → list[WorkBuddyModel]（is_free、credit_multiplier、promo_label）
      ├─ fetch_credits(...) → POST /v2/billing/meter/get-user-resource（个人）
      │      → WorkBuddyCredits（total、packages、expiring/resetting 金额与时间）；只读
      └─ stream_chat(...) → POST /v2/chat/completions（SSE）
             ├─ 首 token/增量/usage 回调 → WorkBuddyChatWorker → HomeView
             ├─ usage.credit → 本轮消耗积分（更新胶囊/会话记录）
             └─ 401/403 → /v2/plugin/auth/token/refresh →（CAS）回写 vault auth → 重试
```

### 5.1 端点与常量

| 项 | CN | Global |
| --- | --- | --- |
| 对话基址 | `https://copilot.tencent.com` | `https://www.workbuddy.ai` |
| 目录/计费基址 | `https://www.codebuddy.cn` | `https://www.workbuddy.ai` |
| 配置路径 | `/v3/config` | `/v3/config` |
| 个人模型目录 | `/v2/enterprises/personal/models` | 同左 |
| 对话 | `/v2/chat/completions` | 同左 |
| 联网搜索（v1.2.0） | `/agenttool/v1/search`（基址 `https://copilot.tencent.com`） | 同路径 `/agenttool/v1/search`（基址 `https://www.workbuddy.ai`） |
| Token 刷新 | `/v2/plugin/auth/token/refresh` | 同左 |
| 计费 | `/v2/billing/meter/get-user-resource` | 同左 |
| 扫码登录 | `POST /v2/plugin/auth/state?platform=workbuddy`、`GET /v2/plugin/auth/token?state=...`、资料 `/v2/plugin/account`（回退旧 `/v2/plugin/login/account`），基址 `https://www.codebuddy.cn` | 不支持（Global 不弹窗、不发 OAuth 请求） |

- 用户代理常量：`PRODUCT_UA="WorkBuddy/5.8.3 WorkBuddy/5.8.3 CLI/2.161.0"`、`CLIENT_UA="CLI/2.63.2 CodeBuddy/2.63.2"`、`APP_CHANNEL_UA="WorkBuddy/5.8.3"`、`APP_VERSION="5.8.3"`。
- 设备标识：`<数据目录>/workbuddy_device.json` 保存随机 `salt`（64 位十六进制）与 `conversation_id`（UUID）；`_derive_device_id(salt, purpose, uid) = sha256(_DEVICE_ID_NAMESPACE + "\0" + salt + "\0" + purpose + "\0" + uid)[:36]`，`_DEVICE_ID_NAMESPACE="dsh-connect-workbuddy/device/v1"`。
- 目录解析：忽略 `disabled`、缺 `id`、非法 token 上限的模型；重复 id 取首个；免费判定 `creditMultiplier == 0.0`（缺失为 `None`，**不等于**免费）；`_parse_credit_multiplier` 先匹配 `x<数字>`（仅 ASCII x/X），再取 `creditMultiplier`；`promo_label` 来自 `modelPromotions`/`modelTiers` 的 badge 文案（按 priority）；Global 合并两份 UA 目录取并集；CN 优先 `/v3/config`，失败回退 `/v2/enterprises/personal/models`；按 agents 中 `name=="cli"` 的模型顺序排序。
- 积分解析（`_parse_credits_data`）：从 `data.Response.Data.Accounts` 读取；`CapacityUnit` 非 credits 的跳过；无 `CapacityUnit` 且 `SubProductCode` 含 `resource_points` 的跳过；`CapacityType==4` 为月套餐（`refresh_at = CycleEndTime + 1000ms`）；其余为到期套餐（`ExpiredTime`/`CycleEndTime`）；余额取 `CycleCapacityRemain`/`Precise` 优先，尺寸取 `CycleCapacitySize`/`CapacitySize`；3 天内到期（`_EXPIRING_SOON_MS=259,200,000`）计入 `expiring_soon/expiring_amount`，3 天内重置的月套餐计入 `resetting_soon/resetting_amount`；个人查询窗口 `_BILLING_RANGE_MS=37 天`，单次响应体上限 `_MAX_META_BODY=4MB`。
- 企业账号：`enterprise_id` 账号积分查询返回 `LLMError(code="workbuddy_enterprise_unsupported")`；企业 usage 只读解析支持有限。
- 风险与边界：不内置签到/换号/账号池/生图/生视频/CLI；协议来源与 MIT 归属见 `THIRD_PARTY_NOTICES.md` §1.1（参考 dsh-connect-workbuddy 5.41.0 重写）。

### 5.2 账号库与刷新回写

- `WorkBuddyAccountStore(storage_root)` 管理 `<数据目录>/workbuddy_accounts.json`：`{version:1, accounts:[{region, account_id, uid, nickname, display_name, domain, vault_path, source, secret}]}`，`secret` 为 DPAPI 密文（`dpapi:v1:` 前缀）。`source`/`vault_path` 只对本机 vault 导入的账号有意义（`source="vault"`）；其它来源强制 `source="copy"`、`vault_path=""`。
- 导入：`import_vault_accounts(storage_root, vault_dir)` 读取 vault 的 `cn`/`global` 子目录并保留本地 vault 绑定；`import_account_file(storage_root, file_path)` 支持 accounts bundle、列表或单账号对象；`import_accounts_payload(storage_root, payload)` 用于加密导出包导入，先 `validate_accounts_payload`。后两者**强制游离化**：忽略导入载荷中的 `source`/`vault_path`，一律 `source="copy"`、`vault_path=""`，合并同 key 时也不会继承旧 vault 绑定。
- 导出：`export_accounts_payload(storage_root)` 返回含明文 `auth` 的 JSON，仅用于加密导出载荷（带口令导出）；字段不含本机专属的 `vault_path`/`source`。无口令导出不包含该段。
- 刷新回写：`_refresh_session` → `POST /v2/plugin/auth/token/refresh`。仅当 `source=="vault"` 且 `vault_path` 非空才读取 vault；读取磁盘 JSON 后按父目录（cn/global）推断 region 并校验 region、account_id、双方均非空时的 uid 一致。身份一致且磁盘 `refreshToken` 等于刷新前的值时，`_write_vault_update(path, raw_document, new_auth, now_ms)`（CAS）原子写入 `auth` 与 `refreshedAtMs` 并返回 `True`（`session.wrote_back_vault=True`）；若 vault 已被其它进程更新则采用磁盘较新令牌不回写；身份不一致则记录警告（不含 token）、跳过采用与写回，并把遗留记录降级为 `source="copy"`、清空 `vault_path`。刷新结果始终保存到 DPAPI 账号副本。
- 账号选择：`_select_account` 按 region + `account_id`（空 = 自动选择该区域第一个可用账号）。

### 5.3 扫码登录（v1.1.0，仅国内 CN）

```text
设置页「扫码登录 / 添加账号」  或  主页积分弹层「扫码登录」（仅 region == cn）
      │  WorkBuddyLoginDialog（非模态，wbLoginDialog；10 分钟会话）
      ├─ WorkBuddyOAuthStartWorker → oauth_start(timeout=30) → POST /v2/plugin/auth/state?platform=workbuddy（body {}）
      │      → WorkBuddyOAuthStart(login_id, auth_url, expires_at_ms, expires_in=600, region="cn")
      │      → segno.make(auth_url, error="m") → PNG → 二维码；只读登录链接；复制/在浏览器打开仅点击时发生
      ├─ WorkBuddyOAuthPollWorker（约每 2s）→ oauth_poll(storage_root, login_id, timeout=15)
      │      → GET /v2/plugin/auth/token?state=<state>；pending 继续；瞬态网络错误重试
      │      → 成功：GET /v2/plugin/account → 回退 /v2/plugin/login/account → 回退解析 JWT 身份
      │      → 保存账号：source="oauth"、vault_path=""、DPAPI 写入 workbuddy_accounts.json
      └─ accountAdded(object) → Home/Settings 选中并保存 region="cn" + account_id（不改 provider）
             → Home 成功另发 workbuddyAccountLoggedIn(region, account_id) → SettingsView.sync_workbuddy_account
             → 约 800ms 后对话框自动关闭
```

- 核心 API：`WorkBuddyOAuthStart(login_id, auth_url, expires_at_ms, expires_in, region="cn")`、`WorkBuddyOAuthPoll(done, account_id="", account_name="", account=None)`、`oauth_start(*, timeout=30.0)`、`oauth_poll(storage_root, login_id, *, timeout=15.0)`、`oauth_cancel(login_id) -> bool`。路径常量：`OAUTH_AUTH_STATE_PATH="/v2/plugin/auth/state"`、`OAUTH_AUTH_TOKEN_PATH="/v2/plugin/auth/token"`、`OAUTH_ACCOUNT_PATH="/v2/plugin/account"`、`OAUTH_LEGACY_ACCOUNT_PATH="/v2/plugin/login/account"`；会话存于进程内 `_OAUTH_SESSIONS`（`_OAUTH_EXPIRES_IN=600`，`_OAUTH_LOCK` 保护）。
- 身份与 ID：资料依次取 uin/uid/nickname（JWT payload 的 sub/nickname/uin/preferred_username 兜底）；`stable` 依次取 uin、uid、nickname，否则 `"unknown"`；`account_id = sha256(("workbuddy\\0" + stable).encode()).hexdigest()[:24]`；资料无 uid（JWT 也无身份）抛 `LLMError(code="oauth_identity")` 可读错误，不保存账号。同 `(region, account_id)` 替换旧条目。
- URL 校验（`_oauth_validate_auth_url(auth_url, state)`）：拒绝空白/控制字符、非 http(s)、无 host、userinfo、非法端口；非 loopback 生产环境要求 https 且 host 为 `codebuddy.cn` 或 `*.codebuddy.cn`（或与 `CN_BILLING_BASE` 的非 loopback https 主机相同/子域）；仅当 `CN_BILLING_BASE` 为 loopback（测试/验收）时允许 loopback http/https；查询参数 `state` 必须与返回的 state 精确一致。UI 侧 `_is_http_url` 同样校验后才启用「在浏览器打开」；http 仅允许 `127.0.0.1`/`localhost`/`::1`。
- 轮询语义：会话不存在/过期/已取消 → `LLMError("登录二维码已过期或已取消，请重新开始。", code="oauth_expired")`；网络异常、429、>=500 → `LLMError(code="network", retryable=True)`（对话框保持二维码并提示重试）；其余非 2xx、非 JSON、code 非 0/200、缺 accessToken 等 → `WorkBuddyOAuthPoll(done=False)` 不抛错、不消费会话（允许待扫码、后续成功或取消）；成功才弹出/消费会话。
- 隐私与错误脱敏：`oauth_start` 非 2xx 不拼接上游 detail，envelope 非 0/200 只给固定文案与错误码；日志与错误不输出 `auth_url`/state/token/账号凭据；不自动复制链接；dialog 状态仅显示等待秒数、约剩余分钟与通用网络异常。
- 刷新与回写：`oauth`/`copy` 账号的 token 刷新只更新 DPAPI 副本并保留 `source`，不读写任何 vault；仅 `source="vault"` 账号按 §5.2 的 CAS 规则回写。导出配置（带口令）会包含所有账号，但不含 `source`/`vault_path`，导入后统一 `source="copy"`。
- vault 空语义（`config.py`）：`workbuddy.vault_dir` 默认 `D:/dsh/workbuddy-vault`；字段缺失或 JSON `null` 回默认；显式空串 `""` 被保留，表示禁用 vault 自动/手动导入，仅使用 DPAPI 账号（扫码/JSON 导入）。设置页保存不再强制填写 vault；空 vault 下账号下拉仍列出 DPAPI 账号并可选中保存；手动点「从 vault 导入账号」时仍提示先填写 vault 目录。

## 6. 工作区、会话与附件数据流

```text
用户选工作区文件夹 ──► WorkspaceStore.create_workspace(name, folder_path)
                         └─ 写 <数据目录>/workspaces.json（version 1）
边栏文件列表 ──► list_workspace_files(folder, limit=200)
                 ├─ 递归深度 ≤2；跳过隐藏项、忽略目录/文件（thumbs.db/desktop.ini/.ds_store）、符号链接/junction
                 └─ 可读类型：36 种文本 + docx/pptx/xlsx（PDF 提示不支持）
勾选附件 ──► extract_attachment(folder, rel_path, max_chars=8000)
             └─ 文本 ≤5MB；OOXML 以 zipfile+xml 轻量解析（≤20MB；zip 成员/总大小上限）
提问 ──► build_context_block(attachments, total_limit=16000)
         └─ 头部「【工作区附件资料（仅供本次提问参考，非用户正文）】」+ 截断提示
发往模型 ──► _build_messages / api_content：仅当前 user 消息拼接附件上下文块
界面与持久化 ──► 保留原问题文本 + 附件名（不显示附件全文）
会话 ──► save_conversation → <数据目录>/conversations/<workspace_id>/<conversation_id>.json
            （消息、来源、usage_credit、model）；重开窗口 load_conversation 恢复
无工作区 ──► 仍可聊天不持久化；文件夹缺失 ──► 提示但仍可聊天
```

- 常量：`_REGISTRY_VERSION=1`、`workspaces.json`、`conversations`、`DEFAULT_CONVERSATION_TITLE="新对话"`、`ENGINEERING_LIST_MAX_SUBDIR_DEPTH=2`、`_TEXT_MAX_BYTES=5MB`、`_OOXML_MAX_BYTES=20MB`、`_ZIP_MEMBER_MAX_BYTES=50MB`、`_ZIP_TOTAL_MAX_BYTES=80MB`、`_XLSX_MAX_SHEETS=30`、`_XLSX_MAX_CELLS=50000`、`_PREVIEW_MAX_CHARS=80`、`_CONTEXT_HEADER="【工作区附件资料（仅供本次提问参考，非用户正文）】"`、`_CONTEXT_TRUNCATED_NOTICE="[附件内容因长度限制已截断]"`、`_PDF_UNSUPPORTED_MESSAGE="PDF 暂不支持，请转换为 txt/docx 或直接粘贴文本"`。
## 7. 搜索、来源与渲染

- `search.py` 的 `_PROVIDERS`：`none` / `workbuddy`（v1.2.0 新增，默认值）/ `tavily` / `bocha` / `searxng` / MediaWiki `wikipedia`。设置页顺序为关闭（仅显示未核实搜索入口）、WorkBuddy（复用 WorkBuddy 账号）、Tavily、博查（Bocha）、SearXNG、维基百科；仅 Tavily/博查需要 API Key。
- **WorkBuddy 快路径（v1.2.0）**：`workbuddy.web_search(storage_root, wb_config, query, *, max_results=4, timeout=8.0)` 只向 `{chatBase}/agenttool/v1/search` 发一次 POST（CN 基址 `https://copilot.tencent.com`，Global 基址 `https://www.workbuddy.ai`；沿既有 `_chat_base`），请求体 `{"query", "max_results"}`，仅带 `Accept`、`Content-Type`、`Authorization: Bearer` 三个头。不调用 `agentic_search`、不做 agentic 综述、不抓取网页全文、不读写 `workbuddy_device.json`，也不写目录缓存/积分/聊天记录。账号复用 `workbuddy.region` 与 `account_id`（空 = 该区第一个可用账号），与模型供应商选择相互独立（OpenAI 回退模型可同时使用 WorkBuddy 搜索）。
- **会话失效与刷新**：HTTP 401、非 2xx 响应原文含 `12153` / `Offline user session not found`，或 2xx 已解析信封 `code == 12153` / 信封级 `msg`/`message`/`detail`/`error.message`/`error.msg` 含这些标记时判定失效；2xx 正常 `results` 的标题/摘要含这些字符串不会误判。失效且存在 `refresh_token`、预算允许时刷新令牌一次并重试搜索一次（最多 search → refresh → search）；第二次仍失效返回 `workbuddy_auth`，固定文案「WorkBuddy 登录会话已失效，请重新扫码登录或导入账号。」，不重试。
- **刷新失败脱敏与重试边界**：刷新错误不把上游消息、detail 或原始异常文本带入异常、UI notice 或日志。搜索层映射为固定原因：刷新 429 →「WorkBuddy 搜索请求过于频繁」、`model_busy` →「WorkBuddy 搜索服务繁忙」、其余刷新失败 →「WorkBuddy 搜索请求失败」，全部不可重试（不再触发外层整轮重试）。直接搜索的 429 / `model_busy` / 网络失败仍可自动重试一次（最多 2 次尝试）；14018 / HTTP 402 为积分不足不可重试；401/403、无账号、账号不存在、登录失效均不可重试。
- **总超时预算**：`search.timeout`（1–60 秒，默认 8.0）是整次 `SearchOutcome` 的预算；`web_search` 内共享单调时钟 deadline 贯穿会话/预刷新、首次搜索、刷新与重试；剩余预算耗尽返回 `workbuddy_search_timeout`（不可重试），固定文案「WorkBuddy 搜索请求超时，请稍后重试。」，search 层原因「WorkBuddy 搜索请求超时」，无外层再试。实现含 `_SEARCH_CLOCK_TOLERANCE = 0.02` 秒计时容差（总超时最多多约 20ms）。
- **结果过滤**：`workbuddy._search_valid_url` 与 `search._parse_source_url`（`_normalize_sources` 统一使用，对所有 provider 生效）仅接受 `http(s)`、host 非空、端口合法的 URL；拒绝 userinfo（username/password 或 netloc 含 `@`）、任意空白、C0（`ord < 0x20`）、DEL（`0x7f`）与 C1（`0x80–0x9f`）控制字符；保留中文路径，URL 去重，标题/摘要去空白，`max_results` 截断与既有 host 排序。来源仅 `http(s)` 可点击，`file:`/`javascript:` 等被拒绝；由系统浏览器打开。
- **失败回退**：无真实结果或搜索失败时回退为 1 条未核实百度百科搜索入口，notice「联网搜索不可用或没有结果（{原因}），以下为搜索入口，未核实条目。」；有真实结果但无百度百科时追加未核实百科入口与既有 `_BAIKE_NOTICE`。入口标注「搜索入口，未核实条目」，界面徽标「未核实」。`none` 且无搜索 Key 时不发外部请求（自检搜索项为 skip）。
- **配置与迁移（v1.2.0）**：`SearchConfig.provider` 默认 `"workbuddy"`（新配置）。仅 `ConfigManager.load()` 在已保存配置 `provider == "none"` 且 `workbuddy.has_available_accounts(root, vault_dir)` 为真（只读检查，不导入 vault、不写账号库、不联网）时自动迁移为 `workbuddy` 并 best-effort 保存（保存失败仅 warning）；显式 `wikipedia`/`tavily`/`bocha`/`searxng` 保持不变。`from_dict`/导入/导出不迁移；`sanitize` 非法值回退 `none`。缺根或缺 `wb_config` 时诊断固定原因「未配置 WorkBuddy 数据目录」。
- **设置与自检（v1.2.0）**：选中 WorkBuddy 时显示 `searchWorkBuddyHintLabel`（复用 WorkBuddy 分组区域与当前账号、无需 API Key、失败回退未核实百科入口），隐藏 Base URL 行并禁用 Key 字段，保存清空 `base_url`。关于页摘要显示「联网搜索：WorkBuddy（复用上述账号）」；诊断第 6 项以 `search_sources(..., workbuddy_config=config.workbuddy, storage_root=...)` 实际执行，回退/无真实结果给 warn，异常/超时给 fail。
- 渲染：`markdown_render.py` 用 Markdown + Pygments 生成 HTML，在回答区 QTextBrowser 内展示；内联来源区附在回答后。
- `search.py`：provider 枚举含 `none` / `workbuddy`（新配置默认）/ `tavily` / `bocha` / `searxng` / MediaWiki `wikipedia`；搜索失败或无结果时回退为 1 条百度百科搜索入口，标注「搜索入口，未核实条目」，界面徽标「未核实」。
- 来源项：标题 / 来源名 / URL / 摘要（有抓取时）；仅 `http(s)` 可点击，`file:`/`javascript:` 等被拒绝；由系统浏览器打开。
- `provider == "none"` 或缺少必需 Key/地址（Tavily/博查 Key、SearXNG Base URL）时不发外部请求，回退未核实百科搜索入口（自检搜索项在 `none` 时 skip；WorkBuddy 搜索无需 API Key）。

## 8. 存储、配置与安全

### 8.1 数据目录

- 默认 `D:\TeacherAgent`；启动时 `bootstrap_storage` 解析可用可写目录（默认目录 → 配置指针/回退），`StoragePaths` 提供 `root`、`config_file`、`logs_dir` 等。
- 更改存储路径：校验新目录可写 → 复制旧配置 → 写入路径指针；不移动离线模型（模型路径为配置项）。

### 8.2 安全

- **DPAPI**（`security.py`，`ctypes` 调用 `crypt32` 的 `CryptProtectData/CryptUnprotectData`）：密文前缀 `dpapi:v1:`，绑定 Windows 当前用户；换用户/换机器不可解密。
- **导出加密**：带口令导出使用 AES-256-GCM（`_EXPORT_ALG="AES-256-GCM"`），PBKDF2-SHA256（`_EXPORT_KDF="PBKDF2-SHA256"`，`_EXPORT_ITERATIONS=600000`）；载荷含 `alg`/`kdf`/`iterations`，解密时迭代次数限制在 1..5,000,000。
- 导出结构（`config.export_config(target, passphrase=None)`）：`{format:"teacher-helper-config", version:1, exported_at, config, secrets?}`；无口令**没有** `secrets` 段（不含密钥与 WorkBuddy 账号）；有口令时 `secrets` 含 `llm`/`search`/`asr_online` 密文与 `workbuddy_accounts`（账号 bundle JSON 再整体加密）。
- 导入（`config.import_config(source, passphrase=None)`）：校验格式/版本/结构；有 `secrets` 时必须提供口令，解密失败「导出密码错误或文件已损坏」；`workbuddy_accounts` 解密后校验 JSON/bundle（`validate_accounts_payload`，错误码 `import_invalid_workbuddy_accounts`）再替换账号库（账号强制游离化：`source="copy"`、`vault_path=""`，不绑定外部 vault）；写回配置时所有 secret 重新 DPAPI `protect`（不信任导入文件里的 DPAPI 字段）。`ConfigManager.export_has_secrets(source)` 判断导出文件是否需要口令。
- 日志不落密钥/token；WorkBuddy token 仅在内存与 DPAPI 密文中出现；无遥测。
- 联网搜索安全（v1.2.0）：WorkBuddy 搜索只复用 DPAPI 账号库中的凭据，不把令牌写入日志/UI；刷新失败原因经过固定文案脱敏；来源 URL 经两处统一过滤拒绝 userinfo、空白与控制字符；总超时预算避免外部请求拖住 UI。
- OAuth 安全边界（v1.1.0）：登录链接/state 不写日志、不回显在错误里；二维码链接只在用户点击时复制或交给系统浏览器打开（`QDesktopServices.openUrl`，先经 http/https 校验）；对话框信号按当前 worker sender 校验，关闭/切页/窗口关闭停止轮询并 `oauth_cancel`；成功后只写本机 DPAPI 账号库与配置中的 region/account_id。

## 9. 模块职责

| 模块 | 职责 |
| --- | --- |
| `app/__init__.py` | `__version__="1.2.0"`、`APP_NAME`、`APP_DISPLAY_NAME` |
| `app/core/errors.py` | `AppError` 及子类（`LLMError`、`ConfigError`、`WorkspaceError`、`AttachmentError`） |
| `app/core/paths.py` | 默认数据目录、`bootstrap_storage`、`StoragePaths` |
| `app/core/security.py` | DPAPI 加解密、导出口令加密/解密 |
| `app/core/config.py` | 配置 dataclass、范围校验、加载/保存、导入/导出 |
| `app/core/logging_setup.py` | 日志目录与轮转（脱敏） |
| `app/core/llm.py` | OpenAI 兼容流式对话、超时/重试/取消 |
| `app/core/workbuddy.py` | WorkBuddy 账号库（vault/copy/oauth）/目录/积分/SSE 对话/刷新/诊断/OAuth 扫码登录（start/poll/cancel、URL 校验）/v1.2.0 快路径联网搜索（`SEARCH_PATH`、`web_search`、`has_available_accounts`、URL 校验） |
| `app/core/workspaces.py` | 工作区、会话持久化、文件列举、附件提取、上下文块 |
| `app/core/search.py` | 搜索 provider（含 v1.2.0 `workbuddy`）、抓取、来源整理、百度百科回退；`search_sources` 接受 `workbuddy_config` / `storage_root` |
| `app/core/asr.py` | Vosk 离线识别、在线 Whisper 兼容识别、降级 |
| `app/core/diagnostics.py` | 6 项自检与报告格式化 |
| `app/core/markdown_render.py` | Markdown → HTML（含 Pygments） |
| `app/ui/workers.py` | QThread worker（含 3 个 WorkBuddy worker、2 个 OAuth 扫码 worker；v1.2.0 `SearchWorker` 支持 WorkBuddy 配置/存储根目录） |
| `app/ui/oauth_dialog.py` | `WorkBuddyLoginDialog`：二维码/链接/复制/浏览器打开/重新生成/取消，OAuth worker 生命周期与 sender 校验 |
| `app/ui/agent_widgets.py` | 积分胶囊/弹窗/账号行/模型文案工具 |
| `app/ui/home_view.py` | 主页交互与展示；积分弹层登录入口与 `workbuddyAccountLoggedIn(region, account_id)` |
| `app/ui/settings_view.py` | 七组设置；扫码登录入口、`sync_workbuddy_account(region, account_id)` |
| `app/ui/about_view.py` | 关于与诊断 |
| `app/ui/main_window.py` | 三视图切换、上课模式；登录框互斥/切页关闭、Home→Settings 账号同步 |
| `app/ui/theme.py` / `widgets.py` | 主题/字号与基础控件 |

## 10. 配置字段表（`config.py` 默认值与校验）

> 注：设置页输入控件的范围已与 `AppConfig.sanitize()` 的校验范围对齐（`max_tokens` 1–8192、`max_results` 1–4、`max_record_seconds` 1–120 等），加载/保存时仍由 `sanitize()` 钳制。

| 配置组 | 字段 | 默认值 | 校验范围 / 说明 |
| --- | --- | --- | --- |
| `llm` | `base_url` | `https://api.deepseek.com/v1` | OpenAI 兼容 Base URL（回退通道） |
| | `model` | `deepseek-chat` | |
| | `api_key_enc` | `""` | DPAPI 密文 |
| | `temperature` | `0.3` | 0–2 |
| | `max_tokens` | `1024` | 1–8192 |
| | `system_prompt` | 内置教学助手提示词（禁止输出 URL） | 文本 |
| | `first_token_timeout` | `8.0` | 秒 |
| | `total_timeout` | `40.0` | 5–180 秒 |
| | `max_history_messages` | `12` | 0–40 |
| `search` | `provider` | `workbuddy` | `none/workbuddy/tavily/bocha/searxng/wikipedia`；旧配置 `none` 且检测到可用 WorkBuddy 账号时在 `load()` 只读迁移为 `workbuddy` |
| | `api_key_enc` | `""` | DPAPI 密文 |
| | `base_url` | `""` | SearXNG 地址 |
| | `timeout` | `8.0` | 1–60 秒（WorkBuddy 搜索为整次搜索共享总预算） |
| | `max_results` | `4` | 1–4 |
| `asr` | `mode` | `offline` | `offline/online/disabled` |
| | `offline_model_path` | `models/vosk-model-small-cn-0.22` | 相对数据目录或绝对路径 |
| | `online_base_url` | `https://api.openai.com/v1` | 在线 ASR（可选） |
| | `online_model` | `whisper-1` | |
| | `online_api_key_enc` | `""` | DPAPI 密文 |
| | `silence_seconds` | `1.5` | 静音判定秒数 |
| | `max_record_seconds` | `15.0` | 最长录音秒数 |
| | `recognize_timeout` | `5.0` | 识别超时秒数 |
| `ui` | `font_scale` | `1.0` | 0.9–1.4 |
| `workbuddy` | `provider` | `workbuddy` | `workbuddy` / `openai` |
| | `vault_dir` | `D:/dsh/workbuddy-vault` | vault 目录（可选项）；字段缺失或 `null` 取默认；显式 `""` 保留 = 禁用 vault 自动导入，仅用 DPAPI 账号（扫码/JSON 导入） |
| | `region` | `cn` | `cn` / `global` |
| | `account_id` | `""` | 空 = 自动选择第一个可用账号 |
| | `model` | `""` | WorkBuddy 模型 id |
| | `reasoning_effort` | `""` | `"" / low / medium / high / max` |
| | `credits_refresh_minutes` | `5` | 1–60 |
| | `catalog_refresh_hours` | `6.0` | 1.0–24.0 |
| `workspace` | `active_workspace_id` | `""` | 当前工作区 |
| | `last_conversation_id` | `""` | 上次会话 |

> 注：具体校验 clamp 逻辑以 `app/core/config.py` 源码为准。

## 11. 依赖与许可

详见 `THIRD_PARTY_NOTICES.md`。要点：PySide6/Qt 以 LGPLv3 动态链接；Vosk 为 Apache-2.0；cryptography 为 Apache-2.0/BSD；Markdown/Pygments 为 BSD；v1.1.0 新增 **segno 1.6.6**（BSD-3-Clause，Copyright (c) 2016 - 2025, Lars Heuer；纯 Python 二维码生成，懒加载，用于扫码登录对话框，许可全文见 `THIRD_PARTY_NOTICES.md` §1.2）；PyInstaller 仅构建工具（GPLv2+ 特别例外）；WorkBuddy 协议（含 v1.2.0 快路径搜索）与扫码登录流程参考 dsh-connect-workbuddy 5.41.0（MIT，Copyright (c) 2026 LaoDing），本项目为独立 Python 重写并保留 MIT 全文。v1.2.0 不新增第三方依赖；不引入 GPL 应用代码。
