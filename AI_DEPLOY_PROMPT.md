# TeacherHelper — AI 一键部署提示词

> 把本文件整段交给 AI 编程助手（Claude Code / Codex / Cursor / Hermes 等），它即可在本机完成部署并启动。
> 完整说明见 `docs/AI_DEPLOY.md`。

```text
请把本仓库（TeacherHelper，Windows 桌面应用，PySide6 + Python 3.11）部署到本机并启动。要求：

1. 先读仓库根目录的 README.md、docs/DEPLOYMENT.md 和 scripts/deploy.ps1，确认部署步骤与依赖。
2. 把仓库放到本机一个不含空格/中文的路径（Windows 用户目录可能是中文，请用 D:\ 或 C:\ 下的英文目录）。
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
