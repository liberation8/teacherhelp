# 老师授课 AI 助手（TeacherHelper）v1.2.0

Windows 教室触控一体机（希沃/联想等 1920x1080 触摸屏）上的**单窗口离线优先 AI 教学助手**：语音提问、WorkBuddy / OpenAI 兼容大模型答疑、联网来源核实、上课模式、工作区与会话附件。

> **一键部署**：双击 `scripts\一键部署.bat`，或运行 `pwsh -NoProfile -File scripts\deploy.ps1`；也可以把 `AI_DEPLOY_PROMPT.md` 整段丢给 AI 编程助手，让它自动完成部署并启动（说明见 `docs/AI_DEPLOY.md`）。

v1.2.0 新增：**WorkBuddy 联网搜索**（`search.provider="workbuddy"`，复用 WorkBuddy 分组的区域与当前账号；仅调用快路径 `POST {chatBase}/agenttool/v1/search`，不抓取网页全文、不调用 agentic 搜索/综述；无需搜索 API Key，可与 OpenAI 回退模型并用；失败回退未核实的百度百科搜索入口）。v1.1.0 已包含 **WorkBuddy CN 扫码登录**（设置页与主页积分弹层两个入口，仅国内 CN）；v1.0.0 已包含 **WorkBuddy 原生反代接入**（默认模型来源，可切回 OpenAI 兼容回退）、Agent 风格主页（边栏、模型下拉、积分胶囊与只读积分弹窗）、工作区/会话持久化与本地附件读取、上课模式。

---

## 目录

- [1. 选型结论](#1-选型结论)
- [2. 功能特性](#2-功能特性)
- [3. 目录结构](#3-目录结构)
- [4. 快速开始](#4-快速开始)
- [5. 打包](#5-打包)
- [6. 测试](#6-测试)
- [7. 验收](#7-验收)
- [8. 已知限制](#8-已知限制)
- [9. 假设与默认](#9-假设与默认)

相关文档：`docs/ARCHITECTURE.md`（架构与接口）、`docs/CONTRACTS.md`（契约，v1 历史 + v2 索引 + v3/v4 增补）、`docs/USER_GUIDE.md`（使用手册）、`docs/DEPLOYMENT.md`（部署）、`docs/AI_DEPLOY.md`（AI 一键部署）、`docs/ACCEPTANCE.md`（测试与验收证据）、`THIRD_PARTY_NOTICES.md`（第三方许可）。

> 验收与测试证据统一记录在 `docs/ACCEPTANCE.md`（2026-12-20）。本文 §6/§7 引用同一批结果；未经 `docs/ACCEPTANCE.md` 与 §8 列出的项目不声称已验证。

---

## 1. 选型结论

| 方案 | 取舍 | 结论 |
| --- | --- | --- |
| Electron / WebView | 体积大（约 100MB+）、内存高、教室机启动慢、Qt 触摸事件需自处理 | 不采用 |
| Python + PySide6（Qt 6） | 单 exe/绿色目录约 61–166MB；原生窗口与触摸控件；Python 生态（Vosk、cryptography、httpx、Markdown） | **采用** |
| 纯网页/浏览器 | 依赖浏览器权限、离线模型不可用、无法控制全屏课堂界面 | 不采用 |

关键取舍：**单窗口三视图（授课主页 / 设置 / 关于与诊断）**，不使用多窗口；无遥测、无服务器端；所有密钥用 Windows DPAPI 加密保存，导出配置用口令 AES-256-GCM。

---

## 2. 功能特性

### 2.1 双层模型通道（默认 WorkBuddy 原生反代）

- **模型来源**在设置页「WorkBuddy 反代（主页）」组选择：`WorkBuddy 反代（推荐）`（默认 `provider="workbuddy"`）或 `OpenAI 兼容（高级/回退）`（`provider="openai"`）。OpenAI 兼容的 Base URL / API Key / Model / Temperature / 最大输出 / 系统提示词配置保留，可随时切回。
- **WorkBuddy 原生反代**（`app/core/workbuddy.py`，纯 Python 实现，运行时不依赖 DSH、Node.js 或常驻服务）：
  - 区域：国内 CN（对话 `https://copilot.tencent.com`，目录/计费 `https://www.codebuddy.cn`）与全球 Global（`https://www.workbuddy.ai`，`/v3/config`）。
  - 请求：`POST /v2/chat/completions`（SSE 流式，OpenAI 风格 `delta`/`reasoning`/`usage`；`usage.credit` 为消耗积分）。
  - 账号：从 vault（默认 `D:/dsh/workbuddy-vault`）自动导入到本机 `<数据目录>/workbuddy_accounts.json`（token 仅 DPAPI 加密保存）；设备随机标识存 `<数据目录>/workbuddy_device.json`；模型目录缓存 `<数据目录>/cache/workbuddy_catalog_<region>.json`。首次请求会自动从 vault 导入（`list_accounts(auto_import=True)`），之后不再依赖原 vault 即可运行。通过「导入账号 JSON…」或带口令导出/导入得到的账号是**游离副本**（`source="copy"`、不保存 vault 路径，永不读取或回写任何 vault）。
  - **扫码登录（v1.1.0，仅 CN）**：设置页「WorkBuddy 反代（主页）」的「扫码登录 / 添加账号」或主页积分弹层的「扫码登录」打开同一个非模态对话框。显示二维码（`segno` 生成）与只读登录链接，提供「复制链接」（仅点击时写入剪贴板）、「在浏览器打开」（校验 http/https）、「重新生成二维码」「取消」；会话 10 分钟、约每 2 秒轮询，成功后约 800ms 自动关闭。仅支持国内 CN（`www.codebuddy.cn`）；区域为 Global 时两个入口只提示、不弹窗、不发 OAuth 请求。成功后账号以 `source="oauth"`（`vault_path=""`）写入 DPAPI 账号库，配置的 `workbuddy.region=cn` 与 `account_id` 被设为新账号并保存，**不改变 `workbuddy.provider`**（仍可手动切 OpenAI 回退）；Settings 与 Home 自动同步选中。两个入口互斥（同时只保留一个登录框），切页/关闭窗口会关闭活动登录框并停止轮询。OAuth 账号的 token 刷新只走 DPAPI 副本，不读写 vault。
  - **账号库来源**：`source` 取值 `vault` / `copy` / `oauth`。`vault` 来自本机 vault 导入；`copy` 来自账号 JSON 和带口令导出/导入；`oauth` 来自扫码登录。刷新时仅 `source="vault"` 的账号可能回写 vault；`copy`/`oauth` 永不读写 vault，刷新后保留原 `source`。
  - **回写边界（仅 `source="vault"`）**：仅对从本机 vault 自动/手动导入的账号（`source="vault"` 且 `vault_path` 非空）生效；`copy`/`oauth` 账号永不读写 vault。默认不写 vault；token 刷新时先校验 vault 文件的 region、account_id 与双方均非空时的 uid 一致，再比较 `refreshToken`（CAS）；仅身份一致且 CAS 通过时把新的 `auth` 字段原子回写该 vault 文件（`wrote_back_vault`/`wrote_back=True` 记录）；若 vault 已被其他程序更新则采用其较新令牌而不回写；身份不一致则跳过采用与写回，并把本机记录降级为游离副本。
  - 令牌刷新：401/403 时调用 `/v2/plugin/auth/token/refresh` 刷新一次并回写（若 CAS 通过），随后重试；刷新失败给出可读错误。
  - 积分：只读读取「个人」`/v2/billing/meter/get-user-resource`（与企业 usage 只读解析，企业账号支持有限）；**不签到、不自动换号、无账号池**。积分胶囊显示「WB CN · N / WB Global · N」，点击弹出只读积分弹窗（当前账号余额、各账号只读余额、月/赠送套餐明细、即将到期/即将重置金额与时间、风险声明、刷新按钮）。
  - 模型目录：模型下拉显示「名称 · x倍率 · 免费/活动」；`creditMultiplier == 0` 才是免费，字段缺失不等于免费；`promo` 标签来自目录促销信息；支持刷新模型目录（按 `catalog_refresh_hours` 缓存）。
  - 错误处理：业务码 14018（积分耗尽）/402 → `credits_exhausted`，不重试；14003 → 可重试；11140/11133 → 不重试；429/503 等自动重试 1 次；401/403 走一次刷新；部分内容超时保留文本并可「继续」。
  - 账号选择：设置页选「区域」与主页账号（默认自动选择第一个可用账号）或指定区域账号；支持导入 vault、导入账号 JSON、刷新账号、**退出账号**。
  - **退出账号**（设置页「主页账号」行「退出账号」按钮）：二次确认后删除本机 DPAPI 账号副本，并在 `<数据目录>/workbuddy_logout.json` 记录退出状态 —— 之后自动导入（vault 扫描、`_records_for_request`）会跳过该账号，**不会复活**；`workbuddy.account_id` 若指向它会被清空回退到「自动选择」。重新「从 vault 导入账号」/导入账号 JSON/扫码登录会解除退出记录并恢复账号。退出记录只存 region/account_id/时间，不含任何 token。
  - 风险声明：WorkBuddy 为非官方接入，上游收紧可能导致不可用或账号封禁，仅供个人学习；主页风险横幅与设置页均有提示。
- **OpenAI 兼容回退**：OpenAI 风格 `/chat/completions` 流式；首 token 超时（默认 8s）与总超时（默认 40s）可调；自动重试 1 次；部分内容超时保留并提示可「继续」；完全无响应给出可读错误并可「重试」；停止保留已输出内容。

### 2.2 单窗口三视图与 Agent 风格主页

- 单窗口三视图：**授课主页** / **设置** / **关于与诊断**；主页顶栏含「设置」「关于与诊断」「上课模式」入口。
- 主页布局：
  - 左侧边栏：**工作区**（新建/选择工作区、工作区文件夹缺失提示）、**会话**（会话列表、新对话）、**工作区文件**（只读文件勾选，可勾选可读文本/Office 文件作为附件）。
  - 主区顶部：**提供商提示条**（WorkBuddy 风险提示横幅；或 OpenAI 兼容回退徽标「OpenAI 兼容回退模式（设置中可切换 WorkBuddy 接入）」）、会话标题 / 当前工作区名、**模型下拉**（WorkBuddy 目录：名称 · x倍率 · 免费/活动；带刷新模型按钮）与模型状态提示（回退模式/正在加载模型/模型列表读取失败/暂无可用模型）、**积分胶囊**「WB CN · N / WB Global · N」（点击弹出只读积分弹窗）。
  - 中部回答区：**浏览器内 Markdown 渲染**（标题/列表/表格/代码高亮/链接）+ **内联「来源：」区**（标题、来源名、URL、摘要；仅 http(s)；点击用系统浏览器打开）；旧 `sourcesBrowser` 独立来源浏览器已隐藏（对象保留仅为兼容旧测试，界面来源由回答区内联「来源：」区渲染）。
  - 状态行：真实耗时状态「识别中 0.0s」「思考中 · 0.0s」「正在生成 · 1.2s」「正在停止 · …」「已停止」；**不显示假进度条**。
  - 底部 composer：大输入框（Enter 发送、Shift+Enter 换行）、「🎤 点击说话 / ⏳ 识别中… / 🎤 点击结束（ns）/ 🎤 松开结束（ns）」语音按钮、发送、停止、复制回答（变「已复制」）、新对话、上课模式。
- 错误/继续条：「继续」（部分回答超时后接着输出，不重复已给出内容）、「重试」与「设置」按钮。

### 2.3 工作区、会话与工作区附件

- 新建工作区选择本地文件夹（**不改动、不删除**文件夹内容）；元数据保存 `<数据目录>/workspaces.json`，会话保存 `<数据目录>/conversations/<workspace_id>/<conversation_id>.json`（含消息、来源、`usage_credit`、`model`）。
- 无工作区时仍可聊天，但不持久化会话；工作区文件夹缺失时提示但仍可聊天。
- 文件列表：递归深度 ≤2 层、最多 200 个；跳过隐藏文件/被忽略目录与符号链接/junction；仅可读文件可勾选。
- 可读类型：36 种常见文本（txt/md/csv/json/代码/日志等）+ `docx`/`pptx`/`xlsx`（stdlib `zipfile`+`xml` 轻量解析）；PDF 不支持并明确提示「PDF 暂不支持，请转换为 txt/docx 或直接粘贴文本」。
- 附件提取：单文件 `max_chars=8000`、总上下文 `total_limit=16000`；文本文件 ≤5MB、OOXML ≤20MB；附件上下文以说明头 `【工作区附件资料（仅供本次提问参考，非用户正文）】` 仅拼接进发往模型的当前 user 消息（`_build_messages` / `api_content`），界面与持久化正文保留原问题 + 附件名。
- UI 仅提供新建/选择工作区、会话切换/新对话；**没有重命名/删除工作区的 UI**（列为限制）。

### 2.4 上课模式

- 字号 ≥24px、高对比；隐藏边栏、风险提示、回退徽标、积分胶囊、模型下拉等非授课控件，保留核心授课控件；**F11** 切换、**Esc** 退出；适配 1920x1080 触摸屏。
- 顶部/底部按钮文案「上课模式」/「退出上课模式」。

### 2.5 离线语音识别（Vosk 中文小模型）

- 默认离线 Vosk `vosk-model-small-cn-0.22`，由 `scripts/download_models.ps1` 下载解压到 `D:\TeacherAgent\models`（模型不随包分发）；亦支持在线 OpenAI 兼容 ASR（`/audio/transcriptions`，可选配置）；Web Speech **未实现**。
- 识别结果只填入输入框，**不自动发送**；点击/按住说话支持切换；无麦克风、模型缺失或识别失败时自动降级为键盘输入并在提示行说明（「没有识别到有效语音，已切换为键盘输入。」等）。
- 麦克风参数：静音判定 `silence_seconds=1.5`、最长 `max_record_seconds=15`、识别超时 `recognize_timeout=5s`（设置页可调）。

### 2.6 联网搜索与来源

- 搜索 provider（设置页顺序）：**关闭**（`none`，仅给未核实搜索入口）、**WorkBuddy（复用 WorkBuddy 账号）**（`workbuddy`，默认）、Tavily、博查（Bocha）、SearXNG、维基百科（MediaWiki API）。新建配置默认 `search.provider="workbuddy"`；显式选择其它 provider 会保持。
- **WorkBuddy 联网搜索（v1.2.0）**：复用 WorkBuddy 分组的区域（CN / Global）与当前账号（未指定账号时用该区域第一个可用账号），与模型来源相互独立——即使模型来源切回 OpenAI 兼容，仍可使用 WorkBuddy 搜索。只走快路径 `POST {chatBase}/agenttool/v1/search`（CN `https://copilot.tencent.com`，Global `https://www.workbuddy.ai`），请求体 `{"query", "max_results"}`，只带 `Accept` / `Content-Type` / `Authorization: Bearer …` 三个头；不调用 `agentic_search`、不做 agentic 综述、不抓取网页全文、不新增搜索积分扣费展示；不读写 `workbuddy_device.json`、目录/积分/聊天缓存。
- 搜索只使用既有账号令牌（必要时刷新一次）；HTTP 401、非 2xx 原文或 2xx 信封级字段出现业务码 `12153` / `Offline user session not found` 视为登录失效，有 refresh token 时刷新后重试搜索一次（最多 search → refresh → search）；第二次仍失效给出固定提示「WorkBuddy 登录会话已失效，请重新扫码登录或导入账号。」且不重试。2xx 正常结果的标题/摘要里出现这些字符串不会误判。
- 整次搜索共享 `search.timeout`（1–60s，默认 8.0s，含刷新与重试）；预算耗尽返回固定提示「WorkBuddy 搜索请求超时，请稍后重试。」，不再外层重试。刷新失败只给固定脱敏原因（「WorkBuddy 搜索请求过于频繁」/「WorkBuddy 搜索服务繁忙」/「WorkBuddy 搜索请求失败」），不泄露上游原文或网络异常文本，也不再触发外层整轮重试；直接搜索的 429 / 服务繁忙 / 网络失败可自动重试一次（最多 2 次尝试）；积分耗尽（14018/402）非重试；401/403/无账号/账号不存在/登录失效非重试。
- 结果过滤：仅接受 http(s)、主机非空且端口合法的 URL；拒绝含 userinfo（`user:pass@` / `@`）、任意空白、C0 控制字符、DEL(0x7f)、C1(0x80–0x9f) 的链接；保留中文路径；按 URL 去重，标题/摘要去空白，最多 `max_results`（1–4）条并沿用既有 host 排序。该 URL 校验在 `workbuddy.py`（`_search_valid_url`）与 `search.py`（`_parse_source_url`）两处实现，后者对所有 provider 生效。
- 旧配置迁移：仅当已保存配置的 `search.provider == "none"` 且检测到可用 WorkBuddy 账号（只读检查本机 DPAPI 账号库或配置的 vault，不导入 vault、不写账号库、不联网）时，`ConfigManager.load()` 自动迁移为 `workbuddy` 并尽力保存（保存失败只记警告，内存中仍为 `workbuddy`）。显式 wikipedia/tavily/bocha/searxng 等不迁移；`from_dict` / 导入 / 导出不触发迁移；非法值仍回退 `none`。
- 回退：无真实结果或搜索失败时，只给 1 条未核实百度百科搜索入口，提示「联网搜索不可用或没有结果（原因），以下为搜索入口，未核实条目。」；有真实结果但无百度百科时附加 1 条未核实百科入口并保留既有提示。推荐仍为百度百科优先，权威源 1–2 个。
- 来源条目：标题 / 来源名 / URL / 摘要（有抓取时）；仅允许 http(s)，拒绝 `file:`/`javascript:` 等协议；点击在系统浏览器打开。

### 2.7 回答渲染与状态机

- 回答在应用内以 Markdown → HTML 渲染（Markdown 3.11.4 + Pygments 2.21.0），不调用外部浏览器显示回答。
- 状态机：识别中（真实秒数）→ 思考中 → 正在生成（真实秒数）→ 完成/停止；超时/断网重试 1 次；首 token 8s、总超时 40s 可调。

### 2.8 设置页（七组，从上到下）

1. **模型 API（OpenAI 兼容回退）**：Base URL / API Key / Model / Temperature / 最大输出长度 / 系统提示词。
2. **WorkBuddy 反代（主页）**：模型来源（WorkBuddy 反代（推荐）/ OpenAI 兼容（高级/回退））、账号区域（国内 CN / 全球 Global）、Vault 目录（可选，仅从 vault 导入时需要；默认 `D:/dsh/workbuddy-vault`；显式留空即不自动导入 vault，仅用扫码/JSON 导入的 DPAPI 账号；字段缺失或 null 仍取默认值）、「扫码登录 / 添加账号」（仅 CN，v1.1.0）、从 vault 导入账号、导入账号 JSON、主页账号选择与「刷新」、推理强度（默认/低/中/高/最高）、积分刷新间隔（1–60 分钟）、模型目录刷新间隔（1–24 小时）、风险声明、导出配置/导入配置。
3. **联网搜索**：搜索服务下拉（关闭（仅显示未核实搜索入口）/ **WorkBuddy（复用 WorkBuddy 账号）** / Tavily / 博查（Bocha）/ SearXNG / 维基百科）、API Key（仅 Tavily/博查需要）、Base URL（仅 SearXNG）、超时（1–60s，默认 8.0）、最大结果数（1–4）。选中 WorkBuddy 时显示说明「使用上方 WorkBuddy 分组的区域与当前账号，无需 API Key；检索失败或没有可用账号时，将回退未核实的百度百科搜索入口。」，API Key 输入与 Base URL 行隐藏，保存时清空 `base_url`，不要求 API Key 或 Base URL。
4. **语音识别**：模式（离线/在线/关闭）、离线模型路径、在线 Base URL/模型/Key、静音与录音时长、识别超时。
5. **响应超时**：首 token 超时、总超时。
6. **存储路径**：当前数据目录、更改目录（校验可写性、复制旧配置并保存路径指针）。
7. **界面字号**：字体缩放（0.9–1.4）。

- 「保存设置」即时生效（状态显示「已保存并生效 · 时间」）；显示当前配置文件路径。
- 导出配置：带口令导出（至少 6 位，两次确认）时用 AES-256-GCM + PBKDF2-SHA256 加密 API Key 与 WorkBuddy 账号 bundle（`workbuddy_accounts`，含 vault/copy/oauth 账号）；**不带口令导出不包含任何密钥、也不包含 WorkBuddy 账号**。导入时若含加密 Key 会询问导出密码；导入的账号 bundle 会校验后以本机 DPAPI 重新加密保存（不信任导入文件里的 DPAPI 字段）；导出不含本机专属的 `vault_path`/`source`，导入的账号强制为游离副本（`source="copy"`，不读取、不写回任何外部 vault）。

### 2.9 关于与诊断

- 显示版本、当前数据目录、当前配置文件、当前模型来源、语音识别模式与联网搜索摘要（WorkBuddy 搜索显示「联网搜索：WorkBuddy（复用上述账号）」，其它 provider 显示各自名称）；WorkBuddy 行显示「当前模型来源：…；WorkBuddy 账号：CN n 个，Global n 个；vault：…」，并附搜索摘要。
- **一键自检 6 项**（顺序固定）：存储路径、麦克风、语音识别、模型 API、WorkBuddy 反代（账号/模型目录/积分）、搜索服务；进度显示「正在检查：名称…」「自检完成 · 时间」；「复制自检结果」复制完整文本报告（按钮变「已复制」）；「打开数据目录」。搜索服务为 WorkBuddy 时复用同一账号配置与数据目录，只读执行一次 WorkBuddy 搜索；结果回退/无真实结果记警告，异常/超时/失败记失败。
- 关于页限制文案（`_LIMITS_TEXT`）含「WorkBuddy 联网搜索只返回搜索摘要，不抓取网页全文；没有可用账号、登录失效或请求失败时回退未核实的百度百科搜索入口」。

### 2.10 存储、安全与隐私

- 默认数据目录 `D:\TeacherAgent`（配置 `config.json`、日志 `logs/`、会话与工作区、WorkBuddy 账号副本等）；`bootstrap_storage` 按既定顺序解析可写数据目录。
- **DPAPI**（Windows 当前用户）加密保存 API Key 与 WorkBuddy 账号 token（`dpapi:v1:` 前缀）；导入配置时不信任文件中的 DPAPI 字段，全部重新 `protect`。
- 导出配置加密：AES-256-GCM，口令派生 PBKDF2-SHA256（600,000 次迭代，解密时限制迭代次数上限）。
- 日志不记录密钥、token、明文账号、OAuth 登录链接/state；扫码链接不自动复制、不写日志；**无遥测**。
- WorkBuddy 账号 token 只在内存与 DPAPI 密文出现，不在 UI、日志、未加密导出中出现。

---

## 3. 目录结构

```text
teacherhelper/
├─ app/
│  ├─ __init__.py            # 版本 1.2.0 / 应用名
│  ├─ __main__.py            # 入口（python -m app）
│  ├─ core/
│  │  ├─ asr.py              # Vosk 离线 / OpenAI 兼容在线识别
│  │  ├─ config.py           # 配置 dataclass、加载/保存、自动迁移与导出/导入加密
│  │  ├─ diagnostics.py      # 6 项自检与文本报告（搜索支持 WorkBuddy）
│  │  ├─ errors.py           # 统一错误类型
│  │  ├─ llm.py              # OpenAI 兼容流式 LLM 与超时状态机
│  │  ├─ logging_setup.py    # 日志（脱敏）
│  │  ├─ markdown_render.py  # Markdown → HTML
│  │  ├─ paths.py            # 数据目录 / bootstrap_storage
│  │  ├─ search.py           # 搜索 provider（含 WorkBuddy）、URL 校验与百度百科回退
│  │  ├─ security.py         # DPAPI、AES-256-GCM、PBKDF2
│  │  ├─ workbuddy.py        # WorkBuddy 原生反代 / 扫码登录 / 快路径联网搜索
│  │  └─ workspaces.py       # 工作区 / 会话 / 附件读取与上下文
│  └─ ui/
│     ├─ about_view.py       # 关于与诊断（搜索摘要、6 项自检）
│     ├─ agent_widgets.py    # 积分胶囊/弹窗、模型显示等控件
│     ├─ home_view.py        # 授课主页（边栏/模型/回答/状态/composer/积分弹层入口）
│     ├─ main_window.py      # 单窗口三视图、登录框切页关闭与跨视图账号同步
│     ├─ oauth_dialog.py     # WorkBuddy 扫码登录非模态对话框（segno 二维码）
│     ├─ settings_view.py    # 设置页七组（含扫码登录入口、搜索 WorkBuddy 说明）
│     ├─ theme.py            # 样式与字号
│     ├─ widgets.py          # 基础控件
│     └─ workers.py          # 后台线程（LLM/搜索/ASR/WorkBuddy）
├─ scripts/
│  ├─ acceptance_check.py    # 验收脚本 v4（14 条，见 §7）
│  ├─ build_exe.ps1          # 单文件 exe 构建
│  ├─ build_portable.ps1     # 绿色目录 + zip 构建
│  ├─ download_models.ps1    # 下载 Vosk 离线模型
│  ├─ make_icon.py           # 生成图标（Pillow）
│  ├─ mock_openai_server.py  # 本地 OpenAI 兼容 mock（127.0.0.1）
│  ├─ mock_workbuddy.py      # 本地 WorkBuddy mock（127.0.0.1:0，含快路径搜索）
│  ├─ mock_workbuddy_oauth.py # 本地 WorkBuddy OAuth mock（案例 11/12）
│  ├─ run_dev.ps1            # 开发启动（可选 -Install）
│  ├─ smoke_portable.py      # 构建产物原生窗口隔离冒烟
│  └─ start_portable.bat     # 绿色版启动批处理
├─ packaging/
│  ├─ teacher_helper.spec          # onedir 打包规格
│  ├─ teacher_helper_onefile.spec  # onefile 打包规格
│  └─ installer.iss                # Inno Setup 脚本（版本 1.2.0，未构建验证）
├─ tests/
│  ├─ conftest.py            # v1.2.0：autouse vault 隔离（仅允许临时目录内扫描）
│  ├─ mock_openai.py / mock_workbuddy.py（含 /agenttool/v1/search）
│  ├─ test_core_asr.py / test_core_diagnostics.py / test_core_llm.py
│  ├─ test_core_markdown.py / test_core_paths.py / test_core_search.py
│  ├─ test_core_security_config.py / test_core_workbuddy.py
│  ├─ test_core_workspaces.py
│  └─ test_ui.py / test_ui_agent.py / test_ui_oauth.py / test_ui_search.py
├─ docs/
│  ├─ ARCHITECTURE.md / CONTRACTS.md / DEPLOYMENT.md
│  ├─ USER_GUIDE.md / ACCEPTANCE.md
│  └─ screenshots/           # home.png settings.png about.png class_mode.png（1440x900，2026-12-20 10:47 由 v1.2.0 代码刷新）
├─ dist/                     # 构建产物（见 §5；最终以 dist\BUILD_INFO.txt 与同目录 .sha256 为准）
├─ requirements.txt / requirements-dev.txt
├─ README.md / THIRD_PARTY_NOTICES.md
```

---

## 4. 快速开始

### 4.0 一键部署（推荐）

```powershell
# 方式 A：双击 scripts\一键部署.bat
# 方式 B：命令行
pwsh -NoProfile -ExecutionPolicy Bypass -File scripts\deploy.ps1
# 常用参数
pwsh -NoProfile -File scripts\deploy.ps1 -StorageDir D:\TeacherAgent -SkipModel -NoLaunch
```

脚本会自动完成：找/装 Python 3.11 → 建 `.venv` → `pip install -r requirements.txt`（官方源失败自动换清华/阿里镜像）→ 下载校验离线语音模型 → 创建数据目录 → 启动应用。已存在的环境、依赖、模型会跳过（幂等）。日志写入 `deploy.log`。

**AI 一键部署**：把 `AI_DEPLOY_PROMPT.md` 整段复制给任意 AI 编程助手（Claude Code / Codex / Cursor / Hermes 等），它会按同样的流程把应用装好并启动；说明见 `docs/AI_DEPLOY.md`。

### 4.1 环境

- Windows 10/11 x64，Python 3.11（开发用 `.venv`），PowerShell 7（`pwsh`）。
- 安装依赖：`.venv\Scripts\python.exe -m pip install -r requirements.txt`；测试另装 `requirements-dev.txt`。

### 4.2 下载离线语音模型

```powershell
pwsh -NoProfile -File scripts\download_models.ps1 -Destination D:\TeacherAgent\models -Model small
```

- 默认模型 `vosk-model-small-cn-0.22`（zip 约 43,898,754 字节，`https://alphacephei.com/vosk/models/vosk-model-small-cn-0.22.zip`，SHA256 `3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba`），下载后已自动解压校验。
- 可选大模型：`-Model large`（`vosk-model-cn-0.22`，约 1.3GB）。
- 模型不随安装包分发；缺失时语音识别项自检会提示，可用键盘输入。

### 4.3 启动

```powershell
# 开发启动（首次可加 -Install 安装依赖）
pwsh -NoProfile -File scripts\run_dev.ps1
# 或
.venv\Scripts\python.exe -m app
# 指定数据目录
.venv\Scripts\python.exe -m app --storage-dir D:\TeacherAgent
```

### 4.4 首次设置（二选一）

1. 打开「设置」。
2. **方案 A（推荐，WorkBuddy 原生反代）**：在「WorkBuddy 反代（主页）」组选择账号区域（CN / Global），任选一种方式添加账号：
   - **A1 扫码登录（v1.1.0，仅 CN）**：账号区域保持「国内 CN」→ 点「扫码登录 / 添加账号」→ 手机微信/QQ 扫对话框中的二维码，或点「在浏览器打开」/「复制链接」兜底 → 等待对话框自动检测成功并关闭。成功后账号以 `source="oauth"` 写入 DPAPI 账号库并自动选中保存，`provider` 仍为 WorkBuddy；对话框 10 分钟有效、约每 2 秒轮询，失败可「重新生成二维码」。Global 不支持扫码，请改用 vault/JSON 导入。
   - **A2 从 vault 导入**：确认 Vault 目录（默认 `D:/dsh/workbuddy-vault`，需本机存在已登录的 WorkBuddy vault）→ 点「从 vault 导入账号」，或「导入账号 JSON…」导入之前导出的账号文件。Vault 目录为可选项：显式留空即不自动导入 vault，仅使用扫码/JSON 导入的 DPAPI 账号。
   - 之后在主页选择账号（默认自动选择第一个可用），点模型下拉刷新并选择模型（显示「名称 · x倍率 · 免费/活动」），点「保存设置」。首次运行会自动从 vault 导入账号到本机 DPAPI 账号库，之后不再依赖 vault（仅 `source="vault"` 账号在 token 刷新、身份校验与 CAS 通过时会回写；扫码登录与账号 JSON/带口令导入的账号均不回写任何 vault）。若 vault 不存在，可扫码登录、导入账号 JSON 或改用方案 B。
3. **方案 B（OpenAI 兼容回退）**：在「模型来源」选择「OpenAI 兼容（高级/回退）」，在「模型 API」组填 Base URL（默认 `https://api.deepseek.com/v1`）、API Key、Model（默认 `deepseek-chat`）→「保存设置」。
4. **联网搜索**：新配置默认 `search.provider="workbuddy"`，无需额外操作；它复用 WorkBuddy 分组的区域与当前账号，即使模型用方案 B 也可用。没有可用账号/登录失效/请求失败时回退 1 条未核实百度百科搜索入口。也可在「联网搜索」组改选 Tavily / 博查 / SearXNG / 维基百科，或选择「关闭」。旧配置若显式为 `none` 且本机已有可用 WorkBuddy 账号，会在加载配置时自动迁移为 `workbuddy`；显式选择其它 provider 不迁移。
5. 「语音识别」组确认离线模型路径 `D:\TeacherAgent\models\vosk-model-small-cn-0.22`；无麦克风会自动降级键盘。
6. 在主页可直接点「🎤 点击说话」说问题（识别结果只填入输入框，确认后点「发送」），或键盘输入后 Enter 发送。
7. 左侧边栏可新建/选择工作区（本地文件夹），勾选工作区文件作为附件；「新对话」开新会话。

---

## 5. 打包

### 5.1 命令

```powershell
# 绿色目录版 + 便携 zip（dist\TeacherHelper\ 与 dist\TeacherHelper-portable-win64.zip）
pwsh -NoProfile -File scripts\build_portable.ps1
# 只构建绿色目录（不生成 zip）
pwsh -NoProfile -File scripts\build_portable.ps1 -SkipZip
# 单文件 exe（dist\TeacherHelper-1.2.0-win64.exe）
pwsh -NoProfile -File scripts\build_exe.ps1
```

两脚本均支持 `-Python <路径>` 指定解释器，`build_portable.ps1` 另支持 `-NoClean`。`build_exe.ps1` 为单文件 exe 生成 `.sha256` 与说明文件；`build_portable.ps1` 把文档（含 `ACCEPTANCE.md`、`CONTRACTS.md`）与 4 张截图复制进绿色目录，写入绿色版 exe 的 `.sha256`，打包后写 zip 的 `.sha256`；`dist\BUILD_INFO.txt` 由发布打包步骤在构建与冒烟完成后生成。`scripts\smoke_portable.py --exe <exe>` 默认注入隔离离线配置（`--provider` 可选 `openai` 或 `workbuddy`，后者使用临时空 vault 目录），不会读取真实 vault 或访问网络。

- **v1.2.0 最终构建**：单文件 exe 产物为 `dist\TeacherHelper-1.2.0-win64.exe`（63,976,491 B，SHA-256 `956897602384dba45fdccc72df4972c8447a6339c269d7bb2cea8565fee451b2`，附同名校验文件与 `TeacherHelper-1.2.0-win64-说明.txt`），绿色目录版为 `dist\TeacherHelper\TeacherHelper.exe` + `_internal\`，便携 zip 为 `dist\TeacherHelper-portable-win64.zip`。单文件实测见 §5.4；绿色目录版/zip 的最终大小、SHA-256、构建耗时与隔离冒烟以 `dist\BUILD_INFO.txt` 及同目录 `.sha256` 为准（zip 自引用哈希不写入包内文档）。v1.1.0 及更早产物已归档，不属于当前交付。

### 5.2 产物表

| 产物 | 位置 | 大小 / 校验（v1.2.0） |
| --- | --- | --- |
| 单文件 exe | `dist\TeacherHelper-1.2.0-win64.exe` | 63,976,491 B；SHA-256 `956897602384dba45fdccc72df4972c8447a6339c269d7bb2cea8565fee451b2`（见同目录 `.sha256`，97 B） |
| 绿色目录版 | `dist\TeacherHelper\TeacherHelper.exe` + `_internal\` | 以 `dist\BUILD_INFO.txt` 与 `dist\TeacherHelper\TeacherHelper.exe.sha256` 为准 |
| 便携 zip | `dist\TeacherHelper-portable-win64.zip` | 以 `dist\BUILD_INFO.txt` 与 `dist\TeacherHelper-portable-win64.zip.sha256` 为准 |

> 三个产物的大小与哈希随构建变化；完整记录见 `dist\BUILD_INFO.txt`（发布打包时生成，并与构建脚本产出的每个同目录 `.sha256` 核对），每个产物同目录有对应 `.sha256` sidecar（`<hash>  <filename>`、无 BOM、CRLF）。zip 的自引用哈希不写入包内文档。

### 5.3 打包内容与取舍

- spec 保留 Vosk 原生 DLL（`libvosk.dll` 等）、`certifi` 的 `cacert.pem`、Pygments 的 lexers/styles/formatters；不把离线模型打入包（由 §4.2 单独下载）。
- 单文件 exe 规格将 `assets/` 与 `THIRD_PARTY_NOTICES.md` 打入包内；onedir 绿色版在应用目录内以独立文件存在 Qt/Vosk/PortAudio 等 DLL（符合 PySide6 LGPLv3 动态链接要求，见 `THIRD_PARTY_NOTICES.md` §3）。
- 绿色目录版启动快、便于替换 DLL；单文件 exe 便于拷贝但首次启动需解压到临时目录，启动更慢、更容易被 SmartScreen 拦截。
- v1.2.0 未新增第三方依赖（仍为 PySide6、Vosk、cryptography、httpx、Markdown、Pygments、segno 1.6.6 等，见 `requirements.txt` 与 `THIRD_PARTY_NOTICES.md`）。

### 5.4 冒烟摘要（隔离离线配置）

`scripts\smoke_portable.py` 在启动 exe 前写入隔离配置：`--smoke-dir` 位于 `%TEMP%`，独立数据目录 `<smoke>\TeacherAgent`、`provider="openai"`（或 `provider="workbuddy"` + `<smoke>\empty-vault` 空目录）、`search.provider="none"`、`asr.mode="disabled"`、无任何 Key；**不读取真实 vault、不访问网络**，结果 JSON 的 `exe_sha256` 与产物一致。

- **单文件 exe（最终构建，已内嵌定稿 `THIRD_PARTY_NOTICES.md`）**：`dist\TeacherHelper-1.2.0-win64.exe` 63,976,491 B，SHA-256 `956897602384dba45fdccc72df4972c8447a6339c269d7bb2cea8565fee451b2`，sidecar 97 B（`<hash>  <filename>`、无 BOM、CRLF）。CArchiveReader 复核包内 `THIRD_PARTY_NOTICES.md` 为 18,907 B / SHA-256 `647d518d587ad377cc0a82a8e535a3108ba8122613bf8790a9f85e068f82c0b7`，与工作树一致。隔离冒烟 2 次：`provider=openai` boot 1.81s / window 2.22s；`provider=workbuddy` + 空 vault boot 1.61s / window 2.02s。
- **绿色目录版与便携 zip（文档定稿后最终重建）**：最终大小、SHA-256、onedir 文件数与 zip 成员数、该轮 2 次隔离冒烟（`openai` / `workbuddy` 空 vault）耗时以 `dist\BUILD_INFO.txt` 与同目录 `.sha256` 为最终记录（zip 自引用哈希不写入包内文档）。
- **冒烟共同断言（onefile 与 onedir 每次）**：`ok=true`、窗口标题「老师授课 AI 助手」、停止前存活、`taskkill /F` 后退出码 1、`config_version=1`、无已保存 Key、日志 1 行含 `TeacherHelper v1.2.0`、隔离数据目录仅有 `config.json`/`config.json.bak`/`logs\teacherhelper.log`，且 `workbuddy_accounts.json`、`workbuddy_device.json`、`cache\workbuddy_catalog_cn.json` 均不存在。PYZ 核对：两 exe 均 1155 模块 / 25 个 `app.*`，含 WorkBuddy/OAuth/搜索/工作区模块与 segno 5 模块，冻结版本 `1.2.0`。
- 最终构建共 4 次隔离冒烟：onefile 2 次 + onedir 2 次（各覆盖 `openai` 与 `workbuddy` 空 vault）；实际结果、退出码、boot/window 耗时、冻结模块/版本核对与共同断言以最终构建的 `dist\BUILD_INFO.txt` 为准。
- 隔离冷启动不应生成 `workbuddy_accounts.json`、`workbuddy_device.json` 或 `cache/workbuddy_catalog_cn.json`；这些文件分别在添加/导入账号、首次 WorkBuddy HTTP 请求、成功拉取模型目录后生成。
- 启动耗时以首条非空 `logs/teacherhelper.log` 为标记（配置已预置，不能用 `config.json` 作标记）。

```powershell
# 冒烟命令（需本机已构建 dist；按实际产物路径传入）
.venv\Scripts\python.exe scripts\smoke_portable.py --exe dist\TeacherHelper\TeacherHelper.exe
.venv\Scripts\python.exe scripts\smoke_portable.py --exe dist\TeacherHelper-1.2.0-win64.exe
```

### 5.5 发布注意

- exe **未签名**：首次运行可能被 Windows SmartScreen 拦截，需「更多信息 → 仍要运行」；学校环境可通过组策略白名单放行。
- `packaging/installer.iss`（Inno Setup 6，按用户安装到 `%LOCALAPPDATA%\Programs\TeacherHelper`）**未构建验证**，仅保留脚本。
- 完整验收（`scripts/acceptance_check.py`）**未在打包后的 exe 内重跑**，exe 仅做原生窗口冒烟。

---

## 6. 测试

```powershell
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_PLATFORM = "offscreen"
$env:QT_QPA_FONTDIR = "C:/Windows/Fonts"
.venv\Scripts\python.exe -m pytest -q
```

**结果（2026-12-20，v1.2.0 协调者独立全量复跑）**：`478 passed, 1 skipped in 65.80s`。被跳过的是截图用例（`tests/test_ui.py`，仅在设置 `TEACHERHELPER_WRITE_SCREENSHOTS=1` 时写 `docs/screenshots`；单独执行结果见下）。C 子代理全量运行 65.51s。v1.1.0 的 382 passed 记录已过期（历史）。

| 测试文件 | 收集/结果 |
| --- | --- |
| `tests/test_core_asr.py` | 53 |
| `tests/test_core_diagnostics.py` | 55 |
| `tests/test_core_llm.py` | 33 |
| `tests/test_core_markdown.py` | 59 |
| `tests/test_core_paths.py` | 12 |
| `tests/test_core_search.py` | 62 |
| `tests/test_core_security_config.py` | 38 |
| `tests/test_core_workbuddy.py` | 90 |
| `tests/test_core_workspaces.py` | 12 |
| `tests/test_ui.py` | 14（13 passed + 1 skipped = 截图用例） |
| `tests/test_ui_agent.py` | 8 |
| `tests/test_ui_oauth.py` | 33 |
| `tests/test_ui_search.py` | 10（v1.2.0 新增） |

- 合计 479 项 = **478 passed + 1 skipped**。v1.2.0 新增 `tests/test_ui_search.py` 并扩充 WorkBuddy 搜索、搜索服务、诊断、安全配置与 UI 搜索流程用例；较 v1.1.0 的 382 passed 增至 478 passed。
- 全部自动化测试只访问本机 `127.0.0.1` 的 mock（`tests/mock_openai.py`、`tests/mock_workbuddy.py`，后者含 OAuth 与 `/agenttool/v1/search`），不访问公网；`tests/conftest.py` 提供 autouse vault 隔离，仅允许临时目录内 `_scan_vault_accounts`，不读取真实 vault。
- 截图已于 **2026-12-20 10:47 用 v1.2.0 代码**重新生成：`TEACHERHELPER_WRITE_SCREENSHOTS=1` 下执行 `pytest -q tests/test_ui.py -k screenshots` → `1 passed, 13 deselected in 3.58s`，刷新 `docs/screenshots/` 4 张 1440x900 截图：`home.png`、`settings.png`、`about.png`、`class_mode.png`。注意：设置页截图仍只截页面顶部，搜索组新增的 WorkBuddy 选项与 WorkBuddy 组下方「扫码登录 / 添加账号」按钮不在画面内；`home.png` 仍以 OpenAI 兼容 mock + SearXNG 演示；`about.png` 可见版本 1.2.0 与新增搜索限制条目。界面入口以本文与 `docs/USER_GUIDE.md` 文字为准：

```powershell
$env:TEACHERHELPER_WRITE_SCREENSHOTS = "1"
$env:QT_QPA_PLATFORM = "offscreen"
$env:QT_QPA_FONTDIR = "C:/Windows/Fonts"
.venv\Scripts\python.exe -m pytest -q tests/test_ui.py -k screenshots
```

## 7. 验收

```powershell
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_FONTDIR = "C:/Windows/Fonts"
.venv\Scripts\python.exe scripts/acceptance_check.py
# 只跑 v1.2.0 新增搜索两条（案例 13/14，不需要离线模型与音频资产）
.venv\Scripts\python.exe scripts/acceptance_check.py --cases 13,14
```

- 自动设置 `QT_QPA_PLATFORM=offscreen`；结果写入 `.test-assets/acceptance_results.json`，运行目录默认 `.test-assets/acceptance/<时间戳>`，可用环境变量 `TEACHERHELPER_ACCEPTANCE_RUN_DIR` 覆盖；`--cases`（或环境变量 `TEACHERHELPER_ACCEPTANCE_CASES`）可只跑部分案例。
- 必需资产：案例 1–10 需要离线模型（`MODEL_PATH`）与 `.test-assets/question_photosynthesis.wav`；案例 11–14 使用 loopback mock，不需要。
- 脚本 v4（`scripts/acceptance_check.py`，3861 行）＋ mock：`scripts/mock_workbuddy.py`（473 行，WorkBuddy 协议与快路径搜索）、`scripts/mock_workbuddy_oauth.py`（387 行，扫码登录，`127.0.0.1:0`）。默认用例强制 OpenAI 回退与不存在的 vault；`_install_real_vault_guard` 拒绝读取真实 `D:/dsh/workbuddy-vault`。

共 14 条（全部 PASS）：

1. 真实 Vosk 语音「光合作用」不自动发送 → 编辑后发送 → 流式回答 → 3 条来源 / 点击浏览器 / 拒绝 `file:` 与 `javascript:`。
2. 拔麦降级为键盘输入。
3. 401 / 关闭端口 / DNS / stall：重试一次、部分超时保留 + 可「继续」。
4. 真实 `D:\TeacherAgent` 首启 → UI 加密导出（含口令）→ 删 appdir 自动发现 → 错口令拒绝 → 正确导入恢复 → 成功提问。
5. provider=none 与 SearXNG 不可达：只给 1 条未核实百科搜索入口。
6. 关于页 6 项自检 + 复制结果一致。
7. WorkBuddy 全链路（假 vault → 模型倍率/免费 → 积分胶囊/Popover → SSE 带 Bearer/X-User-Id/X-Domain/model/stream → 扣 1.5 积分 → 诊断通过 → 只读无 refresh/checkin/checkout → 缺失 vault 不崩）。
8. 即将到期 800 /「即将到期：300 积分」「即将重置：500 积分」；14018/402 不重试；429/503 重试一次。
9. 真实 WorkSpaceStore + txt/docx 附件上下文进入 mock 请求、`workspaces`/`conversations` 持久化、重开窗口恢复、无工作区不持久化、文件夹缺失仍可聊。
10. OpenAI 回退走 `/chat/completions` 而非 `/v2/`。
11. **扫码登录（CN，v1.1.0）**：主页积分弹层与设置页双入口；二维码 pixmap、只读登录链接、复制/浏览器打开仅在点击时发生；pending 后成功并自动关闭；账号以 DPAPI 保存、`source=oauth`、`vault_path` 为空；配置无明文 token、`provider` 仍为 `workbuddy`；无 refresh/checkin/checkout。
12. **扫码守卫与异常（v1.1.0）**：Global 不弹窗、零 OAuth 请求；state 500 可重试；取消停止轮询、重开生成新 state/login_id；无 uid 资料报错「无法识别这个账号」且不保存；token 503 瞬态提示后成功；无 refresh/checkin/checkout。
13. **WorkBuddy 联网搜索（v1.2.0）**：设置页选 WorkBuddy（hint 可见/Key 禁用/Base 隐藏）、保存 `provider=workbuddy` 且 `base_url` 为空、重开保持；主页用 mock LLM 回答且恰 1 次搜索、请求头/体严格合规、3 条已核实来源顺序与链接/点击记录正确、无回退 notice；直接调用 `search_sources`；refresh/billing/catalog/chat 端点 0 增量；`workbuddy_device.json` 未变；关于页显示「联网搜索：WorkBuddy（复用上述账号）」。
14. **WorkBuddy 搜索故障/安全（v1.2.0）**：A 401 → search×2/refresh×1 后成功；B 12153 → 同；C 429×2 → 2 次尝试、回退 1 条未核实、notice 含「WorkBuddy 搜索请求过于频繁」；D 无账号 → 0 请求、notice 含「未找到可用的 WorkBuddy 账号」；E 14018 → search×1 非重试、notice 含「WorkBuddy 积分不足」；F 关闭端口网络失败 → search 层 2 次尝试、notice 含「WorkBuddy 搜索请求失败」；G 搜索 401 → 刷新响应信封错误含 marker → search×1/refresh×1、marker 不出现在 notice/HTML/纯文本/日志、store 令牌未变；H 2xx 信封 code=0 的 title/snippet 含 12153/Offline user session not found → 视为正常结果、不刷新、无 notice；I 7 条不安全 URL（userinfo/DEL/C1/空白/非法端口）与 2 条合法 URL → 仅 2 条已核实来源、坏 URL 不进入任何渲染或点击记录；J 过期假账号预刷新失败 → search×0/refresh×1、返回脱敏固定提示且 store 未变。A–J 合计 mock 计数 search=10、refresh=4、billing=catalog=chat=0；每个子场景 mock LLM 恰 +1 且答案正常。

**结果（2026-12-20 10:46:48，v1.2.0 最终运行）**：协调者独立全量复跑 **14/14 PASS**，脚本汇总 `duration_s=152.3s`，墙钟 152.86s，退出码 0。结果文件 `.test-assets/acceptance_results.json` 记录 `app_version="1.2.0"`、`passed=14`、`total=14`、`duration_s=152.3`；运行目录 `.test-assets/acceptance/search-final-run`，控制台日志 `.test-assets/search_final_acceptance_console.log`。各例耗时（秒）：1=2.48、2=0.84、3=16.92、4=6.84、5=6.17、6=3.20、7=11.12、8=11.77、9=14.09、10=5.09、11=21.83、12=27.05、13=12.98、14=11.89。运行前既有 `D:\TeacherAgent` 备份到 `.test-assets/acceptance/pre-existing-TeacherAgent-search-<ts>` 并原样移回；运行前后 `config.json` SHA256 均为 `FB54C59AFCFB02DA0933E0882B8C83FDFBDC1F1E37473F446A33097037A751B0`（match=True），备份已删除。

**真实 WorkBuddy 验证记录**：
- v1.2.0 新增一次真实 CN 账号快路径搜索（非 mock）：耗时约 1.55s，返回 3 条结构化来源；检索前后只读积分读数均为 `1646.55`（未新增搜索消耗展示）；未调用 `agentic_search`；真实账号/令牌未写入仓库。标注为**单次真实只读验证**，不等同持续可用性。
- v1.0.0 历史只读复核：CN 目录 21 个模型、Global 目录 41 个模型；CN/Global 积分只读成功；真实 `stream_chat` 使用免费模型完成且 `usage credit=0`，未回写 vault。具体余额、账号标识与 token 不在仓库记录。

---

## 8. 已知限制

- **自动化测试与 14 例验收全部为 loopback mock（无公网）**；真实 WorkBuddy 搜索仅上述一次 CN 快路径验证，Global 真实搜索未实测。
- **v1.2.0 搜索边界**：只返回搜索摘要，不抓取网页全文；不做 `agentic_search` / agentic 综述；不新增搜索积分扣费展示；无可用账号、登录失效或请求失败时回退 1 条未核实百度百科入口。旧配置中显式 `provider="wikipedia"` / `"tavily"` / `"bocha"` / `"searxng"` 保持不变；仅 `provider=="none"` 且有可用账号时自动迁移；显式空 `vault_dir` 禁用自动导入 vault。
- **未实测（v1.1.0）**：真实公网 OAuth 登录、真实手机扫码授权、真实浏览器打开登录链接（仅 mock 验证协议与 URL 策略）；Global 扫码未实现。
- **未实测（更早遗留）**：真实公网 LLM/搜索 API 调用（除上述一次 CN 搜索）；真人语音收音；真实冰点还原重启；物理 1920x1080 触屏；Windows 11；`packaging/installer.iss` 未构建验证；完整验收未在 exe 内重跑（仅原生窗口冒烟）；exe 未签名（SmartScreen 提示）。
- **WorkBuddy**：属非官方接入，上游收紧可能随时导致聊天或搜索不可用、账号封禁，仅供个人学习；Global 实网只复核了目录与积分（流式实测为 CN，属历史）；401/403 刷新写回与搜索刷新仅 loopback mock 覆盖；企业账号与企业计费解析支持有限。
- **不内置**：签到、自动换号、账号池、生图、生视频、CLI 调用。
- **Web Speech** 未实现；**PDF 附件** 不支持（提示转换或粘贴文本）；工作区/会话无重命名/删除 UI。
- 附件全文仅进入发给模型的请求，不在界面显示；轻量 OOXML 读取（不读 pptx 备注，忽略 docx 页眉页脚/批注等）。
- X 乘号倍率文本解析仅识别 ASCII `x`/`X`。
- 模型目录/积分依赖上游返回结构，字段变化可能导致显示「倍率未知」或积分读取失败（只读提示，不影响聊天）。
- 回答来源仅打开系统浏览器；百度百科搜索入口未核实条目。
- 仅 Windows x64；exe 未签名；离线模型不随包分发；多显示器/超大分辨率未专门适配。

---

## 9. 假设与默认

- **版本**：`1.2.0`（v1.2.0 新增 WorkBuddy 联网搜索；无新增第三方依赖；保留 segno 1.6.6 与 dsh-connect-workbuddy 5.41.0 MIT 声明）。
- **默认模型来源**：`workbuddy`（WorkBuddy 原生反代）；OpenAI 兼容为回退通道，保留全部配置。扫码登录成功只改 `region=cn` 与 `account_id`，不改 `provider`。
- **默认搜索**：`search.provider="workbuddy"`（复用 WorkBuddy 分组的区域与账号；超时默认 `8.0s`，范围 1–60s；最大结果数 1–4，默认 4）。旧配置 `provider="none"` 且检测到可用 WorkBuddy 账号时，`ConfigManager.load()` 只读检查并尽力迁移为 `workbuddy`；显式其它 provider 不动；`from_dict`/导入/导出不迁移；非法值回退 `none`。
- **默认 vault 目录**：`D:/dsh/workbuddy-vault`；显式设为空串时保留为空（禁用自动导入，仅用扫码/JSON 导入的 DPAPI 账号），字段缺失或 JSON `null` 仍取默认；**默认数据目录**：`D:\TeacherAgent`。
- **默认 OpenAI 回退**：`https://api.deepseek.com/v1` / `deepseek-chat`；`temperature=0.3`、`max_tokens=1024`、首 token 8s、总超时 40s、最多 12 条历史消息。
- **默认 WorkBuddy**：区域 CN、自动选择首个可用账号、积分刷新 5 分钟、模型目录刷新 6 小时、模型目录缓存目录 `<数据目录>/cache/`。
- **语音默认**：离线 Vosk，模型路径 `D:\TeacherAgent\models\vosk-model-small-cn-0.22`。
- 2026-12-20 的测试/验收以 `.venv` 与本机 PowerShell 7 执行（当时项目尚非 git 仓库；现仓库已发布到 GitHub，测试数字来自 `docs/ACCEPTANCE.md`）。
- 打包产物大小/哈希随构建变化：v1.2.0 产物为 `dist\TeacherHelper-1.2.0-win64.exe`、`dist\TeacherHelper\TeacherHelper.exe` 与 `dist\TeacherHelper-portable-win64.zip`，最终大小/哈希与隔离冒烟以 `dist\BUILD_INFO.txt` 与同目录 `.sha256` 为准。
