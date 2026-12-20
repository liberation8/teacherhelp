# 部署运维手册（DEPLOYMENT）

> 适用版本：TeacherHelper 1.2.0（老师授课 AI 助手）。面向教室触控一体机、冰点还原（重启复原）环境与普通 Windows 10/11 x64 电脑。1.2.0 的 WorkBuddy 联网搜索复用同一账号体系（快路径 `/agenttool/v1/search`，仅返回摘要）；1.1.0 的 CN 扫码登录与 vault 可留空语义保持。

## 1. 部署前准备

| 项 | 要求 / 默认 |
| --- | --- |
| 系统 | Windows 10/11 x64；触摸屏分辨率 1920x1080（上课模式适配）；Win11 未专门实测 |
| 权限 | 普通用户即可；DPAPI 绑定**当前 Windows 用户**；安装/解压目录可写 |
| 数据分区 | 默认数据目录 `D:\TeacherAgent`（必须在**非还原**分区或 U 盘；见 §5） |
| 离线语音模型 | `vosk-model-small-cn-0.22`（约 43,898,754 B zip），由 `scripts/download_models.ps1` 下载到 `D:\TeacherAgent\models`（不随包） |
| WorkBuddy（可选） | 四种来源任选：**CN 扫码登录**（1.1.0，无需 vault）；本机 WorkBuddy vault（默认 `D:/dsh/workbuddy-vault`，含 `cn` / `global` 子目录）；之前导出的账号 JSON；带口令导出的配置。也可不留任何 WorkBuddy 账号，直接用 OpenAI 兼容回退；联网搜索选 WorkBuddy 时需要同一区域的可用账号 |
| 网络 | WorkBuddy 原生接入与联网搜索需能访问 `copilot.tencent.com`、`www.codebuddy.cn`（CN；扫码登录的 state/token/账号资料也在 `www.codebuddy.cn`）或 `www.workbuddy.ai`（Global）；OpenAI 回退需能访问配置的 Base URL；搜索（Tavily/博查/SearXNG/维基百科）与在线 ASR 视 provider。离线语音不需要网络 |
| 麦克风 | 教室一体机内置或外接麦克风；无麦可用键盘输入（自动降级） |

## 2. 推荐部署方式

### 2.0 源码一键部署（拿到仓库后最快）

```powershell
# 双击 scripts\一键部署.bat，或：
pwsh -NoProfile -ExecutionPolicy Bypass -File scripts\deploy.ps1
# 可选参数：-StorageDir D:\TeacherAgent  -SkipModel  -NoLaunch  -Force  -Mirror tsinghua
```

脚本自动完成：找/装 Python 3.11 → 建 `.venv` → `pip install -r requirements.txt`（官方源失败自动换清华/阿里镜像）→ 下载校验离线语音模型 → 建数据目录 → 启动应用；可重复运行。**AI 一键部署**：把 `AI_DEPLOY_PROMPT.md` 交给任意 AI 编程助手，说明见 `docs/AI_DEPLOY.md`。

### 2.1 绿色目录版（推荐）

```text
dist\TeacherHelper\TeacherHelper.exe
dist\TeacherHelper\_internal\      （Qt/Vosk/PortAudio 等 DLL 与 Python 运行时）
```

- 将整个 `TeacherHelper` 目录拷贝到教室机（或 U 盘）即可运行，无需安装。
- 也可分发 `dist\TeacherHelper-portable-win64.zip`（解压即用）。v1.2.0 构建命令：`pwsh -NoProfile -File scripts\build_exe.ps1`（单文件）与 `pwsh -NoProfile -File scripts\build_portable.ps1`（绿色目录 + zip）。产物名称为 `dist\TeacherHelper-1.2.0-win64.exe`、`dist\TeacherHelper\TeacherHelper.exe`、`dist\TeacherHelper-portable-win64.zip`；最终大小、SHA256、冒烟结果以 `dist\BUILD_INFO.txt` 与同目录 `.sha256` 为准（单文件实测见 §2.2）。
- 优点：启动快（隔离原生窗口冒烟见 `dist/BUILD_INFO.txt`）、DLL 可替换（符合 PySide6 LGPLv3 动态链接要求）、便于学校白名单处理。
- 升级：覆盖目录，保留数据目录不变。

### 2.2 单文件 exe（可选）

- 产物：`dist\TeacherHelper-1.2.0-win64.exe`（同目录 `.sha256` 与说明文件）。构建命令 `pwsh -NoProfile -File scripts\build_exe.ps1`；大小、哈希与隔离冒烟结果见下方实测与 `dist\BUILD_INFO.txt`。

- **v1.2.0 构建实测**：单文件 `dist\TeacherHelper-1.2.0-win64.exe` **63,976,491 B**，SHA-256 `956897602384dba45fdccc72df4972c8447a6339c269d7bb2cea8565fee451b2`（同目录 `.sha256` 97 B）；内嵌 `THIRD_PARTY_NOTICES.md` 18,907 B / SHA-256 `647d518d587ad377cc0a82a8e535a3108ba8122613bf8790a9f85e068f82c0b7` 与工作树一致；隔离冒烟 2 次：`openai` boot 1.81s / window 2.22s，`workbuddy` 空 vault boot 1.61s / window 2.02s。绿色目录版/zip 的最终大小、SHA-256 与最终隔离冒烟耗时见 `dist\BUILD_INFO.txt` 与同目录 `.sha256`（包内文档不写入 zip 自引用哈希）。
- 优点：单文件便于拷贝；缺点：首次启动需解压到临时目录（比绿色目录慢，数据见构建冒烟记录），更容易被 SmartScreen 拦截。
- 尚未签名，见 §8；完整验收未在 exe 内重跑（仅原生窗口冒烟）。

### 2.3 安装脚本（未验证）

`packaging/installer.iss` 为 Inno Setup 6 脚本（按用户安装到 `%LOCALAPPDATA%\Programs\TeacherHelper`），**未构建验证**，仅保留备查；建议使用绿色版。

## 3. 目录布局

### 3.1 应用目录（dist）

```text
dist/
├─ TeacherHelper/                  # 绿色目录版
│  ├─ TeacherHelper.exe
│  ├─ THIRD_PARTY_NOTICES.md
│  └─ _internal/                   # Python 运行时、PySide6/Qt DLL、Vosk/PortAudio、certifi、Pygments 等
├─ TeacherHelper-portable-win64.zip
├─ TeacherHelper-1.2.0-win64.exe
├─ TeacherHelper-1.2.0-win64.exe.sha256
├─ TeacherHelper-1.2.0-win64-说明.txt
├─ BUILD_INFO.txt                 # 构建时间、大小、哈希、冒烟结果（最终打包生成）
├─ THIRD_PARTY_NOTICES.md
└─ *.sha256                       # 各产物校验文件（构建脚本/交付生成）
```

### 3.2 数据目录（默认 `D:\TeacherAgent`）

```text
D:\TeacherAgent\
├─ config.json                          # 配置（密钥/账号以 dpapi:v1: 密文保存）
├─ logs\                                # 运行日志（不含密钥/token）
├─ workspaces.json                      # 工作区注册表（version 1）
├─ conversations\<workspace_id>\<conversation_id>.json
├─ workbuddy_accounts.json              # WorkBuddy 账号副本（DPAPI 密文；从 vault 导入、导入账号 JSON、带口令导入配置或扫码登录后生成）
├─ workbuddy_logout.json                # 已退出账号记录（region / account_id / 退出时间，无 token；用户点「退出账号」后生成，自动导入据此跳过该账号）
├─ workbuddy_device.json                # 随机设备 salt 与 conversation_id（首次 WorkBuddy HTTP 请求时生成）
├─ cache\workbuddy_catalog_<region>.json  # 模型目录缓存（成功拉取模型目录后生成）
└─ models\vosk-model-small-cn-0.22\     # 离线语音模型（脚本下载）
```

- 数据目录可在设置 →「存储路径」更改；更换时会校验新目录可写、复制旧配置并写路径指针（不自动搬移离线模型）。
- WorkBuddy 账号库在首次添加账号（vault 导入、账号 JSON 导入、带口令导入配置、扫码登录）后生成；OpenAI 回退模式且未配置 WorkBuddy 账号的冷启动不会生成 WorkBuddy 文件。导入或扫码后不再依赖 vault 即可聊天。1.1.0 起 `workbuddy.vault_dir` 在设置页可以留空：配置字段缺失或为 `null` 时回默认 `D:/dsh/workbuddy-vault`；保存时显式空串会被保留，表示不使用 vault，但仍可扫码登录、导入账号 JSON 或带口令配置；设置页提示「vault 目录为可选项，仅『从 vault 导入』时使用；OAuth 扫码登录和账号 JSON 导入无需填写。」界面截图（2026-12-20 10:47，v1.2.0 版）仍显示默认 vault 路径；设置页截图停在顶部，扫码登录按钮与联网搜索组新增的 WorkBuddy 选项不在画面内。v1.2.0 的 WorkBuddy 快路径搜索不会生成或修改 `workbuddy_device.json`、目录缓存或积分文件。设备标识与目录缓存分别在首次 WorkBuddy 请求、成功拉取目录后生成，缓存可删除并自动重建。

## 4. 离线语音模型

```powershell
pwsh -NoProfile -File scripts\download_models.ps1 -Destination D:\TeacherAgent\models -Model small
# 可选大模型（约 1.3GB）：-Model large
# 重新下载：加 -Force
```

- 默认小模型 `vosk-model-small-cn-0.22`：下载地址 `https://alphacephei.com/vosk/models/vosk-model-small-cn-0.22.zip`，zip 约 43,898,754 字节，SHA256 `3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba`，脚本下载后校验并解压。
- 模型不随安装包分发；无模型时语音项自检会提示，键盘输入不受影响。
- 离线模型只需放在非还原分区一次，重启不丢；也可放 U 盘并用绝对路径指向。

## 5. 冰点还原环境部署（数据持久化）

冰点还原/还原卡会清空系统盘（通常 C:）。**原则：应用与数据放非还原分区（如 D:）或 U 盘；若只能放 C:，每次还原后重新解压并恢复配置。**

### 5.1 持久化位置

| 内容 | 默认位置 | 还原影响 | 说明 |
| --- | --- | --- | --- |
| 应用（绿色版/单文件 exe） | 任意（可 C:） | C: 还原后丢失 | 重新解压/拷贝即可，或在 D: 也放一份 |
| 数据目录 | `D:\TeacherAgent` | D: 不还原则保留 | 必须放非还原分区/U 盘 |
| 离线语音模型 | `D:\TeacherAgent\models` | 保留 | 同上 |
| WorkBuddy 账号副本 | `<数据目录>\workbuddy_accounts.json`（DPAPI） | 保留 | DPAPI 绑定当前 Windows 用户与机器；vault 导入、账号 JSON、带口令导入与**扫码登录**的账号都在此文件，来源标记为 `vault` / `copy` / `oauth` |
| WorkBuddy 原 vault（可选） | `D:/dsh/workbuddy-vault`（或自定义；1.1.0 起可留空） | 可保留 | 只对从本机 vault 导入的账号生效：仅 token 刷新且身份校验 + CAS 通过时回写 `auth`；扫码、账号 JSON、带口令导入的账号不读取也不写回 vault。留空配置即禁用自动/手动导入，只靠 DPAPI 账号库 |
| WorkBuddy 联网搜索 | 复用 `<数据目录>\workbuddy_accounts.json`（DPAPI） | 随账号库保留 | 不单独落盘、不抓网页全文、不写设备/目录/积分/聊天文件；需要当前区域有可用账号，否则回退未核实百科入口 |
| 设备标识/目录缓存 | `<数据目录>\workbuddy_device.json`、`cache/` | 保留 | 删除后会自动重建 |

### 5.2 重启/还原后的恢复步骤

- **情况 A：系统盘 C: 被还原，D: 数据目录仍在（推荐配置）**
  1. 重新解压绿色版（或拷贝 exe）到 C:（或直接从 D: 运行）。
  2. 启动应用，确认数据目录 `D:\TeacherAgent` 与离线模型仍在；配置、会话、工作区、WorkBuddy 账号副本都随 D: 保留，无需重新导入。
  3. 若曾更改存储路径：路径指针若在 C: 会丢失，启动后在设置 →「存储路径」改回 `D:\TeacherAgent` 即可（旧配置仍在 D:）。
- **情况 B：数据目录也丢失（或换到另一台还原机器）**
  1. 把之前**带口令导出**的配置文件（含 API Key 与 WorkBuddy 账号）拷入 → 设置 →「导入配置…」→ 输入导出密码。
  2. 若没有带口令导出：重新填 OpenAI Key 等；WorkBuddy 可在有 vault 的机器重新「从 vault 导入账号」、重新「导入账号 JSON…」（均为游离副本，不绑定源 vault），或在本机重新**扫码登录**（仅 CN，要求网络可达 `www.codebuddy.cn` 与 `copilot.tencent.com`）。
  3. 重新下载离线模型（`scripts\download_models.ps1`）。
- **情况 C：D: 上保留了 vault（`D:/dsh/workbuddy-vault`）**
  - 只要设置里的 Vault 目录仍指向该 vault（非空）：即使账号副本丢失，首次请求/导入会自动从 vault 重新导入（`auto_import`），之后恢复；无需手动复制账号文件。前提：该 vault 属于当前 Windows 用户（能解密），否则从 WorkBuddy 客户端重新登录，或改用扫码登录/账号 JSON。若配置中 vault 为空串，则不会自动导入。
- **跨 Windows 用户/换机器**：DPAPI 密文无法解密，`workbuddy_accounts.json` 与 `config.json` 里的密文不可直接搬用。请使用**带口令导出**的配置（含账号与 Key），或在新机器/新用户重新从 vault 导入。带口令导入的 WorkBuddy 账号强制为游离副本（`source="copy"`、无 vault 路径），不会读取或回写新机器上的任何 vault。**不要声称跨机器 DPAPI 可用。**

### 5.3 多账号与换机

- 账号来源：本机 vault 导入（`source="vault"`）、账号 JSON 导入/无口令账号文件（`source="copy"`）、带口令配置导入（账号强制为游离 `source="copy"`、清空 `vault_path`）、CN 扫码登录（`source="oauth"`、无 `vault_path`）。同一区域同一 `account_id` 的再次导入/扫码会替换旧条目。
- 一台机器可添加多个 WorkBuddy 账号（CN 与 Global 分别列出）；设置页选择「自动选择第一个可用」或指定账号；主页积分胶囊分别显示 CN/Global 余额，弹窗列出各账号只读余额。扫码登录只支持 CN，且不会改变「模型来源」。
- 账号只读操作，不签到、不自动换号；积分耗尽（14018/402）需等待重置/充值或换账号/模型，或切 OpenAI 回退。
- 联网搜索（v1.2.0）：设置 →「联网搜索」选 `WorkBuddy（复用 WorkBuddy 账号）`（新配置默认），使用 WorkBuddy 组当前区域与 `account_id`（空 = 该区第一个可用账号），与模型来源独立；无需 API Key。只调用 `POST {chatBase}/agenttool/v1/search` 快路径，不调用 agentic 搜索、不做综述、不抓全文、不新增积分扣费展示。会话失效时刷新令牌并重试搜索一次；总超时预算为「搜索超时」（1–60 秒，默认 8 秒）。旧配置若保存为 `none`，加载时检测到可用 WorkBuddy 账号会自动迁移为 `workbuddy`（只读检查，不导入 vault、不联网）；显式选择维基/Tavily/博查/SearXNG 的保持不变。
- 换机/跨 Windows 用户：`workbuddy_accounts.json` 的 DPAPI 密文**不能**直接拷贝使用。可带口令导出（含账号）→ 新机导入密码 → 账号经本机 DPAPI 重新加密保存；或新机有 vault 时重新从本机 vault 导入；或在新机重新 CN 扫码登录。只有本机 vault 导入保留 vault 绑定；扫码与配置/账号 JSON 导入均为游离副本。
- 导出不含本机专属的 `vault_path`/`source`；仅带口令导出才含 WorkBuddy 账号；不带口令导出不含任何密钥/账号。
- 刷新回写边界：仅对 `source="vault"` 且 `vault_path` 非空的本地导入账号生效；`oauth` 与 `copy` 账号刷新时只更新本机 DPAPI 副本。应用不会删除/修改 vault 其余内容；token 刷新前先校验 region、account_id、双方均非空时的 uid 一致，且仅当 vault 文件仍是同一 refreshToken 时按 CAS 原子写回 `auth` 字段；身份不一致则跳过采用与写回，并把本机记录降级为游离副本（`source="copy"`、清空 `vault_path`）。

## 6. 触摸与全屏（上课模式）

- 顶栏「上课模式」或 **F11** 进入；**Esc** 或 F11 退出。
- 上课模式：字号 ≥24px、高对比，隐藏左侧边栏、风险提示/回退徽标、积分胶囊、模型下拉，保留核心授课控件；适配 1920x1080 触摸屏。
- 触控目标为按钮/大输入框；Enter 发送、Shift+Enter 换行（虚拟键盘可用）。
- 如需开机自启：在启动文件夹放 `start_portable.bat` 或 exe 快捷方式（由学校自行配置）。
- 多显示器与其它分辨率未专门适配（已知限制）。

## 7. 麦克风与语音

- 首次使用确认 Windows 隐私设置允许桌面应用访问麦克风。
- 默认离线 Vosk 中文小模型；识别结果只填入输入框，不自动发送。
- 无麦克风、权限被拒或识别失败：界面提示「已降级为键盘输入…」，可继续键盘输入。
- 也可在设置 →「语音识别」切 `online`（OpenAI Whisper 兼容，需网络与 Key）或 `disabled`（关闭）。

## 8. SmartScreen、签名与防病毒

- 产物 exe **未签名**（无代码签名证书）：首次运行可能被 Windows SmartScreen 拦截，点「更多信息」→「仍要运行」；学校可将程序目录加入白名单/关闭对已知文件的提示。
- 单文件 exe 因自解压行为比绿色目录更容易被拦截，建议优先分发绿色目录版。
- 应用不联网上报（无遥测），但使用 WorkBuddy / OpenAI / 搜索 / 在线 ASR 时会直连对应上游，请按学校网络策略放行。

## 9. 网络与代理

- WorkBuddy 原生接入需放行：`copilot.tencent.com`、`www.codebuddy.cn`（CN）、`www.workbuddy.ai`（Global/CN 配置）。
- WorkBuddy 联网搜索（v1.2.0）：CN 走 `POST https://copilot.tencent.com/agenttool/v1/search`，Global 走 `POST https://www.workbuddy.ai/agenttool/v1/search`；请求体仅 `query` 与 `max_results`，不抓取来源网页全文。登录失效时的令牌刷新仍走 `/v2/plugin/auth/token/refresh`。
- OpenAI 兼容回退：放行配置的 Base URL（默认 `api.deepseek.com`）；在线 ASR：`api.openai.com` 或自定义；搜索：Tavily/博查/SearXNG/维基百科。
- 扫码登录（1.1.0，仅 CN）：发起会话 `POST /v2/plugin/auth/state?platform=workbuddy`、轮询 `GET /v2/plugin/auth/token?state=…`、读取账号资料 `/v2/plugin/account`（旧 `/v2/plugin/login/account` 回退），均走 `https://www.codebuddy.cn`，需要能访问该域名；随后聊天仍走 `copilot.tencent.com`。可在手机微信/QQ 扫码，或在同机浏览器打开登录链接后扫码；Global（`www.workbuddy.ai`）不支持扫码登录。
- 二维码由内置 **segno 1.6.6**（纯 Python，BSD-3-Clause）生成，已随 1.1.0 应用打包，无需单独安装依赖。
- 应用使用系统代理（httpx 默认环境变量/系统设置）；如学校需显式代理，在系统级设置或 `HTTPS_PROXY` 环境变量配置后启动。
- 无网络时：离线语音仍可用；模型请求报错并给出可读提示；无搜索只给 1 条未核实百科搜索入口。

## 10. FAQ

**Q1：WorkBuddy 是什么？是官方功能吗？**
WorkBuddy 反代为本项目对 dsh-connect-workbuddy 协议的独立 Python 实现（非官方接入），读取本机 WorkBuddy vault 账号后直接调用上游端点。上游收紧可能导致不可用或账号封禁，仅供个人学习；界面有风险声明。可随时切回 OpenAI 兼容。

**Q2：为什么设置默认 vault 是 `D:/dsh/workbuddy-vault`？**
这是默认路径；可在设置 → WorkBuddy 组修改为实际 vault 目录（其下有 `cn`/`global` 子目录）。导入时只读取，不会删除或修改 vault 文件；仅后续 token 刷新且身份校验 + CAS 通过时会回写该账号文件的 `auth`。

**Q3：导入后还需要原 vault 吗？**
不需要（聊天、模型目录、积分读取都用本机 DPAPI 账号副本）。只有从本机 vault 导入的账号在 token 刷新时，若原 vault 仍在、身份一致且 refreshToken 未变，才会按 CAS 回写 `auth`；原 vault 删除也不影响使用。通过账号 JSON 或带口令配置导入的游离副本完全不使用任何 vault。

**Q4：账号 token 存在哪里？安全吗？**
存在 `<数据目录>/workbuddy_accounts.json`，值为 Windows DPAPI 加密（当前用户）。不会出现在界面、日志、无口令导出中；带口令导出才会把它加密进 `secrets`（且不含 `vault_path`/`source`）。换用户/换机器无法解密，需要口令导出导入或重新从 vault 导入；带口令导入后的账号是游离副本。

**Q5：能自动签到/换号/多账号轮换吗？**
不能，也不内置。积分弹窗是只读；不签到、不自动换号、无账号池；也没有生图/生视频/CLI。多个账号可在设置中手动选择。

**Q6：积分显示 `积分 --` 或弹窗刷新失败？**
常见于企业账号（企业计费解析支持有限）、网络/令牌问题或未选账号。点弹窗「刷新」；查看关于页 WorkBuddy 自检；不影响聊天与模型目录。

**Q7：提示 14018 积分不足？**
上游业务码 14018/HTTP 402，表示积分耗尽，应用不会重试。等待重置/充值，换免费模型或其它账号，或在设置中切到 OpenAI 兼容回退。

**Q8：提示 401/403 或「登录凭证已失效」？**
应用会尝试一次 token 刷新；若仍失败，请在 WorkBuddy 客户端重新登录后重新「从 vault 导入账号」或导入账号 JSON。

**Q9：旧 vault 会被改动吗？**
只对从本机 vault 导入的账号（`source="vault"`）且仅在 token 刷新时可能回写：先校验 vault 文件的 region、account_id 与双方均非空时的 uid 一致；一致且 refreshToken 与刷新前相同才原子回写 `auth`（含新 token/过期时间）与 `refreshedAtMs`；若 vault 已被其它进程更新，则不回写、改用其较新令牌；若身份不一致，则跳过采用与写回并降级为游离副本。账号 JSON / 带口令配置导入的账号从不读取或写回任何 vault。

**Q10：多个账号与换机怎么处理？**
见 §5.3。简言之：带口令导出（含账号）→ 新机导入（得到游离副本）；或新机有 vault 直接重新从本机 vault 导入（保留 vault 绑定）；无口令导出不含账号与 Key。

**Q11：冰点还原后聊天记录和 WorkBuddy 账号还在吗？**
若数据目录（`D:\TeacherAgent`）在非还原分区，重启后仍在（账号副本为 DPAPI，同机同用户可解密）。若系统盘还原且数据目录在 C:，需重新解压应用，再用带口令导出恢复或重新导入 vault/填 Key。数据目录也丢且无导出：会话、工作区与配置无法恢复。

**Q12：还原后 WorkBuddy 要不要重新导入？**
D: 数据目录保留：不需要。只保留 vault：首次使用会自动从 vault 导入（同用户可解密；这类导入保留 vault 绑定，token 刷新时可能按规则回写）。都没有：需带口令导出配置（导入后为游离副本）或重新登录 WorkBuddy 再从 vault 导入。

**Q13：exe 被 SmartScreen 拦截 / 杀软报毒？**
未签名导致；选择「仍要运行」或加白名单；优先用绿色目录版。杀软误报可提交样本或排除程序目录。

**Q14：没有搜索 Key 为什么没有来源？**
v1.2.0 新配置默认使用 **WorkBuddy 联网搜索**，不需要搜索 API Key，只需当前区域有可用 WorkBuddy 账号；若没有账号、登录失效或请求失败，会回退 1 条百度百科搜索入口并标注「搜索入口，未核实条目」。若显式选择「无（不联网搜索）」，自检搜索项为「跳过」；选择 Tavily/博查/SearXNG/维基百科时才需要各自配置。

**Q15：PDF 附件为什么不能勾选？**
PDF 暂不支持，请转换为 txt/docx 或把文字直接粘贴到输入框。附件全文只进模型请求，不在界面显示；单文件 8,000 字符、总 16,000 字符上限，超长截断。

**Q16：如何切换回 OpenAI 兼容？**
设置 →「WorkBuddy 反代（主页）」→ 模型来源选「OpenAI 兼容（高级/回退）」→ 在「模型 API」填 Base URL / API Key / Model → 保存。主页出现回退徽标，请求走 OpenAI 风格的 `/chat/completions`。

**Q17：离线模型放哪里？**
默认 `D:\TeacherAgent\models\vosk-model-small-cn-0.22`；运行 `scripts\download_models.ps1 -Destination D:\TeacherAgent\models` 下载。也可在设置里改成绝对路径/U 盘路径。

**Q18：应用会联网上报数据吗？**
不会。无遥测、无自建服务器；仅在提问/搜索/识别时直连你配置的上游服务。

**Q19：1.1.0 的扫码登录怎么用？哪些区域支持？**
只有国内 CN 账号支持。在设置 → WorkBuddy 组点「扫码登录 / 添加账号」，或在主页积分弹层点「扫码登录」；用手机微信/QQ 扫码或点「在浏览器打开」完成授权。应用约每 2 秒轮询一次，约 10 分钟会话有效，成功后自动添加并选中账号（约 0.8 秒后关闭对话框），并写入 `source="oauth"`。Global 不会弹出登录框，只提示仅支持 CN；Global 请用 vault/JSON 导入。扫码不会把模型来源从 OpenAI 切回 WorkBuddy。

**Q20：二维码过期、一直等待或提示网络异常？**
过期时点「重新生成二维码」；等待期间网络瞬断、429 或 5xx 会显示「网络异常，正在重试…」并继续轮询，长时间异常可取消后重新生成。轮询只在 mock/loopback 上验证过，真实公网上游 OAuth 行为未实测（见 `docs/ACCEPTANCE.md` 未覆盖项）。

**Q21：扫码后提示「无法识别这个账号」？**
上游账号资料与登录令牌里都没有可用身份信息时会出现，账号不会被保存；请重新生成二维码再扫，或改用 vault/JSON 导入。

**Q22：扫码添加的账号换机器或重装后还能直接用吗？**
不能靠复制 `workbuddy_accounts.json`：它用当前 Windows 用户的 DPAPI 加密。请重新扫码登录，或用带口令导出的配置/账号 JSON 导入（导入后重新以本机 DPAPI 加密），或从新机的 vault 导入。扫码账号的 token 刷新只更新本机 DPAPI 副本，不读写任何 vault；导出配置不含 `source`/`vault_path`，导入后标记为 `copy`。

**Q23：vault 目录可以留空吗？**
可以（1.1.0 起）。`vault_dir` 为显式空串表示不使用 vault，只使用本机 DPAPI 账号（扫码/账号 JSON/带口令导入）；此时点「从 vault 导入账号」会提示先填 vault 目录。字段缺失或 `null` 会回到默认 `D:/dsh/workbuddy-vault`；旧截图/旧配置里看到的默认路径不表示强制使用 vault。

**Q24：v1.2.0 的 WorkBuddy 联网搜索需要单独配置 Key 吗？会多扣积分吗？**
不需要 Key。设置 →「联网搜索」→ Provider 选「WorkBuddy（复用 WorkBuddy 账号）」后，复用「WorkBuddy 反代（主页）」组的区域与当前账号（`account_id` 为空时用该区域第一个可用账号），即使模型走 OpenAI 兼容回退也可使用。它只调用快路径 `/agenttool/v1/search` 返回搜索摘要，不调用 agentic 搜索/综述、不抓网页全文，也不新增搜索积分或扣费展示；应用不读写设备标识、目录缓存或积分文件（登录失效时的令牌刷新按既有规则处理）。实际是否计费以 WorkBuddy 上游为准。

**Q25：WorkBuddy 搜索提示登录失效、失败、超时或积分不足怎么办？**
失效（HTTP 401 或响应含 `12153` / `Offline user session not found`）时会刷新令牌一次并重试搜索一次；第二次仍失效提示重新扫码登录或导入账号。刷新失败已脱敏为固定原因（请求过于频繁/服务繁忙/请求失败）且不再重试；直接搜索的 429、服务繁忙、网络失败自动重试一次；积分不足（14018/402）不重试；整次搜索共享「搜索超时」预算（默认 8 秒，1–60 秒可调），耗尽提示「WorkBuddy 搜索请求超时，请稍后重试。」。以上失败都会回退 1 条未核实百度百科搜索入口，也可改选 Tavily/博查/SearXNG/维基百科。

**Q26：旧配置里联网搜索是「无」，升级后为什么变成 WorkBuddy？**
仅当已保存配置的搜索 provider 为 `none` 且加载时检测到当前数据目录/vault 有可用 WorkBuddy 账号，`ConfigManager.load()` 会只读检查并自动迁移为 `workbuddy`（不导入 vault、不写账号库、不联网），保存失败也只记警告、内存中仍生效。显式选择 `wikipedia`/`tavily`/`bocha`/`searxng` 的配置不会迁移；导入/导出与 `from_dict` 也不迁移，非法值回退 `none`。不想要联网搜索可在设置里改回「关闭（仅显示未核实搜索入口）」。

**Q27：v1.2.0 的产物和 v1.1.0 有什么不同？**
版本号与内置文档更新；新增 WorkBuddy 快路径联网搜索与相应设置/诊断/测试；无新增第三方依赖（segno 1.6.6 与 dsh-connect-workbuddy 5.41.0 MIT 声明保留）。产物名称见 §2 与 `dist/BUILD_INFO.txt`，旧 1.1.0 产物已归档，不应继续分发。

---

相关文档：`README.md`（构建与测试命令）、`docs/USER_GUIDE.md`（使用细节）、`docs/ARCHITECTURE.md`（WorkBuddy 协议与数据流）、`docs/ACCEPTANCE.md`（测试/验收证据与未覆盖项）、`THIRD_PARTY_NOTICES.md`（许可与上游声明）。
