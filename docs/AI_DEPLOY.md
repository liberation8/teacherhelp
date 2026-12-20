# AI 一键部署（把仓库交给 AI，一句话跑起来）

> 适用版本：TeacherHelper 1.2.0。目标：**把 GitHub 仓库地址丢给任意 AI 编程助手（Claude Code / Codex / Cursor / Hermes 等），复制下面的提示词，它就能把应用装好并启动**，全程无需人工翻文档。

---

## 1. 怎么用（三步）

1. 复制本页 §2 的整段提示词。
2. 在你的 AI 助手里粘贴，并把 `https://github.com/liberation8/teacherhelp` 换成你的实际仓库地址。
3. 让 AI 执行。它会在本机克隆仓库、装 Python 3.11、建虚拟环境、装依赖、下载离线语音模型、建数据目录、启动应用。

> 也可以直接让 AI 读仓库里的 `AI_DEPLOY_PROMPT.md`（与本页 §2 同一段文本）。

---

## 2. 提示词（整段复制）

```text
请把 https://github.com/liberation8/teacherhelp 这个 Windows 桌面应用（TeacherHelper，PySide6 + Python 3.11）
部署到本机并启动。要求：

1. 先读仓库根目录的 README.md、docs/DEPLOYMENT.md 和 scripts/deploy.ps1，确认部署步骤与依赖。
2. 把仓库克隆到本机一个不含空格/中文的路径（Windows 用户目录可能是中文，请用 D:\ 或 C:\ 下的英文目录）。
3. 运行仓库自带的一键部署脚本（PowerShell 7 优先，5.1 也可）：
   pwsh -NoProfile -ExecutionPolicy Bypass -File scripts\deploy.ps1
   该脚本会自动：找/装 Python 3.11 → 建 .venv → pip install -r requirements.txt（官方源失败自动换清华/阿里镜像）
   → 下载校验离线语音模型 vosk-model-small-cn-0.22 → 创建数据目录 D:\TeacherAgent → 启动应用。
   常用参数：-StorageDir <数据目录>  -SkipModel（不下载语音模型）  -NoLaunch（只装不启动）  -Force（重建环境）。
4. 如果脚本报错，按报错修复后重试；常见原因与处理见 docs/AI_DEPLOY.md 第 3 节。
5. 部署完成后告诉我：应用是否已启动、数据目录在哪、还差什么（API Key / WorkBuddy 扫码登录 / 语音模型）。
   不要替我填任何 API Key，也不要把密钥写进任何文件。

约束：
- 只做部署，不要改应用代码、不要跑测试套件、不要重新打包 exe。
- 不要删除仓库外的任何文件；数据目录只创建不覆盖。
- 每一步的真实输出都要贴给我，不要只给结论。
```

---

## 3. 脚本做了什么 / 报错怎么处理

| 步骤 | 脚本行为 | 失败时怎么办 |
| --- | --- | --- |
| 1 找 Python 3.11 | 依次检查 `.venv` → PATH 上的 `python`/`python3` → `py -3.11` → 常见安装目录 → uv 管理的 Python | 都没有时自动安装：`winget install Python.Python.3.11` → `uv python install 3.11` → 从 python.org 下 3.11.9 安装包静默安装 |
| 2 建虚拟环境 | `.venv\Scripts\python.exe`，已存在则复用 | 加 `-Force` 重建 |
| 3 装依赖 | `pip install -r requirements.txt`；`-Mirror auto` 时官方源失败自动换清华、阿里源 | 网络不通时先确认能否访问 pypi；公司网络可加 `-Mirror tsinghua` |
| 4 离线语音模型 | 调 `scripts\download_models.ps1` 下载 `vosk-model-small-cn-0.22`（约 44MB，带 SHA256 校验）到 `<数据目录>\models` | 下载失败只警告不中止：应用仍可用，只是语音识别不可用；可加 `-SkipModel` 跳过 |
| 5 数据目录 | 默认 `D:\TeacherAgent`，实际写入探针验证可写 | 目录不可写就换 `-StorageDir`；落在 C: 会警告（还原卡会清空） |
| 6 启动 | `python -m app --storage-dir <数据目录>` | 首次启动无配置属正常，进「设置」配账号 |

### 常见问题

- **`无法加载文件 ... 因为在此系统上禁止运行脚本`**：用 `pwsh -NoProfile -ExecutionPolicy Bypass -File ...` 调用，或直接双击 `scripts\一键部署.bat`（它已带 Bypass）。
- **`python 不是内部或外部命令`**：脚本会自动装 Python；若 winget 不可用，手动装 Python 3.11 x64 并勾选 "Add python.exe to PATH"。
- **pip 很慢/超时**：加 `-Mirror tsinghua`。
- **模型下载卡住**：`-SkipModel` 先跳过，之后单独跑 `pwsh -NoProfile -File scripts\download_models.ps1 -Destination D:\TeacherAgent\models`。
- **中文用户名导致路径异常**：仓库和数据目录都放到 `D:\` 下的英文路径（本机默认 `D:\TeacherAgent` 就是为此）。
- **SmartScreen 拦截**：源码部署不会触发；只有分发的 exe 会（未签名）。

---

## 4. 部署完还要做的两件事（脚本不做）

1. **配模型账号**：打开「设置」→
   - 方案 A（推荐）：WorkBuddy 反代 → 国内 CN →「扫码登录 / 添加账号」；
   - 方案 B：模型来源选「OpenAI 兼容」，填 Base URL（默认 `https://api.deepseek.com/v1`）、API Key、Model（默认 `deepseek-chat`）。
2. **配联网搜索**（可选）：默认已是 WorkBuddy（复用上面账号，无需 Key）；也可换 Tavily / 博查 / SearXNG / 维基百科。

详细功能与限制见 `README.md`、`docs/USER_GUIDE.md`。

---

## 5. 不想用 AI 也行

- 双击 `scripts\一键部署.bat`（等价于 `pwsh -NoProfile -File scripts\deploy.ps1`）。
- 或手动三步：装 Python 3.11 → `python -m venv .venv` → `.venv\Scripts\python.exe -m pip install -r requirements.txt` → `.venv\Scripts\python.exe -m app --storage-dir D:\TeacherAgent`。

---

## 6. 给 AI 的硬约束（为什么这么写）

- **不让 AI 跑测试/打包**：`pytest` 479 项约 66s，PyInstaller 构建约 3 分钟且产物 60MB+，部署不需要。
- **不让 AI 填 Key**：密钥只能由用户在 GUI 里输入，应用用 Windows DPAPI 加密保存；仓库里没有任何真实凭据。
- **不让 AI 改代码**：部署是只读仓库 + 写 `.venv`/数据目录；改代码属于开发任务，另说。
- **要求贴真实输出**：避免 AI 编造"已启动"的结论。
