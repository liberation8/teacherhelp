# 测试与验收记录（ACCEPTANCE）

> 记录日期：**2026-12-20**。适用版本：TeacherHelper **1.2.0**（在 1.1.0 的 WorkBuddy CN 扫码登录与 1.0.0 的 WorkBuddy 原生反代、工作区/会话/附件、模型下拉与积分胶囊、上课模式之上，新增 **WorkBuddy 快路径联网搜索**）。
> 本文所有结果均为本机实际运行记录；**未覆盖项见 §7**，不得把未测内容当作已验证。记录时仓库尚无 git 历史（2026-12-20 已发布到 GitHub），v1.0.0 / v1.1.0 的数字仅在 §9 作历史说明。

## 1. 测试环境

- 平台：教室开发机，Windows 10.0.19045 AMD64（当时非 git 仓库）；PowerShell 7（`pwsh`）；Python 3.11.15 虚拟环境 `.venv`。
- 网络：单元/UI 测试与 14 条验收只访问本机 `127.0.0.1` 的 mock（`tests/mock_openai.py`、`tests/mock_workbuddy.py`、`scripts/mock_openai_server.py`、`scripts/mock_workbuddy.py`、`scripts/mock_workbuddy_oauth.py`），不访问公网；不读取真实 `D:/dsh/workbuddy-vault` 或真实 token。`tests/conftest.py` 提供 autouse vault 隔离（只允许临时目录内扫描）。
- 离线语音：真实 Vosk 模型 `vosk-model-small-cn-0.22`。
- 测试资产：`.test-assets/question_photosynthesis.wav`（验收语音）、`docs/screenshots/` 4 张 1440x900 截图（**2026-12-20 10:47 由 v1.2.0 代码重跑截图用例刷新** `home.png`、`settings.png`、`about.png`；`class_mode.png` 未变化；截图用例 1 passed, 13 deselected, 3.58s）。
- 版本：`app/__init__.py` `__version__="1.2.0"`；`packaging/installer.iss` `MyAppVersion "1.2.0"`；`requirements.txt` 仍含 `segno==1.6.6`（v1.2.0 无新增第三方依赖）。

## 2. 自动化测试（pytest）

命令：

```powershell
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_PLATFORM = "offscreen"
$env:QT_QPA_FONTDIR = "C:/Windows/Fonts"
.venv\Scripts\python.exe -m pytest -q
```

结果（v1.2.0，协调者独立全量运行；C 子代理 65.51s）：

| 运行 | 结果 |
| --- | --- |
| 调度侧独立全量运行（v1.2.0） | **478 passed, 1 skipped in 65.80s** |

被跳过的 1 项是截图用例（`tests/test_ui.py`），仅在设置 `TEACHERHELPER_WRITE_SCREENSHOTS=1` 时写 `docs/screenshots`；该用例已按下方命令单独运行并通过（1 passed, 13 deselected, 3.58s）。

各测试文件用例数（共 479 项 = 478 passed + 1 skipped；较 v1.1.0 的 382 passed 增至 478 passed，v1.2.0 新增 `tests/test_ui_search.py` 并扩充 WorkBuddy/搜索/诊断/安全配置用例）：

| 文件 | 用例数 | 结果 |
| --- | --- | --- |
| `tests/test_core_asr.py` | 53 | passed |
| `tests/test_core_diagnostics.py` | 55 | passed |
| `tests/test_core_llm.py` | 33 | passed |
| `tests/test_core_markdown.py` | 59 | passed |
| `tests/test_core_paths.py` | 12 | passed |
| `tests/test_core_search.py` | 62 | passed |
| `tests/test_core_security_config.py` | 38 | passed |
| `tests/test_core_workbuddy.py` | 90 | passed（含 v1.2.0 快路径搜索/刷新/超时/URL 过滤） |
| `tests/test_core_workspaces.py` | 12 | passed |
| `tests/test_ui.py` | 14 | 13 passed, 1 skipped（截图用例） |
| `tests/test_ui_agent.py` | 8 | passed |
| `tests/test_ui_oauth.py` | 33 | passed |
| `tests/test_ui_search.py` | 10 | passed（v1.2.0 新增） |

### 2.1 截图用例（v1.2.0 已重新执行，2026-12-20 10:47）

```powershell
$env:TEACHERHELPER_WRITE_SCREENSHOTS = "1"
$env:QT_QPA_PLATFORM = "offscreen"
$env:QT_QPA_FONTDIR = "C:/Windows/Fonts"
.venv\Scripts\python.exe -m pytest -q tests/test_ui.py -k screenshots
```

结果：**1 passed, 13 deselected in 3.58s**，刷新 `docs/screenshots/` 的 `home.png`（228,991 B，SHA256 `bc21a156d173bfad07d059cb216d72f216c6d5a51107d5be8db058cb0c392e94`）、`settings.png`（118,842 B，SHA256 `8f2cc4f569d44f9eaea08261ffbc6e59253449eb97f0d4d371b0d4a88f67afb7`）、`about.png`（235,293 B，SHA256 `0ab9bd5333fc8113e40b3ec298d22dbeb9539187ce4d529e5c70f89d0fb7a977`）；`class_mode.png`（229,510 B，SHA256 `a70200e06cb23cb9c4d20b058ec0818e07df51c757e7c9ad50f1358cd77eacc7`）未变化。

- 如实说明：`home.png` 仍用 OpenAI 兼容 mock 回答 + SearXNG 演示；`settings.png` 仍只截设置页顶部，搜索组新增的 WorkBuddy 选项与 WorkBuddy 组下方「扫码登录 / 添加账号」按钮**不在截图内**，相关入口以文字文档为准；`about.png` 的 6 项自检报告可见版本 1.2.0 与新增限制条目。不能声称截图展示了这些新控件。

### 2.2 只读复审发现与修复回归（v1.2.0 WorkBuddy 联网搜索）

H 子代理只读审查初判 **FAIL**（2 HIGH、3 MEDIUM、1 LOW 文档），代码项均随后由子代理修复并经协调者读码复核；LOW 即本文档更新。回归测试已计入上表 `test_core_workbuddy.py`、`test_core_search.py`、`test_core_security_config.py`、`test_ui_search.py` 等。

| 级别 | 问题 | 修复要点 | 验收/回归覆盖 |
| --- | --- | --- | --- |
| HIGH | 刷新令牌失败时把上游 msg/detail 或原始网络异常回显到 UI/日志 | 刷新错误只保留安全标记与固定文案；搜索层映射为「WorkBuddy 搜索请求过于频繁」「WorkBuddy 搜索服务繁忙」「WorkBuddy 搜索请求失败」，全部不可重试；不再触发外层整轮重试 | 验收 case14 G/J：上游 marker 不出现在 notice、来源、HTML、纯文本、链接、日志；store 令牌未变 |
| HIGH | WorkBuddy 搜索总超时失守（刷新+重试各自计时） | `search.timeout` 作为整次 SearchOutcome 预算；`web_search` 共享单调 deadline 贯穿预刷新、搜索、刷新与重试；耗尽返回 `workbuddy_search_timeout`（固定文案，不可重试） | 单测覆盖剩余预算与容差；验收 case14 总预算约束 |
| MEDIUM | 2xx 正常结果被全文扫描误判为登录失效 | 仅非 2xx 原文或已解析信封的 `code==12153` / 信封级 msg/message/detail/error.message/error.msg 判断；2xx results 的 title/snippet 不参与 | 验收 case14 H：标题/摘要含失效字样仍为真实来源、无 notice、search=1/refresh=0 |
| MEDIUM | 刷新网络失败后外层搜索又重试一次 | 标记刷新失败并映射固定不可重试原因 | 验收 case14 J：search=0/refresh=1，仅刷新一次且无外层搜索重试 |
| MEDIUM | URL 过滤漏 userinfo、DEL 与 C1 控制字符 | `workbuddy._search_valid_url` 与 `search._parse_source_url` 两处统一过滤 http(s)、host、端口、userinfo、空白、C0、DEL(0x7f)、C1(0x80–0x9f) | 验收 case14 I：7 条坏 URL 全被拒，仅 2 条合法来源，点击仅合法链接 |
| LOW | 文档未同步 v1.2.0 搜索行为 | 7 份文档更新（本次交付） | 全文自查 |

## 3. 验收脚本 v4：14 条用例

- `scripts/acceptance_check.py` v4（**3861 行**）＋ `scripts/mock_workbuddy.py`（**473 行**，`127.0.0.1:0`，含 `/agenttool/v1/search` mock）＋ `scripts/mock_workbuddy_oauth.py`（387 行，本机 loopback OAuth mock）。
- 默认旧流程强制 OpenAI 回退与不存在的 vault；`_install_real_vault_guard` 拒绝读取真实 `D:/dsh/workbuddy-vault`。全部验收走 loopback mock，不使用真实账号或 token。
- 运行目录：默认 `.test-assets/acceptance/<时间戳>`，可用环境变量 `TEACHERHELPER_ACCEPTANCE_RUN_DIR` 覆盖；结果写 `.test-assets/acceptance_results.json`。
- 可用 `--cases 11,12` 或环境变量 `TEACHERHELPER_ACCEPTANCE_CASES="11,12"` 只跑指定用例。
- 脚本自动设置 `QT_QPA_PLATFORM=offscreen`；需要 `QT_QPA_FONTDIR=C:/Windows/Fonts` 与 `PYTHONIOENCODING=utf-8`。
- 必需资产：`MODEL_PATH`（离线模型）与 `.test-assets/question_photosynthesis.wav`。

### 3.1 十四条用例与结果

| # | 内容 | 结果 | 本次耗时 |
| --- | --- | --- | --- |
| 1 | 真实 Vosk 语音「光合作用」不自动发送 → 编辑后发送 → 流式回答 → 3 条来源 / 点击浏览器 / 拒绝 `file:` 与 `javascript:` | PASS | 2.48s |
| 2 | 拔麦降级为键盘输入 | PASS | 0.84s |
| 3 | 401 / 关闭端口 / DNS / stall：重试一次；部分超时保留 + 可「继续」 | PASS | 16.92s |
| 4 | 真实 `D:\TeacherAgent` 首启 → UI 加密导出（含口令）→ 删 appdir 自动发现 → 错口令拒绝 → 正确导入恢复 → 成功提问 | PASS | 6.84s |
| 5 | `provider=none` 与 SearXNG 不可达：只给 1 条未核实百科搜索入口 | PASS | 6.17s |
| 6 | 关于页 6 项自检 + 复制结果一致 | PASS | 3.20s |
| 7 | WorkBuddy 全链路：假 vault → 模型倍率/免费 → 积分胶囊/Popover → SSE 带 Bearer / X-User-Id / X-Domain / model / stream → 扣 1.5 积分 → 诊断通过 → 只读无 refresh/checkin/checkout → 缺失 vault 不崩 | PASS | 11.12s |
| 8 | 即将到期 800 /「即将到期：300 积分」「即将重置：500 积分」；14018/402 不重试；429/503 重试一次 | PASS | 11.77s |
| 9 | 真实 WorkspaceStore + txt/docx 附件上下文进入 mock 请求；`workspaces`/`conversations` 持久化；重开窗口恢复；无工作区不持久化；文件夹缺失仍可聊 | PASS | 14.09s |
| 10 | OpenAI 回退走 `/chat/completions` 而非 `/v2/` | PASS | 5.09s |
| 11 | WorkBuddy CN 扫码登录：主页积分弹层入口与设置页入口；分步轮询（pending → 成功）→ 对话框自动关闭；账号以 DPAPI 保存（`source="oauth"`、`vault_path=""`）→ 设置页选中并保存配置 | PASS | 21.83s |
| 12 | 扫码登录区域守卫、错误/重试/取消、资料失败回退、瞬态恢复；状态/链接/令牌不出现在状态提示与日志 | PASS | 27.05s |
| 13 | **v1.2.0 新增**：设置页选 WorkBuddy（hint 可见、Key 禁用、Base 隐藏）→ 保存 `provider=workbuddy` 且 `base_url` 为空 → 重开保持；主页用 mock LLM 回答、恰 1 次 search、请求头/体严格合规、3 条已核实来源顺序与链接/点击记录正确、无回退 notice；`search_sources` 直接调用；refresh/billing/catalog/chat 端点 0 增量；`workbuddy_device.json` 未变；About 显示「联网搜索：WorkBuddy（复用上述账号）」 | PASS | 12.98s |
| 14 | **v1.2.0 新增**：WorkBuddy 搜索错误与安全回归 A–J——A 401→search2/refresh1 后成功；B 12153→search2/refresh1 后成功；C 429×2→2 次尝试 + 回退 1 条未核实、notice 含「WorkBuddy 搜索请求过于频繁」；D 无账号→0 请求、notice 含「未找到可用的 WorkBuddy 账号」；E 14018→search1 非重试、notice 含「WorkBuddy 积分不足」；F 关闭端口→search2、notice 含「WorkBuddy 搜索请求失败」；G 刷新成功但信封 code=54321 含唯一 marker→不再二次 search、notice 含「WorkBuddy 搜索请求失败」且 marker 不出现在 notice/来源/HTML/纯文本/链接/日志、store 令牌未变；H 2xx code=0 的 title/snippet 含失效字样→仍为真实来源、无 notice、search=1/refresh=0；I 7 条坏 URL 被拒、仅 2 条合法来源按 host 排序、点击仅合法链接、refresh=0；J 过期假账号预刷新失败含 marker→search=0/refresh=1、notice 固定文案且无 marker、store 令牌与 expiresAt 未变 | PASS | 11.89s |

- **最终验收运行（v1.2.0，2026-12-20 10:46:48）**：**14/14 PASS**；脚本汇总 **duration_s=152.3s**，墙钟 **152.86s**，退出码 0；结果文件 `.test-assets/acceptance_results.json` 记录 `app_version="1.2.0"`、`passed=14`、`total=14`；运行目录 `.test-assets/acceptance/search-final-run`；控制台日志 `.test-assets/search_final_acceptance_console.log`。各例耗时取自结果文件（见上表）。
- 案例 13–14 合计 mock 调用计数：`search=10`、`refresh=4`、`billing=catalog=chat=0`；每个子场景 mock LLM 恰 +1 且答案正常；所有 mock 均 `127.0.0.1`。
- 真实数据保护：运行前 `D:\TeacherAgent` 已存在，同盘备份到 `.test-assets/acceptance/pre-existing-TeacherAgent-search-<ts>` 并在结束后原样移回；`config.json` SHA256 前后均为 `FB54C59AFCFB02DA0933E0882B8C83FDFBDC1F1E37473F446A33097037A751B0`（match=True），备份已删除。
- 案例 11–12 为 v1.1.0 扫码登录新增；案例 1–10 为回归；案例 13–14 为 v1.2.0 新增。

## 4. 构建与隔离冒烟

> **状态（2026-12-20）**：v1.2.0 最终构建完成——单文件 exe 与绿色目录版/便携 zip 均为文档定稿后的最终构建；最终大小、SHA256 与隔离冒烟以 `dist/BUILD_INFO.txt` 及同目录 `.sha256` 为准。命令：`pwsh -NoProfile -File scripts\build_exe.ps1`（单文件）与 `pwsh -NoProfile -File scripts\build_portable.ps1`（绿色目录 + 便携 zip）。产物命名：`dist\TeacherHelper-1.2.0-win64.exe`（含 `.sha256` 与说明文件）、`dist\TeacherHelper\TeacherHelper.exe`、`dist\TeacherHelper-portable-win64.zip`。旧 v1.1.0/v1.0.0 产物已归档（`.test-assets/archive-v1.1.0/`、`.test-assets/archive-v1.0.0/`），不应继续分发。

- **最终构建记录（2026-12-20，PyInstaller 6.22.3 / Python 3.11.15）**：单文件 `dist\TeacherHelper-1.2.0-win64.exe` **63,976,491 B**，SHA-256 `956897602384dba45fdccc72df4972c8447a6339c269d7bb2cea8565fee451b2`，sidecar 97 B（无 BOM、CRLF）；CArchiveReader 复核包内 `THIRD_PARTY_NOTICES.md` 为 18,907 B / SHA-256 `647d518d587ad377cc0a82a8e535a3108ba8122613bf8790a9f85e068f82c0b7`，与工作树一致；隔离冒烟 2 次：`openai` boot 1.81s / window 2.22s，`workbuddy` 空 vault boot 1.61s / window 2.02s。绿色目录版与便携 zip 的最终大小、SHA-256、onedir 文件数/总字节与 zip 成员数、以及最终 2 次隔离冒烟耗时以 `dist\BUILD_INFO.txt` 与同目录 `.sha256` 为最终记录（zip 自引用哈希不写入包内文档）。
- **PYZ 与冒烟共同断言**：两 exe 均 1155 模块 / 25 个 `app.*`，含 `app.core.workbuddy`、`app.core.search`、`app.core.config`、`app.core.diagnostics`、`app.core.workspaces`、`app.ui.agent_widgets`、`app.ui.oauth_dialog`、`app.ui.settings_view`、`app.ui.home_view`、`app.ui.about_view`、`app.ui.workers` 与 segno 5 模块，冻结版本 `1.2.0`。最终构建的 4 次隔离运行（单文件 2 次 + 绿色版 2 次）均 `ok=true`、标题「老师授课 AI 助手」、停止前存活、`taskkill /F` 后退出码 1、`config_version=1`、无已保存 Key、日志 1 行含 `TeacherHelper v1.2.0`、三个 WorkBuddy 文件均不存在；详见 `dist\BUILD_INFO.txt`。

- 隔离原生窗口冒烟脚本：`scripts/smoke_portable.py`（270 行）；使用 `%TEMP%` 隔离配置（`provider=openai` 或 `provider=workbuddy` + 空 vault、`search=none`、语音 disabled、无 Key），不读真实 vault、不访问网络。
- 未签名与安装器：exe 未签名（会触发 SmartScreen）；`packaging/installer.iss` 版本已到 1.2.0 但**未构建验证**。
- 完整 14 条验收**未在打包后的 exe 内重跑**（exe 仅做原生窗口冒烟）。

## 5. 真实 WorkBuddy 验证

### 5.1 v1.2.0 真实 CN 快路径搜索（单次只读）

- 在仓库临时数据根上使用本机 CN 账号做了一次**真实上游** WorkBuddy 快路径搜索（非 mock）：耗时约 **1.55s**，返回 **3 条**结构化来源；未调用 `agentic_search`，未抓取网页全文。
- 检索前后只读积分读数均为 **1646.55**（应用不新增搜索积分或扣费展示；实际计费以上游为准）；真实账号昵称、UID、令牌未写入仓库。
- 说明：这是**单次**真实只读验证，不等同于持续可用性；Global 真实搜索未实测。

### 5.2 v1.0.0 真实只读复核（历史，v1.1.0/v1.2.0 未重复聊天部分）

- **2026-12-19 v1.0.0 期间**的只读复核：临时 storage root 读取本机 vault 账号（测试后未改动 vault）——CN 模型目录 21 个模型 0.78s；Global 41 个模型 0.50s；CN 积分读取成功 0.45s（2 套餐）；Global 积分成功 0.22s。真实 `stream_chat`（免费模型，CN）3.79s 完成，首 token 1.59s，返回 37 字，`usage credit=0`，未回写 vault。真实 UI 离屏冒烟：模型 21 项、积分胶囊与 Popover 正常、免费模型 2.53s 完成、来源 1 条未核实入口。
- 以上属 v1.0.0 历史，v1.1.0 未重复；具体账号昵称、UID、余额等属本机账号数据，不在仓库记录。

## 6. WorkBuddy 协议与搜索行为（mock 覆盖）

- 聊天业务码：14018/402 → 不重试（`credits_exhausted`）；14003 可重试；11140/11133 不重试；429/503 重试一次；401/403 刷新一次（loopback mock 覆盖刷新与 CAS 回写判定）。
- 目录：`creditMultiplier == 0` 才免费，缺失为倍率未知；`x/X` 倍率解析；促销标签。
- 积分：3 天内到期/重置的金额与时间显示（如「即将到期：300 积分」「即将重置：500 积分」）；只读（无签到/换号等写操作）。
- 正常聊天请求头：Bearer 鉴权、`X-User-Id`、`X-Domain`、`model`、`stream`。
- 快路径搜索（v1.2.0）：仅 `POST {chatBase}/agenttool/v1/search`，body `{"query", "max_results"}`，三头 `Accept`/`Content-Type`/`Authorization: Bearer`；不调用 `agentic_search`、不做综述、不抓全文、不读写 `workbuddy_device.json` /目录/积分/聊天缓存。失效条件（HTTP 401、非 2xx 原文含 12153 或 `Offline user session not found`、2xx 信封 code==12153 或信封级消息含标记）→ 刷新一次并重试搜索一次；第二次失效固定文案不可重试。刷新失败脱敏固定原因且不可重试；直接搜索 429/服务繁忙/网络失败自动重试一次；14018/402 非重试；整次搜索共享 `search.timeout`（默认 8 秒）；回退 1 条未核实百度百科入口。
- 配置迁移：仅 `ConfigManager.load()` 在已保存 `provider=="none"` 且 `has_available_accounts` 为真时只读检查并自动迁移为 `workbuddy`（不导入 vault、不写 store、不联网；保存失败仅 warning）；`from_dict`/导入/导出不迁移；显式其它 provider 保留；非法值回退 `none`。
- 扫码登录（v1.1.0，全为 loopback mock）：`oauth_start` 请求与返回校验；`authUrl` 域名/state 校验；pending → 成功；无 token 的 0/200 保持 pending；资料失败回退旧接口与 JWT；无身份报 `oauth_identity`；过期/取消会话不发上游；网络瞬态错误继续轮询；`oauth` 账号不读写 vault；错误/日志不泄漏链接、state 或 token；区域守卫；两个入口互斥与切页/关窗取消；空 vault 下扫码账号可见并可保存。

## 7. 未覆盖 / 限制（如实记录）

- **真实公网验证有限**：单元/UI 测试与 14 条验收全部 loopback mock；真实 WorkBuddy 仅一次 CN 快路径搜索只读验证（见 §5.1）；Global 真实搜索未实测；真实公网 LLM 与搜索 API（Tavily/博查/SearXNG/维基百科）与真人语音未测；真实 WorkBuddy 聊天 stream 仅 v1.0.0 历史。
- **v1.1.0 扫码登录**：真实公网 OAuth 流程、真实手机微信/QQ 扫码、真实浏览器授权页、真实上游令牌刷新后的长期可用性未测；Global 不支持扫码（仅 CN）。
- 真实冰点还原重启、物理 1920x1080 触摸屏、Windows 11 环境未测。
- `packaging/installer.iss` 未构建验证；exe 未签名；完整验收未在 exe 内重跑（仅原生窗口冒烟）；单文件解压到 `%TEMP%`。
- 企业账号与企业计费解析支持有限（企业账号积分查询返回不支持提示）；401/403 刷新写回仅 loopback mock 覆盖。
- WorkBuddy 属非官方接入，上游政策变化可能随时不可用或账号封禁；仅供个人学习（聊天与联网搜索同受影响）。
- 不内置签到、自动换号、账号池、生图、生视频、CLI；不调用 agentic 搜索/综述、不抓网页全文、不新增搜索积分扣费展示；Web Speech 未实现；PDF 附件不支持；工作区无重命名/删除 UI；附件全文仅进入模型请求而不显示；`x/X` 倍率文本解析仅识别 ASCII；轻量 OOXML 读取（不读 pptx 备注，忽略 docx 页眉页脚等）。
- 旧配置中显式 `provider="wikipedia"` 等保持不变；仅 `provider=="none"` 且有可用 WorkBuddy 账号时自动迁移；显式空 `vault_dir` 禁用自动导入。
- 未做多显示器/非 1080p 分辨率适配测试。
- 复审残余：`DiagnosticWorker` 不可取消；旧账号库中 `source="vault"` 遗留记录在下一次发现身份不一致的刷新前仍保留旧 `vault_path` 显示；`quick_check` 可能在 OpenAI 回退模式下触发本地 vault 自动导入扫描（vault 非空时）；`_make_session` 的固定超时不受剩余总预算约束；`import_config` 先写账号后保存配置。

## 8. 复现命令

```powershell
# 1) 单元 + UI 测试（离线，使用本机 mock；QT_QPA_FONTDIR 可选）
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_PLATFORM = "offscreen"
$env:QT_QPA_FONTDIR = "C:/Windows/Fonts"
.venv\Scripts\python.exe -m pytest -q

# 2) 只跑 WorkBuddy 搜索/扫码相关测试
.venv\Scripts\python.exe -m pytest -q tests\test_core_workbuddy.py tests\test_core_search.py tests\test_ui_search.py
.venv\Scripts\python.exe -m pytest -q tests\test_ui_oauth.py

# 3) 截图用例（写 docs/screenshots；v1.2.0 已于 10:47 重跑：1 passed, 13 deselected in 3.58s）
$env:TEACHERHELPER_WRITE_SCREENSHOTS = "1"
$env:QT_QPA_PLATFORM = "offscreen"
$env:QT_QPA_FONTDIR = "C:/Windows/Fonts"
.venv\Scripts\python.exe -m pytest -q tests\test_ui.py -k screenshots

# 4) 14 条验收（自动 offscreen；可只跑 13/14 或指定运行目录）
$env:PYTHONIOENCODING = "utf-8"
$env:QT_QPA_FONTDIR = "C:/Windows/Fonts"
$env:TEACHERHELPER_ACCEPTANCE_RUN_DIR = ".test-assets/acceptance/search-final-run"
$env:TEACHERHELPER_ACCEPTANCE_CASES = "13,14"
.venv\Scripts\python.exe scripts\acceptance_check.py
# 或命令行：.venv\Scripts\python.exe scripts\acceptance_check.py --cases 13,14
# 全量 14 条：不设置 TEACHERHELPER_ACCEPTANCE_CASES / 不传 --cases

# 5) 构建产物原生窗口冒烟（需先完成 1.2.0 打包）
.venv\Scripts\python.exe scripts\smoke_portable.py --exe dist\TeacherHelper\TeacherHelper.exe
.venv\Scripts\python.exe scripts\smoke_portable.py --exe dist\TeacherHelper-1.2.0-win64.exe

# 6) 离线模型
pwsh -NoProfile -File scripts\download_models.ps1 -Destination D:\TeacherAgent\models -Model small
```

## 9. 历史记录

- **v1.1.0（2026-12-19）**：新增 WorkBuddy CN 扫码登录（segno 1.6.6）；全量 pytest 382 passed, 1 skipped in 59.74s（另有早期 59.47s 预跑）；`tests/test_ui_oauth.py` 33 项；截图于 23:03 以 v1.1.0 代码刷新 4 张（1 passed, 13 deselected, 3.52s）；验收脚本 v3 共 12 条 12/12 PASS，duration_s=112.75s（结果文件 `app_version="1.1.0"`、`timestamp="2026-12-19 23:13:44"`；更早的 110.02s / 110.48s 预跑 `app_version` 仍为 1.0.0，不作为最终证据）；运行目录 `.test-assets/acceptance/oauth-final-run`、日志 `.test-assets/oauth_final_acceptance_console.log`。旧构建产物与校验值已被 v1.2.0 取代，不再作为当前交付依据。
- **v1.0.0（2026-12-19）**：全量测试 324 passed, 1 skipped（46.99s / 47.75s / 47.64s）及复审修复后 331 passed, 1 skipped in 45.35s；旧截图 19:12 刷新 4 张；验收脚本 v2 共 10 条：实现子代理 10/10 PASS 69.31s、调度侧独立复跑 10/10 PASS 69.53s、复审修复后最终复跑 10/10 PASS 69.94s。真实 WorkBuddy 只读复核与真实 UI 离屏冒烟见 §5.2。
- **v1.0.0 早期冒烟披露（历史）**：首轮中间构建的 `smoke_portable.py` 未注入隔离配置，默认 `provider="workbuddy"` 且 vault 指向本机真实 vault，该次冒烟在临时数据目录导入了本机账号；随后已删除且无法回溯确认当时是否触发过 token 回写。之后的脚本已改为默认隔离离线配置。
