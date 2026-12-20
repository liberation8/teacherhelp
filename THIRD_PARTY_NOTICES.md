# 第三方组件与许可声明（THIRD_PARTY_NOTICES）

> 适用版本：TeacherHelper 1.2.0（老师授课 AI 助手）。  
> 本文列出本项目使用的第三方组件、版本、许可与用途。版本以 `requirements.txt` / `requirements-dev.txt` 的锁定值为准。  
> 自 1.0.0 起，应用新增 WorkBuddy 原生反代接入；1.1.0 新增 WorkBuddy CN 扫码登录；1.2.0 新增 WorkBuddy 快路径联网搜索（复用同一账号）。其协议、扫码登录流程与搜索请求格式参考 MIT 许可项目 **dsh-connect-workbuddy 5.41.0**（Copyright (c) 2026 LaoDing）并改写为纯 Python 最小化移植，许可与归属见 §1.1。1.1.0 新增第三方组件 **segno 1.6.6**（BSD-3-Clause，二维码渲染），许可原文见 §1.2；v1.2.0 未新增第三方依赖。  
> 本项目**不包含 GPL/AGPL 应用代码**；PyInstaller 仅作为构建工具使用（其许可含特别例外，允许构建并分发非自由程序）；PySide6 以 LGPLv3 **动态链接**方式使用。

---

## 1. 应用内（随绿色版分发）的第三方组件

| 组件 | 版本 | 许可 | 用途 | 许可文本 / 项目地址 |
| --- | --- | --- | --- | --- |
| **PySide6-Essentials** | 6.12.1 | LGPL-3.0-only（或 GPL-2.0-only / GPL-3.0-only 三选一）；本项目按 **LGPLv3 动态链接**使用 | Qt for Python 核心运行时与 Qt 库（QtCore/QtGui/QtWidgets 等） | https://www.gnu.org/licenses/lgpl-3.0.html · https://doc.qt.io/qt-6/licensing.html · https://code.qt.io/cgit/pyside/pyside-setup.git/ |
| **shiboken6** | 6.12.1 | 同上（LGPL-3.0-only / GPL-2.0-only / GPL-3.0-only） | PySide6 绑定生成器运行时 | 同上 |
| **Qt 6（随 PySide6 分发）** | 6.12.x | LGPLv3（动态链接） | GUI 控件、事件循环、图形、网络基础库 | https://www.qt.io/licensing/open-source-lgpl-obligations · https://download.qt.io/ |
| **Vosk** | 0.3.45 | Apache License 2.0 | 离线语音识别（含 `libvosk.dll`、`libgcc_s_seh-1.dll`、`libstdc++-6.dll`、`libwinpthread-1.dll`） | https://www.apache.org/licenses/LICENSE-2.0 · https://github.com/alphacep/vosk-api |
| **Vosk 中文模型（不随包分发，由脚本或手动下载）** | `vosk-model-small-cn-0.22`（可选大模型 `vosk-model-cn-0.22`） | Apache License 2.0 | 离线中文语音识别模型（用户另行下载） | https://alphacephei.com/vosk/models · https://github.com/alphacep/vosk-api |
| **sounddevice** | 0.5.6 | MIT License | 麦克风录音（PortAudio 绑定） | https://github.com/spatialaudio/python-sounddevice/blob/master/LICENSE |
| **PortAudio（随 sounddevice 分发的 DLL）** | 随 sounddevice 0.5.6 捆绑 | MIT 风格许可（PortAudio License） | 音频设备 I/O（`_sounddevice_data/portaudio-binaries/`） | https://www.portaudio.com/license.html |
| **requests** | 2.34.2 | Apache License 2.0 | vosk 的依赖（HTTP 客户端） | https://github.com/psf/requests/blob/main/LICENSE · https://www.apache.org/licenses/LICENSE-2.0 |
| **urllib3** | 2.8.1 | MIT License | requests 的依赖 | https://github.com/urllib3/urllib3/blob/main/LICENSE.txt |
| **charset-normalizer** | 3.5.3 | MIT License | requests 的依赖（字符集检测） | https://github.com/jawah/charset_normalizer/blob/master/LICENSE |
| **idna** | 3.22 | BSD-3-Clause | requests / httpx / anyio 的依赖（国际化域名） | https://github.com/kjd/idna/blob/master/LICENSE.md |
| **certifi** | 2026.11.20 | MPL-2.0（其内置 CA 证书包为 Mozilla Public License 2.0） | 提供 CA 根证书包（`cacert.pem`），用于 HTTPS 校验 | https://github.com/certifi/python-certifi/blob/master/LICENSE · https://www.mozilla.org/MPL/2.0/ |
| **srt** | 3.5.3 | MIT License | vosk 的依赖（字幕格式处理） | https://github.com/cdown/srt/blob/develop/LICENSE |
| **tqdm** | 4.70.2 | MPL-2.0 AND MIT | vosk 的依赖（进度条） | https://github.com/tqdm/tqdm/blob/master/LICENCE |
| **colorama** | 0.4.6 | BSD-3-Clause | tqdm 的依赖（Windows 终端颜色） | https://github.com/tartley/colorama/blob/master/LICENSE.txt |
| **websockets** | 17.4 | BSD-3-Clause | vosk 的依赖（流式接口） | https://github.com/python-websockets/websockets/blob/main/LICENSE |
| **cffi** | 2.1.1 | MIT（PyPI 元数据标注 MIT-0） | vosk / sounddevice / cryptography 的依赖（C 扩展调用） | https://github.com/python-cffi/cffi/blob/main/LICENSE |
| **pycparser** | 3.12 | BSD-3-Clause | cffi 的依赖（C 语法解析） | https://github.com/eliben/pycparser |
| **cryptography** | 51.0.1 | Apache-2.0 OR BSD-3-Clause | AES-256-GCM、PBKDF2-SHA256（配置导出加密） | https://github.com/pyca/cryptography/blob/main/LICENSE · https://www.apache.org/licenses/LICENSE-2.0 |
| **segno** | 1.6.6 | BSD-3-Clause（Copyright (c) 2016 - 2025, Lars Heuer） | 纯 Python 二维码生成（WorkBuddy 扫码登录对话框，懒加载） | https://github.com/heuer/segno · 许可全文见 §1.2 |
| **httpx** | 0.29.0 | BSD-3-Clause | 大模型与搜索的 HTTPS/流式请求 | https://github.com/encode/httpx/blob/master/LICENSE.md |
| **httpcore** | 1.0.9 | BSD-3-Clause | httpx 的底层传输层 | https://github.com/encode/httpcore/blob/master/LICENSE.md |
| **h11** | 0.16.0 | MIT License | httpcore 的依赖（HTTP/1.1 协议） | https://github.com/python-hyper/h11/blob/master/LICENSE.txt |
| **anyio** | 4.16.0 | MIT License | httpx 的依赖（异步/线程抽象） | https://github.com/agronholm/anyio/blob/master/LICENSE |
| **typing_extensions** | 4.16.0 | PSF-2.0（Python Software Foundation License 2.0） | anyio 的依赖（类型标注兼容层） | https://github.com/python/typing_extensions/blob/main/LICENSE |
| **Markdown** | 3.11.4 | BSD-3-Clause | 回答 Markdown → HTML 渲染 | https://github.com/Python-Markdown/markdown/blob/master/LICENSE.md |
| **Pygments** | 2.21.0 | BSD-2-Clause | 代码块语法高亮 | https://github.com/pygments/pygments/blob/master/LICENSE |
| **Python（CPython 运行时）** | 3.11.15 | PSF License Agreement（PSF-2.0） | 打包进绿色版的 Python 运行时与标准库 | https://docs.python.org/3.11/license.html |

说明：

- 上述组件通过 `pip` 以未修改的库形式引入并由 PyInstaller 打包（onedir 模式下 Qt/Vosk/PortAudio 等以独立 DLL 文件存在）。
- 许可文本链接指向各项目公开的许可证页面；分发时如学校/法务需要，可随包附带对应许可全文（PyPI 包内的 `*.dist-info/LICENSE` 文件，或按上述链接下载）。
- `certifi` 以 MPL-2.0 许可分发；本项目仅原样使用 `cacert.pem` 并随包附带，未修改其文件。

### 1.1 WorkBuddy 反代协议实现（`app/core/workbuddy.py`）

| 项目 | 版本 | 许可 | 上游仓库 | 用途 |
| --- | --- | --- | --- | --- |
| **dsh-connect-workbuddy** | 5.41.0 | MIT License（Copyright (c) 2026 LaoDing） | https://github.com/dingminhua/dsh-connect-workbuddy | WorkBuddy 协议端点与请求头/用户代理、模型目录与积分倍率、积分与套餐、SSE 流式处理、快路径搜索请求（`/agenttool/v1/search`）思路的最小化 Python 移植参考 |

**归属与复用说明**：

- 本项目 `app/core/workbuddy.py` 是对 dsh-connect-workbuddy 5.41.0 中协议行为的**独立 Python 重写**，参考了其 `lib/host-heartbeat-DfPuoYn7.js` 与 `lib/index.js` 所体现的：WorkBuddy 协议端点路径与区域基础地址、`User-Agent` / 客户端请求头与设备标识构造、模型目录字段与 `creditMultiplier`（含 `x`/`X` 倍率文本）解析规则、积分/套餐（个人 billing 与企业 usage）字段解析规则、SSE 流式数据解析与结束判定思路。
- 未复制其 JavaScript 源码文件，未随本项目分发其代码或二进制；运行时不依赖 DSH、Node.js、WorkBuddy App 或任何常驻服务。
- **扫码登录流程参考**：v1.1.0 的 CN 扫码登录（`/v2/plugin/auth/state`、`/v2/plugin/auth/token`、`/v2/plugin/account` 及旧 `/v2/plugin/login/account` 回退、资料与 JWT 身份回退）亦参考该 MIT 项目并改写为纯 Python；二维码 PNG 由独立第三方库 **segno**（BSD-3-Clause，§1.2）生成，不是复制上游代码。本项目仍属非官方接入，见 §4。
- **WorkBuddy 联网搜索（v1.2.0）**：`app/core/workbuddy.py` 的 `web_search` / `_search_valid_url` 与 `app/core/search.py` 的 `_fetch_workbuddy` / `_parse_source_url` 只参考该项目的快路径 `POST {chatBase}/agenttool/v1/search` 请求形状（`{"query", "max_results"}` 与三个业务头）及 URL 结果字段；仅 Python 标准库 + `httpx` 重写，不调用上游 `agentic_search`，不做综述或全文抓取，不复制其源码。
- **本项目的改动**：全部改写为 Python 实现（标准库 + `httpx` + `segno`）。WorkBuddy 搜索只复用既有账号令牌与区域，不读写 `workbuddy_device.json`、目录/积分/聊天缓存，不新增搜索积分扣费展示。WorkBuddy 账号（`source` 为 `vault`/`copy`/`oauth`）通过 Windows DPAPI 仅加密保存在本机账号副本（`<数据目录>/workbuddy_accounts.json`）中；从本机 vault 导入的账号（`source="vault"`）仅在发生 token 刷新、身份校验（region/account_id/uid）一致且 vault 仍为原 refreshToken 时按 CAS 原子回写 vault 的 `auth` 字段。扫码登录账号（`source="oauth"`，`vault_path=""`）与从账号 JSON 或配置导出/导入得到的账号（`source="copy"`、`vault_path=""`）不读取也不写回任何 vault，刷新只更新 DPAPI 副本并保留 `source`；导出不含本机 `vault_path`/`source`，导入一律强制为 `copy`；不在界面、日志或未加密导出中出现明文 token、OAuth 登录链接或 state。不内置账号池、自动换号、签到、生图、生视频、CLI 等功能。
- 上游项目的 MIT 许可全文如下：

```text
MIT License

Copyright (c) 2026 LaoDing

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### 1.2 segno 1.6.6（BSD-3-Clause）

- 项目：segno（纯 Python QR Code / Micro QR Code 生成器）1.6.6；Copyright (c) 2016 - 2025, Lars Heuer；BSD-3-Clause。
- 用途：`app/ui/oauth_dialog.py` 的 `WorkBuddyLoginDialog` 渲染扫码登录二维码（`wbLoginQrLabel`），仅在对话框打开时懒加载；未修改其源码。
- 许可全文（取自本机 `.venv/Lib/site-packages/segno-1.6.6.dist-info/licenses/LICENSE`）：

```text
Copyright (c) 2016 - 2025, Lars Heuer
All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice,
   this list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its contributors
   may be used to endorse or promote products derived from this software
   without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
```

---

## 2. 仅用于开发 / 测试 / 构建的工具（不随应用作为应用代码分发）

| 组件 | 版本 | 许可 | 用途 |
| --- | --- | --- | --- |
| **PyInstaller** | 6.22.3 | GPL-2.0-or-later，**附特别例外**：允许使用 PyInstaller 构建并分发非自由（非 GPL）程序 | 仅作为构建工具生成绿色版目录与 zip；其产物不受 GPL 约束 | 
| pyinstaller-hooks-contrib | 2026.11 | Apache-2.0 / GPL-2.0（hooks 集合） | PyInstaller hooks（仅构建） |
| altgraph | 0.17.5 | MIT License | PyInstaller 依赖（仅构建） |
| pefile | 2024.8.26 | MIT License | PyInstaller 依赖（仅构建） |
| pywin32-ctypes | 0.2.3 | BSD-3-Clause | PyInstaller 依赖（仅构建） |
| **pytest** | 9.2.0 | MIT License | 自动化测试（仅开发） |
| **pytest-qt** | 4.5.0 | MIT License | Qt 界面测试（仅开发） |
| iniconfig | 2.3.1 | MIT License | pytest 依赖（仅开发） |
| pluggy | 1.7.0 | MIT License | pytest 依赖（仅开发） |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | pytest / PyInstaller 依赖（仅开发） |
| **Pillow** | 13.0.0 | MIT-CMU（HPND） | 仅用于 `scripts/make_icon.py` 生成图标（不随应用分发） |

PyInstaller 许可例外说明：<https://pyinstaller.org/en/stable/license.html>（"GPLv2-or-later with a special exception which allows to use PyInstaller to build and distribute non-free programs"）。本项目的应用代码为独立实现，不因使用 PyInstaller 而被 GPL 覆盖；同时也未从 PyInstaller 源码中复制任何代码到本项目。

---

## 3. 许可合规说明（应用分发时）

1. **PySide6 / shiboken6 / Qt（LGPLv3，动态链接）**
   - 本项目以 LGPLv3 方式动态链接 Qt：PyInstaller onedir 包中 Qt 动态库（如 `Qt6Core.dll`、`Qt6Gui.dll`、`Qt6Widgets.dll` 等）与可执行文件分离，位于 `_internal\` 内（具体子目录由 PyInstaller 决定）；未修改 Qt/PySide6/shiboken6 源码。
   - 随包提供本声明（含 LGPLv3 许可链接）。如需 LGPLv3 完整文本，可随包附带 <https://www.gnu.org/licenses/lgpl-3.0.txt> 与 <https://www.gnu.org/licenses/gpl-3.0.txt>（GPLv3 为 LGPLv3 的补充）。
   - **允许用户替换 Qt 库**：如需替换为你自行编译或从 Qt 官方获取的兼容版本，可直接替换 `_internal\` 下对应的 PySide6/shiboken6/Qt DLL 文件（保持 ABI 兼容的版本），无需重新链接应用。PySide6/shiboken6 与 Qt 的源码可从 <https://code.qt.io/cgit/pyside/pyside-setup.git/> 与 <https://download.qt.io/> 获取。
   - 本项目未对 Qt 做修改；因此不触发 LGPLv3 对修改部分的源码披露义务（即便修改，也应仅需披露修改）。
2. **Vosk（Apache-2.0）**：随包附带本声明与 Apache-2.0 链接；如分发完整的 Apache-2.0 文本，可从 <https://www.apache.org/licenses/LICENSE-2.0.txt> 获取。离线模型不随包分发，由用户下载（模型同 Apache-2.0）。
3. **MPL-2.0 组件（certifi、tqdm）**：以未修改文件形式使用；Mozilla Public License 2.0 的源码获取与许可说明见组件链接。
4. **其他宽松许可（MIT/BSD/Apache-2.0/PSF）**：保留版权与许可声明（本文件 + 包内 LICENSE 文件）。
5. **无 GPL 应用代码**：本应用源码（`app/`、`scripts/`、`packaging/`、文档）不包含 GPL/AGPL 代码，也未复制任何第三方聊天客户端（NextChat、LobeChat、Chatbox 等）的源码或资源。
6. **WorkBuddy 协议实现（MIT）**：`app/core/workbuddy.py` 为参照 dsh-connect-workbuddy 5.41.0 协议行为（含 v1.1.0 扫码登录流程与 v1.2.0 快路径搜索）的 Python 重写，已在本文件 §1.1 保留版权与 MIT 许可全文；不复制上游源码文件，不依赖 DSH/Node/WorkBuddy App。WorkBuddy 属非官方接入，详见 §4。
7. **segno（BSD-3-Clause）**：以未修改的纯 Python 库形式随包分发，已在本文件 §1.2 保留完整版权与许可全文，并在本文件与包内 `THIRD_PARTY_NOTICES.md` 中随附。

---

## 4. 运行时网络服务（非本软件组件）

应用可连接用户配置的第三方在线服务，其服务条款与隐私政策由服务提供者负责：

- 大模型 API：
  - **WorkBuddy 反代（默认模型来源与默认联网搜索，非官方接入）**：国内 CN — `https://copilot.tencent.com`（对话 `/v2/chat/completions`、token 刷新 `/v2/plugin/auth/token/refresh`、快路径搜索 `/agenttool/v1/search`）、`https://www.codebuddy.cn`（目录/计费、扫码登录 `/v2/plugin/auth/state`、`/v2/plugin/auth/token`、`/v2/plugin/account`）；全球 Global — `https://www.workbuddy.ai`（`/v3/config`、对话、搜索与计费；不支持扫码登录）。扫码时 App 在二维码中编码的登录链接由用户手机或系统浏览器打开，App 只轮询登录状态，不代理登录页内容。应用直接以用户本机账号凭据向这些上游发起请求，不经本项目服务器中转。**声明：WorkBuddy 反代及其联网搜索均为非官方接入，上游收紧或协议变更可能导致聊天/搜索不可用或账号封禁，仅供个人学习使用；本软件不内置签到、自动换号、账号池等功能。**
  - **OpenAI 兼容回退**：任意 OpenAI 兼容服务（默认 DeepSeek `https://api.deepseek.com/v1`），仅在把「模型来源」切回「OpenAI 兼容（高级/回退）」时使用；
- 联网搜索：WorkBuddy 快路径搜索（默认，复用上述 WorkBuddy 账号与上游域名）、Tavily、博查、SearXNG 自建实例、维基百科（MediaWiki API）、百度百科（仅打开系统浏览器访问搜索页）；
- 在线语音识别：OpenAI Whisper 兼容接口（可选配置）。

本软件不内置这些服务的密钥，不代理、不中转、不收集这些请求的内容；WorkBuddy 账号仅保存在本机（DPAPI 加密），仅在你主动设置导出密码时才随加密载荷导出。请遵守各服务的使用条款与学校网络/数据规范。
